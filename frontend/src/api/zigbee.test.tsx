// @vitest-environment jsdom
/** The live remote devices, polled: what a failed, late or hidden read does. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, render, screen } from '@testing-library/react';

const get = vi.fn();
vi.mock('@/api/axios', () => ({ default: { get: (...args: unknown[]) => get(...args), post: vi.fn() } }));

const { fetchLiveRemoteDevices, useLiveRemoteDevices } = await import('./zigbee');

const answer = (name: string) => ({ data: { devices: [{ id: 'zigbee', name }] } });

function Names({ pollMs }: { pollMs: number }) {
  const { devices } = useLiveRemoteDevices(pollMs);
  return <span data-testid="names">{devices.map((d) => d.name).join(',')}</span>;
}

let clock = 0;
const names = () => screen.getByTestId('names').textContent;
const hidden = (value: boolean) => Object.defineProperty(document, 'hidden', { configurable: true, get: () => value });

describe('live remote devices', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    // Past the shared ten-second cache another test filled.
    vi.setSystemTime(Date.now() + 60_000 * ++clock);
    get.mockReset();
    hidden(false);
  });
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it('a failed poll keeps what was shown', async () => {
    get.mockResolvedValueOnce(answer('first')).mockRejectedValueOnce(new Error('timeout'));
    render(<Names pollMs={5000} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(names()).toBe('first');
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(get).toHaveBeenCalledTimes(2);
    expect(names()).toBe('first');
  });

  it('an answer that comes after a newer one is ignored', async () => {
    let late: (v: unknown) => void = () => {};
    get.mockResolvedValueOnce(answer('first'))
      .mockImplementationOnce(() => new Promise((resolve) => { late = resolve; }))
      .mockResolvedValueOnce(answer('newest'));
    render(<Names pollMs={5000} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
    expect(names()).toBe('newest');
    await act(async () => { late(answer('stale')); await vi.advanceTimersByTimeAsync(1); });
    expect(names()).toBe('newest');
  });

  it('does not poll while the page is hidden, and reads again once it is back', async () => {
    get.mockResolvedValue(answer('first'));
    render(<Names pollMs={5000} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    const before = get.mock.calls.length;
    hidden(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(20_000); });
    expect(get.mock.calls.length).toBe(before);
    hidden(false);
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')); await vi.advanceTimersByTimeAsync(1); });
    expect(get.mock.calls.length).toBe(before + 1);
  });

  it('a one-shot read that failed reads as none, and is not kept for the next one', async () => {
    get.mockRejectedValueOnce(new Error('down')).mockResolvedValueOnce(answer('up'));
    expect(await fetchLiveRemoteDevices(true)).toEqual([]);
    expect((await fetchLiveRemoteDevices()).map((d) => d.name)).toEqual(['up']);
  });
});

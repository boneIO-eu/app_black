// @vitest-environment jsdom
/** The Node-RED card starts a stopped Node-RED, and says why one does not start. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import NodeRedManagement from './NodeRedManagement';

const get = vi.fn();
const post = vi.fn();

vi.mock('@/api/axios', () => ({
  default: { get: (...args: unknown[]) => get(...args), post: (...args: unknown[]) => post(...args) },
}));
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

const NAME = /nodered_management\.start$/;
let status: Record<string, unknown>;

beforeEach(() => {
  status = { running: false, state: 'stopped', problem: null, version: '4.1.2', data_dir_exists: true, compose_exists: true };
  get.mockReset();
  post.mockReset();
  post.mockResolvedValue({ data: '' });
  get.mockImplementation((path: string) => {
    if (path.endsWith('/status')) return Promise.resolve({ data: status });
    if (path.endsWith('/log')) return Promise.resolve({ data: { log: 'Cannot find module' } });
    return Promise.resolve({ data: { backups: [] } });
  });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const show = () => render(<MemoryRouter><NodeRedManagement /></MemoryRouter>);

describe('NodeRedManagement', () => {
  it('starts a stopped Node-RED and follows it until it works', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    show();
    const button = await screen.findByRole('button', { name: NAME });
    status = { ...status, running: true, state: 'starting' };
    await user.click(button);
    expect(post).toHaveBeenCalledWith('/api/nodered/start', null, expect.anything());
    await screen.findByText('nodered_management.status_starting');

    status = { ...status, state: 'running' };
    await act(() => vi.advanceTimersByTimeAsync(5_000));
    await screen.findByText('nodered_management.status_running');
    expect(screen.queryByRole('button', { name: /show_log/ })).toBeNull();
    const asked = get.mock.calls.length;
    await act(() => vi.advanceTimersByTimeAsync(30_000));
    expect(get.mock.calls.length).toBe(asked);
  });

  it('says why a start failed', async () => {
    show();
    post.mockRejectedValue({ response: { data: { detail: { code: 'compose', message: 'not owned by root' } } } });
    await userEvent.click(await screen.findByRole('button', { name: NAME }));
    await screen.findByText('nodered_management.start_failed');
    screen.getByText('nodered_management.problem_compose');
    screen.getByText('not owned by root');
    screen.getByRole('button', { name: NAME });
  });

  it('says so when Docker does not answer', async () => {
    status = { ...status, state: 'unknown', problem: { code: 'daemon', message: 'Cannot connect' } };
    show();
    await screen.findByText('nodered_management.state_unreadable');
    screen.getByText('nodered_management.problem_daemon');
  });

  it('shows the log of one that keeps ending, with nothing to start', async () => {
    status = { ...status, state: 'restarting' };
    show();
    await screen.findByText('nodered_management.keeps_ending');
    expect(screen.queryByRole('button', { name: NAME })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: /show_log/ }));
    await screen.findByText('Cannot find module');
  });

  it('offers no start where Node-RED is not installed', async () => {
    status = { ...status, compose_exists: false };
    show();
    await screen.findByText('nodered_management.status_stopped');
    expect(screen.queryByRole('button', { name: NAME })).toBeNull();
  });
});

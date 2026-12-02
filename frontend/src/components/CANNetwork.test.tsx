// @vitest-environment jsdom
/**
 * The CAN panel in Diagnostics: what is on the bus, the history of node-ids
 * given out, and a scan anyone can start to see that CAN works.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import CANNetwork from './CANNetwork';

const get = vi.fn();
const post = vi.fn();

vi.mock('@/api/axios', () => ({
  default: {
    get: (...args: unknown[]) => get(...args),
    post: (...args: unknown[]) => post(...args),
  },
}));

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({
    t: (key: string, params?: Record<string, string | number>) =>
      params ? `${key} ${Object.values(params).join(' ')}` : key,
  }),
}));

const answer = {
  nodes: [
    { node_id: 2, kind: 'edge_input4', serial: 'a83c6b64', fw_version: '0.1', nmt_state: 'OPERATIONAL',
      last_heartbeat: 1, online: true, configured: false, device_id: null, lost_events: 3 },
    { node_id: 7, kind: 'black', serial: '', fw_version: null, nmt_state: 'OPERATIONAL',
      last_heartbeat: 1, online: true, configured: false, device_id: null, lost_events: 0 },
  ],
  history: [{ time: 1700000000, event: 'assigned', serial: 'a83c6b64', node_id: 2 }],
};

describe('CANNetwork', () => {
  beforeEach(() => {
    get.mockResolvedValue({ data: answer });
    post.mockResolvedValue({ data: answer });
  });
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it('lists nodes by kind with module details', async () => {
    render(<CANNetwork />);
    expect(await screen.findByText('a83c6b64', { selector: 'td *, td' })).toBeTruthy();
    expect(screen.getByText('can.kind_edge_input4')).toBeTruthy();
    expect(screen.getByText('can.kind_black')).toBeTruthy();
    expect(screen.getByText('0.1')).toBeTruthy();
    expect(screen.getByText('3')).toBeTruthy(); // lost events
  });

  it('shows the history of node-ids given out', async () => {
    render(<CANNetwork />);
    expect(await screen.findByText(/can\.history_assigned a83c6b64 2/)).toBeTruthy();
  });

  it('scans the bus and shows it is busy meanwhile', async () => {
    let finish: (v: unknown) => void = () => {};
    post.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    render(<CANNetwork />);
    const button = await screen.findByRole('button', { name: /can\.scan_bus/ });
    await userEvent.click(button);
    expect(post).toHaveBeenCalledWith('/api/can/scan', undefined, expect.objectContaining({ timeout: 120000 }));
    expect(screen.getByRole('progressbar', { name: 'can.scanning' })).toBeTruthy();
    expect((button as HTMLButtonElement).disabled).toBe(true);
    finish({ data: answer });
    await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  });
});

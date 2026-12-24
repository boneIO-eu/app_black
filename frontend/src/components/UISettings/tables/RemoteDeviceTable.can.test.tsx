// @vitest-environment jsdom
/**
 * An Edge Input 4 the CAN master found is added with one click: the server
 * writes the device and its four inputs, and the page reloads its config.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactElement } from 'react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import RemoteDeviceTable from './RemoteDeviceTable';
import { CONFIG_RELOAD_ASK, CONFIG_SAVED_ELSEWHERE, type ReloadAsk } from '@/components/canNodes';

const get = vi.fn();
const post = vi.fn();

vi.mock('@/api/axios', () => ({
  default: {
    get: (...args: unknown[]) => get(...args),
    post: (...args: unknown[]) => post(...args),
    delete: vi.fn(),
  },
}));

vi.mock('../../../hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

const auth = { isAdmin: true };
vi.mock('@/hooks/useAuth', () => ({ useAuth: () => auth }));

const Where = () => <output data-testid="where">{useLocation().pathname + useLocation().search}</output>;
const show = (table: ReactElement) => render(<MemoryRouter initialEntries={['/settings/remote_devices']}><Where />{table}</MemoryRouter>);

const module = {
  node_id: 2, kind: 'edge_input4', serial: 'a83c6b64', fw_version: '0.1', nmt_state: 'OPERATIONAL',
  last_heartbeat: 1, online: true, configured: false, device_id: null, lost_events: 0,
};
const black = { ...module, node_id: 7, kind: 'black', serial: '' };
const added = { ...module, node_id: 3, serial: '00000011', configured: true, device_id: 'ein4_00000011' };

describe('RemoteDeviceTable - Edge Input 4', () => {
  beforeEach(() => {
    get.mockImplementation((url: string) => {
      if (url === '/api/can/nodes') return Promise.resolve({ data: { nodes: [module, black, added], history: [] } });
      return Promise.resolve({ data: { devices: [] } });
    });
    post.mockResolvedValue({ data: { saved: true } });
  });
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it('lists only modules not yet configured, and adds one through the server', async () => {
    const reloaded = vi.fn();
    window.addEventListener(CONFIG_SAVED_ELSEWHERE, reloaded);
    show(<RemoteDeviceTable items={[]} onEdit={vi.fn()} onDelete={vi.fn()} onAddFromDiscovery={vi.fn()} />);
    await userEvent.click(await screen.findByRole('button', { name: /remote_devices\.scan_can/ }));
    const serials = await screen.findAllByText(/a83c6b64/);
    expect(serials.length).toBeGreaterThan(0);
    expect(screen.queryByText(/00000011/)).toBeNull();
    expect(screen.queryByText(/Node 7/)).toBeNull();
    const [addButton] = screen.getAllByRole('button', { name: /can\.add_module/ });
    await userEvent.click(addButton);
    expect(post).toHaveBeenCalledWith('/api/remote-devices/add-discovered', { kind: 'edge_input4', serial: 'a83c6b64' });
    await waitFor(() => expect(reloaded).toHaveBeenCalled());
    window.removeEventListener(CONFIG_SAVED_ELSEWHERE, reloaded);
  });
});

it('has the way to add a controller first in the row of searches, for an administrator', async () => {
  get.mockResolvedValue({ data: { devices: [] } });
  const table = <RemoteDeviceTable items={[]} onEdit={vi.fn()} onDelete={vi.fn()} />;
  show(table);
  const add = screen.getByRole('button', { name: 'pair_controller.button' });
  expect(add.parentElement!.querySelector('button')).toBe(add);
  expect(add.parentElement!.textContent).toContain('remote_devices.scan_esphome');
  // The screen under the table opens the dialog for this address, as for the link an AI agent gives.
  await userEvent.click(add);
  expect(screen.getByTestId('where').textContent).toBe('/settings/remote_devices?add=boneio_api');
  cleanup();
  auth.isAdmin = false;
  show(table);
  expect(screen.queryByRole('button', { name: 'pair_controller.button' })).toBeNull();
  auth.isAdmin = true;
  cleanup();
});

it('names the protocol of a controller over its API as the panel calls it', async () => {
  get.mockResolvedValue({ data: { devices: [] } });
  show(<RemoteDeviceTable items={[{ id: 'cellar', name: 'Cellar', protocol: 'boneio_api' }]} onEdit={vi.fn()} onDelete={vi.fn()} />);
  // The card of a phone and the row of a wide screen.
  expect(await screen.findAllByText('boneIO API')).toHaveLength(2);
  expect(screen.queryByText(/boneio_api/i)).toBeNull();
  cleanup();
});

describe('RemoteDeviceTable - adding when the settings page holds unsaved changes', () => {
  beforeEach(() => {
    get.mockImplementation((url: string) => {
      if (url === '/api/can/nodes') return Promise.resolve({ data: { nodes: [module], history: [] } });
      return Promise.resolve({ data: { devices: [] } });
    });
    post.mockResolvedValue({ data: { saved: true } });
  });
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it('adds nothing when the page is told not to reload', async () => {
    const decline = (ev: Event) => ev.preventDefault();
    window.addEventListener(CONFIG_RELOAD_ASK, decline);
    try {
      show(<RemoteDeviceTable items={[]} onEdit={vi.fn()} onDelete={vi.fn()} onAddFromDiscovery={vi.fn()} />);
      await userEvent.click(await screen.findByRole('button', { name: /remote_devices\.scan_can/ }));
      const [addButton] = await screen.findAllByRole('button', { name: /can\.add_module/ });
      await userEvent.click(addButton);
      expect(post).not.toHaveBeenCalledWith('/api/remote-devices/add-discovered', expect.anything());
    } finally {
      window.removeEventListener(CONFIG_RELOAD_ASK, decline);
    }
  });

  it('waits for the page to answer, and adds only on yes', async () => {
    let answer!: (yes: boolean) => void;
    const ask = (ev: Event) =>
      (ev as CustomEvent<ReloadAsk>).detail.answers.push(new Promise<boolean>((resolve) => (answer = resolve)));
    window.addEventListener(CONFIG_RELOAD_ASK, ask);
    try {
      show(<RemoteDeviceTable items={[]} onEdit={vi.fn()} onDelete={vi.fn()} onAddFromDiscovery={vi.fn()} />);
      await userEvent.click(await screen.findByRole('button', { name: /remote_devices\.scan_can/ }));
      const [addButton] = await screen.findAllByRole('button', { name: /can\.add_module/ });
      await userEvent.click(addButton);
      expect(post).not.toHaveBeenCalledWith('/api/remote-devices/add-discovered', expect.anything());
      answer(true);
      await waitFor(() => expect(post).toHaveBeenCalledWith('/api/remote-devices/add-discovered', expect.anything()));
    } finally {
      window.removeEventListener(CONFIG_RELOAD_ASK, ask);
    }
  });
});

describe('RemoteDeviceTable - a Zigbee2MQTT bridge found on the broker', () => {
  beforeEach(() => {
    get.mockImplementation((url: string) => {
      if (url === '/api/remote-devices/autodiscovered') {
        return Promise.resolve({ data: { devices: [], zigbee2mqtt: [{ base_topic: 'zigbee2mqtt', online: true }] } });
      }
      return Promise.resolve({ data: { devices: [] } });
    });
  });
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it('is not followed by "nothing found"', async () => {
    show(<RemoteDeviceTable items={[]} onEdit={vi.fn()} onDelete={vi.fn()} onAddFromDiscovery={vi.fn()} />);
    expect(await screen.findByText('zigbee2mqtt')).toBeTruthy();
    await waitFor(() => expect(get).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByText('remote_devices.no_discovered')).toBeNull();
  });
});

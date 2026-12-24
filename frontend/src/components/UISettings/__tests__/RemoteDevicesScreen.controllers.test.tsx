// @vitest-environment jsdom
/** Controllers used over their API on the Remote devices screen: their link, pairing again, and the link an agent gives. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { LINK_STATES } from '@/api/controllers';

const auth = { isAdmin: true };
let links: object[] = [];
let live: object[] = [];
const get = vi.fn();
const post = vi.fn();
vi.mock('@/api/axios', () => ({ default: { get: (...a: unknown[]) => get(...a), post: (...a: unknown[]) => post(...a) } }));
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('@/hooks/useAuth', () => ({ useAuth: () => auth }));

import { forgetLiveRemoteDevices } from '@/api/zigbee';
import RemoteDevicesScreen from '../RemoteDevicesScreen';
import RemoteDeviceTable from '../tables/RemoteDeviceTable';

const cellar = { id: 'cellar', name: 'Cellar', protocol: 'boneio_api', boneio_api: { host: '192.168.1.50', port: 8443, serial: 'blk_a' } };
const Where = () => <output data-testid="where">{useLocation().pathname + useLocation().search}</output>;
const show = (path = '/settings/remote_devices', devices: object[] = [cellar]) =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <Where />
      <RemoteDevicesScreen devices={devices as never} remoteOutputs={[]} remoteInputs={[]} takenOutputIds={[]} />
    </MemoryRouter>,
  );
const asked = (url: string) => get.mock.calls.filter(([u]) => u === url).length;
const LINKS = '/api/remote-devices/boneio-links';

beforeEach(() => {
  auth.isAdmin = true;
  live = [];
  links = [{ id: 'cellar', serial: 'blk_a', link: 'connected', since: '2026-12-24T12:00:00+00:00', address: null }];
  forgetLiveRemoteDevices();
  post.mockReset();
  get.mockReset().mockImplementation((url: string) => Promise.resolve({
    data: url === LINKS ? { links } : url === '/api/remote-devices/scan-boneio' ? { devices: [] } : { devices: live },
  }));
});
afterEach(() => cleanup());

describe('a controller over its API', () => {
  it.each([...LINK_STATES])('says how it is reached and since when, without unfolding it (%s)', async (link) => {
    links = [{ id: 'cellar', link, since: '2026-12-24T12:00:00+00:00' }];
    show();
    expect(await screen.findByText(`controller_link.${link}`)).toBeTruthy();
    expect(screen.getByText('controller_link.since')).toBeTruthy();
    expect(screen.getByText('boneIO API')).toBeTruthy();
    const again = screen.queryByRole('button', { name: 'controller_link.pair_again_button' });
    expect(!!again).toBe(['not_paired', 'pair_again', 'certificate_changed'].includes(link));
  });

  it('pairs again at its address, and gives the focus back', async () => {
    links = [{ id: 'cellar', link: 'pair_again' }];
    show();
    await userEvent.click(await screen.findByRole('button', { name: 'controller_link.pair_again_button' }));
    const dialog = screen.getByRole('dialog');
    expect((within(dialog).getByLabelText('pair_controller.host') as HTMLInputElement).value).toBe('192.168.1.50');
    await userEvent.click(within(dialog).getByRole('button', { name: 'common.cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() => expect(document.activeElement?.textContent).toBe('controller_link.pair_again_button'));
  });

  it('knows the same controller under an ID changed and not saved yet', async () => {
    links = [{ id: 'cellar', serial: 'BLKa', link: 'pair_again' }];
    post.mockResolvedValue({ data: { repaired: true, id: 'cellar', name: 'Cellar', serial: 'blk_a', host: '192.168.1.50', port: 8443 } });
    show(undefined, [{ ...cellar, id: 'basement' }]);
    await userEvent.click(await screen.findByRole('button', { name: 'controller_link.pair_again_button' }));
    await userEvent.type(screen.getByLabelText('pair_controller.code'), 'BB-04106-1050r-3gg28a');
    await userEvent.click(screen.getByRole('button', { name: 'pair_controller.pair' }));
    expect(await screen.findByText('pair_controller.repaired')).toBeTruthy();
    expect(screen.queryByText('pair_controller.replaced')).toBeNull();
  });

  it('offers its outputs and inputs at once, before it has connected', async () => {
    links = [{ id: 'cellar', link: 'connecting' }];
    show();
    await userEvent.click(screen.getByText('Cellar'));
    await userEvent.click(screen.getByRole('button', { name: 'remote_screen.add_input' }));
    expect(screen.getByTestId('where').textContent).toBe('/settings/remote_inputs?add=cellar');
    expect(screen.getByRole('button', { name: 'remote_screen.add_output' })).toBeTruthy();
  });

  it('reads the links again while it is shown, and not at all without such a device', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      show();
      expect(asked(LINKS)).toBe(1);
      await vi.advanceTimersByTimeAsync(5000);
      expect(asked(LINKS)).toBe(2);
      const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
      await vi.advanceTimersByTimeAsync(20_000);
      expect(asked(LINKS)).toBe(2);
      hidden.mockRestore();
      cleanup();
      get.mockClear();
      show(undefined, [{ id: 'z', protocol: 'mqtt' }]);
      await vi.advanceTimersByTimeAsync(10_000);
      expect(asked(LINKS)).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows a viewer the state from the device list, and nothing to pair with', async () => {
    auth.isAdmin = false;
    live = [{ id: 'cellar', protocol: 'boneio_api', link: 'pair_again' }];
    show('/settings/remote_devices?add=boneio_api&host=10.0.0.4');
    expect(await screen.findByText('controller_link.pair_again')).toBeTruthy();
    expect(asked(LINKS)).toBe(0);
    expect(screen.queryByRole('button', { name: 'controller_link.pair_again_button' })).toBeNull();
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});

describe('the pairing dialog', () => {
  it('opens empty and searches when no controller is named', async () => {
    show('/settings/remote_devices?add=boneio_api', []);
    expect(await screen.findByText('pair_controller.none_found')).toBeTruthy();
  });

  it('opens filled in from the link an agent gives, once, and sends nothing by itself', async () => {
    show('/settings/remote_devices?add=boneio_api&host=10.0.0.4&port=444&name=Attic', []);
    const value = (name: string) => (screen.getByLabelText(`pair_controller.${name}`) as HTMLInputElement).value;
    await screen.findByRole('dialog');
    expect([value('host'), value('port'), value('name'), value('code')]).toEqual(['10.0.0.4', '444', 'Attic', '']);
    expect(screen.getByTestId('where').textContent).toBe('/settings/remote_devices');
    expect(post).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: 'common.cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('opens from the button in the table above and gives the focus back to it', async () => {
    render(
      <MemoryRouter>
        <RemoteDeviceTable items={[]} onEdit={vi.fn()} onDelete={vi.fn()} />
        <RemoteDevicesScreen devices={[]} remoteOutputs={[]} remoteInputs={[]} takenOutputIds={[]} />
      </MemoryRouter>,
    );
    const button = screen.getByRole('button', { name: 'pair_controller.button' });
    await userEvent.click(button);
    const dialog = await screen.findByRole('dialog');
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
    await userEvent.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(button));
  });

  it('may be closed while it still looks for a moved controller, whose address then goes nowhere', async () => {
    links = [{ id: 'cellar', serial: 'blk_a', link: 'pair_again' }];
    const wrong = vi.spyOn(console, 'error');
    let found!: () => void;
    const served = get.getMockImplementation()!;
    get.mockImplementation((url: string) => (url.endsWith('/scan-boneio')
      ? new Promise((resolve) => { found = () => resolve({ data: { devices: [{ serial: 'blk_a', name: 'Cellar', host: '10.0.0.7', port: 8443, api: true, https: true }] } }); })
      : served(url)));
    show();
    const again = await screen.findByRole('button', { name: 'controller_link.pair_again_button' });
    await userEvent.click(again);
    await userEvent.click(screen.getByRole('button', { name: 'common.cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    get.mockImplementation(served);
    await userEvent.click(again);
    await act(async () => found());
    expect((screen.getByLabelText('pair_controller.host') as HTMLInputElement).value).toBe('192.168.1.50');
    expect(screen.queryByText('pair_controller.moved')).toBeNull();
    expect(wrong).not.toHaveBeenCalled();
    wrong.mockRestore();
  });

  it('unfolds the device it added', async () => {
    post.mockResolvedValue({ data: { repaired: false, id: 'cellar', name: 'Cellar', serial: 'blk_a', host: '192.168.1.50', port: 8443 } });
    show('/settings/remote_devices?add=boneio_api&host=192.168.1.50');
    await userEvent.type(await screen.findByLabelText('pair_controller.code'), 'BB-04106-1050r-3gg28a');
    await userEvent.click(screen.getByRole('button', { name: 'pair_controller.pair' }));
    await userEvent.click(await screen.findByRole('button', { name: 'pair_controller.done' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(screen.getByText('remote_screen.entries')).toBeTruthy();
  });
});

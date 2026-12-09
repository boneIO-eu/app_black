// @vitest-environment jsdom
/**
 * The Remote devices screen shows a Zigbee bridge's entities live, keeps the
 * diagnostics folded away, and makes the remote_outputs entry for an entity.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';

const put = vi.fn();
const post = vi.fn();
const auth = { isAdmin: true };

const bridge = {
  id: 'zigbee', name: 'Zigbee', protocol: 'zigbee2mqtt', bridge_online: true,
  overlapping_mqtt_inputs: ['drzwi_mqtt'],
  devices: [{
    ieee: '0xa', friendly_name: 'Gniazdko salon', available: true, model: 'SP 120', vendor: 'IKEA',
    entities: [
      { key: '0xa/state', kind: 'switch', property: 'state', label: 'State', controllable: true, diagnostic: false, value: 'ON', value_on: 'ON', value_off: 'OFF', entry: null },
      { key: '0xa/power', kind: 'numeric', property: 'power', label: 'Power', unit: 'W', controllable: false, diagnostic: false, value: 12.5, entry: null },
      { key: '0xa/child_lock', kind: 'lock', property: 'child_lock', label: 'Child lock', controllable: true, diagnostic: false, value: 'UNLOCK', value_on: 'LOCK', value_off: 'UNLOCK', entry: null },
      { key: '0xa/linkquality', kind: 'numeric', property: 'linkquality', label: 'Linkquality', controllable: false, diagnostic: true, value: 87, entry: null },
    ],
  }],
};

const get = vi.fn(async () => ({ data: { devices: [bridge] } }));
vi.mock('@/api/axios', () => ({
  default: {
    get: () => get(),
    put: (...args: unknown[]) => put(...args),
    post: (...args: unknown[]) => post(...args),
  },
}));
vi.mock('@/api/configCache', () => ({
  fetchConfig: vi.fn(async () => ({ config: { remote_outputs: [{ id: 'esp_relay', device_id: 'esp', output_id: 'relay' }] } })),
  invalidateConfigCache: vi.fn(),
}));
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('@/hooks/useAuth', () => ({ useAuth: () => auth }));

import RemoteDevicesScreen from '../RemoteDevicesScreen';

function renderScreen() {
  render(
    <MemoryRouter>
      <RemoteDevicesScreen
        devices={[{ id: 'zigbee', name: 'Zigbee', protocol: 'zigbee2mqtt' }]}
        remoteOutputs={[{ id: 'esp_relay', device_id: 'esp', output_id: 'relay' }]}
        remoteInputs={[]}
        takenOutputIds={['esp_relay']}
      />
    </MemoryRouter>,
  );
}

async function openPlug() {
  fireEvent.click(screen.getByText('Zigbee'));
  fireEvent.click(await screen.findByText('Gniazdko salon'));
}

describe('RemoteDevicesScreen', () => {
  beforeEach(() => {
    auth.isAdmin = true;
    put.mockReset().mockResolvedValue({ status: 200, data: {} });
    post.mockReset().mockResolvedValue({ status: 200, data: { ok: true } });
  });
  afterEach(() => cleanup());

  it("shows a Zigbee device's entities with their values, diagnostics folded", async () => {
    renderScreen();
    await openPlug();
    expect(screen.getByText('State')).toBeTruthy();
    expect(screen.getByText('12.5 W')).toBeTruthy();
    expect(screen.queryByText('Linkquality')).toBeNull();
    expect(screen.getByText('remote_screen.overlap_warning')).toBeTruthy();

    fireEvent.click(screen.getByText('remote_screen.diagnostics (1)'));
    expect(screen.getByText('Linkquality')).toBeTruthy();
  });

  it('"Use as output" saves remote_outputs with the entry on that entity', async () => {
    renderScreen();
    await openPlug();
    fireEvent.click(screen.getByText('remote_screen.use_as_output'));

    await waitFor(() => expect(put).toHaveBeenCalled());
    expect(put.mock.calls[0][0]).toBe('/api/config/remote_outputs');
    expect(put.mock.calls[0][1]).toEqual([
      { id: 'esp_relay', device_id: 'esp', output_id: 'relay' },
      { id: 'gniazdko_salon_state', name: 'Gniazdko salon', remote_source: 'zigbee2mqtt', device_id: 'zigbee', output_id: '0xa/state', output_type: 'switch' },
    ]);
  });

  it('switches the plug from its row', async () => {
    renderScreen();
    await openPlug();
    fireEvent.click(screen.getByLabelText('State'));
    await waitFor(() => expect(post).toHaveBeenCalledWith('/api/remote-devices/zigbee/zigbee/set', { ieee: '0xa', payload: { state: 'OFF' } }));
  });

  it("opens a section's add form on a device, where that form has something on it to pick", async () => {
    const Where = () => { const l = useLocation(); return <span data-testid="at">{l.pathname + l.search}</span>; };
    render(
      <MemoryRouter>
        <RemoteDevicesScreen
          devices={[
            { id: 'esp', name: 'ESP', protocol: 'esphome_api', esphome_api: { switches: [{ id: 'relay' }] } },
            { id: 'ein4', name: 'EIN4', protocol: 'can' },
          ] as never}
          remoteOutputs={[]}
          remoteInputs={[]}
          takenOutputIds={[]}
        />
        <Where />
      </MemoryRouter>,
    );
    fireEvent.click(screen.getByText('EIN4'));
    expect(screen.queryByText('remote_screen.add_output')).toBeNull();
    fireEvent.click(screen.getByText('remote_screen.add_input'));
    expect(screen.getByTestId('at').textContent).toBe('/settings/remote_inputs?add=ein4');

    fireEvent.click(screen.getByText('EIN4'));
    fireEvent.click(screen.getByText('ESP'));
    expect(screen.queryByText('remote_screen.add_input')).toBeNull();
    fireEvent.click(screen.getByText('remote_screen.add_output'));
    expect(screen.getByTestId('at').textContent).toBe('/settings/remote_outputs?add=esp');
  });

  it('asks for live values every 5 s only while a device is unfolded', async () => {
    vi.useFakeTimers();
    try {
      renderScreen();
      await vi.advanceTimersByTimeAsync(11_000);
      const folded = get.mock.calls.length;
      await vi.advanceTimersByTimeAsync(11_000);
      expect(get.mock.calls.length).toBe(folded);

      fireEvent.click(screen.getByText('Zigbee'));
      await vi.advanceTimersByTimeAsync(11_000);
      expect(get.mock.calls.length).toBeGreaterThanOrEqual(folded + 2);

      // The plug left open inside the bridge, the bridge folded: no more asking.
      fireEvent.click(screen.getByText('Gniazdko salon'));
      fireEvent.click(screen.getByText('Zigbee'));
      await vi.advanceTimersByTimeAsync(1);
      const refolded = get.mock.calls.length;
      await vi.advanceTimersByTimeAsync(11_000);
      expect(get.mock.calls.length).toBe(refolded);
    } finally {
      vi.useRealTimers();
    }
  });

  it("gives a viewer the switch but not the device's settings, and makes no entries", async () => {
    auth.isAdmin = false;
    renderScreen();
    await openPlug();
    expect(screen.getByLabelText('State')).toBeTruthy();
    expect(screen.queryByLabelText('Child lock')).toBeNull();
    expect(screen.queryByText('remote_screen.use_as_output')).toBeNull();
    expect(screen.queryByText('remote_screen.add_input')).toBeNull();
  });
});

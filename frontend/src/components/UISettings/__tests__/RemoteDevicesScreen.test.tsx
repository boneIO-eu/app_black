// @vitest-environment jsdom
/**
 * The Remote devices screen shows a Zigbee bridge's entities live, keeps the
 * diagnostics folded away, and makes the remote_outputs entry for an entity.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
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
      { key: '0xa/state', kind: 'switch', property: 'state', label: 'State', controllable: true, settable: true, diagnostic: false, value: 'ON', value_on: 'ON', value_off: 'OFF', entry: null },
      { key: '0xa/power', kind: 'numeric', property: 'power', label: 'Power', unit: 'W', controllable: false, settable: false, diagnostic: false, value: 12.5, entry: null },
      // As the controller lists a plug's child lock: a binary setting, settable, not an output.
      { key: '0xa/child_lock', kind: 'lock', property: 'child_lock', label: 'Child lock', controllable: false, settable: true, diagnostic: false, value: 'UNLOCK', value_on: 'LOCK', value_off: 'UNLOCK', entry: null },
      { key: '0xa/linkquality', kind: 'numeric', property: 'linkquality', label: 'Linkquality', controllable: false, settable: false, diagnostic: true, value: 87, entry: null },
    ],
  }, {
    ieee: '0xt', friendly_name: 'Głowica', available: true,
    entities: [
      { key: '0xt/current_heating_setpoint', kind: 'numeric', property: 'current_heating_setpoint', label: 'Setpoint', unit: '°C', controllable: false, settable: true, diagnostic: false, value: 20, value_min: 5, value_max: 30, entry: null },
      { key: '0xt/system_mode', kind: 'climate', property: 'system_mode', label: 'Mode', controllable: true, settable: true, diagnostic: false, value: 'heat', values: ['off', 'heat'], entry: null },
      { key: '0xt/preset', kind: 'enum', property: 'preset', label: 'Preset', controllable: false, settable: true, diagnostic: false, value: 'comfort', values: ['eco', 'comfort', 'boost', 'away'], entry: null },
    ],
  }, {
    ieee: '0xr', friendly_name: 'Roleta', available: true,
    entities: [
      { key: '0xr/state', kind: 'cover', property: 'state', label: 'State', controllable: true, settable: true, diagnostic: false, value: null, values: ['OPEN', 'CLOSE', 'STOP'], features: ['position'], entry: null },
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

import { fetchLiveRemoteDevices } from '@/api/zigbee';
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
    post.mockReset().mockResolvedValue({ status: 200, data: { ok: true, written: true, reloaded: true } });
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

    const saved = vi.fn();
    window.addEventListener('boneio:config-saved-elsewhere', saved);
    await waitFor(() => expect(post).toHaveBeenCalledWith('/api/config/remote_outputs/append', [
      { id: 'gniazdko_salon_state', name: 'Gniazdko salon', remote_source: 'zigbee2mqtt', device_id: 'zigbee', output_id: '0xa/state', output_type: 'switch' },
    ], expect.anything()));
    expect(put).not.toHaveBeenCalled();
    // Only that entry, so the settings page keeps its unsaved edits elsewhere.
    await waitFor(() => expect(saved).toHaveBeenCalled());
    window.removeEventListener('boneio:config-saved-elsewhere', saved);
    expect((saved.mock.calls[0][0] as CustomEvent).detail).toEqual({
      section: 'remote_outputs', entries: [expect.objectContaining({ id: 'gniazdko_salon_state' })],
    });
  });

  it('switches the plug from its row', async () => {
    renderScreen();
    await openPlug();
    fireEvent.click(screen.getByLabelText('State'));
    await waitFor(() => expect(post).toHaveBeenCalledWith('/api/remote-devices/zigbee/zigbee/set', { ieee: '0xa', payload: { state: 'OFF' } }));
  });

  it.each([['Roleta', 'cover:pair'], ['Gniazdko salon', 'pair']])('opens the entry of %s, not the other one of its id', async (device, edit) => {
    const withEntry = bridge.devices.map((d) => ({
      ...d, entities: d.entities.map((e) => (/^0x[ar]\/state$/.test(e.key) ? { ...e, entry: 'pair' } : e)),
    }));
    get.mockResolvedValue({ data: { devices: [{ ...bridge, devices: withEntry }] } } as never);
    await fetchLiveRemoteDevices(true); // or the list of an earlier test is shown for a while
    const Where = () => <span data-testid="at">{new URLSearchParams(useLocation().search).get('edit')}</span>;
    render(
      <MemoryRouter>
        <RemoteDevicesScreen
          devices={[{ id: 'zigbee', name: 'Zigbee', protocol: 'zigbee2mqtt' }]}
          remoteOutputs={[
            { id: 'pair', device_id: 'zigbee', output_id: '0xa/state', output_type: 'switch' },
            { id: 'pair', device_id: 'zigbee', output_id: '0xr/state', output_type: 'cover' },
          ]}
          remoteInputs={[]}
          takenOutputIds={['pair']}
        />
        <Where />
      </MemoryRouter>,
    );
    fireEvent.click(screen.getByText('Zigbee'));
    fireEvent.click(await screen.findByText(device));
    fireEvent.click(screen.getByText('remote_screen.open_entry'));
    expect(screen.getByTestId('at').textContent).toBe(edit);
    get.mockResolvedValue({ data: { devices: [bridge] } });
    await fetchLiveRemoteDevices(true);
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

  it('offers a new input on an MQTT device', () => {
    render(
      <MemoryRouter>
        <RemoteDevicesScreen
          devices={[{ id: 'blk_mix', name: 'Black_Mix', protocol: 'mqtt', mqtt: { outputs: [{ id: 'out_30' }] } }] as never}
          remoteOutputs={[]}
          remoteInputs={[]}
          takenOutputIds={[]}
        />
      </MemoryRouter>,
    );
    fireEvent.click(screen.getByText('Black_Mix'));
    expect(screen.getByText('remote_screen.add_output')).toBeTruthy();
    expect(screen.getByText('remote_screen.add_input')).toBeTruthy();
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

  it("gives an administrator the device's settings", async () => {
    renderScreen();
    await openPlug();
    expect(screen.getByLabelText('Child lock')).toBeTruthy();
    expect(screen.queryByLabelText('Power')).toBeNull();
  });

  it("lets a viewer type a head's setpoint, and a poll does not wipe what is being typed", async () => {
    auth.isAdmin = false;
    vi.useFakeTimers();
    try {
      renderScreen();
      fireEvent.click(screen.getByText('Zigbee'));
      fireEvent.click(await vi.waitFor(() => screen.getByText('Głowica')));
      fireEvent.click(screen.getByLabelText('Setpoint'));
      fireEvent.change(screen.getByLabelText('Setpoint'), { target: { value: '2' } });
      bridge.devices[1].entities[0].value = 20.5;
      await act(async () => { await vi.advanceTimersByTimeAsync(6_000); });
      expect((screen.getByLabelText('Setpoint') as HTMLInputElement).value).toBe('2');
      fireEvent.change(screen.getByLabelText('Setpoint'), { target: { value: '21,5' } });
      fireEvent.keyDown(screen.getByLabelText('Setpoint'), { key: 'Enter' });
      expect(post).toHaveBeenCalledWith('/api/remote-devices/zigbee/zigbee/set',
        { ieee: '0xt', payload: { current_heating_setpoint: 21.5 } });
    } finally {
      bridge.devices[1].entities[0].value = 20;
      vi.useRealTimers();
    }
  });

  it('sends − and + presses once, a second after the last one, within range', async () => {
    vi.useFakeTimers();
    try {
      renderScreen();
      fireEvent.click(screen.getByText('Zigbee'));
      fireEvent.click(await vi.waitFor(() => screen.getByText('Głowica')));
      for (let i = 0; i < 3; i++) fireEvent.click(screen.getByLabelText('zigbee_look.more'));
      expect(screen.getByLabelText('Setpoint').textContent).toContain('21.5');
      await act(async () => { await vi.advanceTimersByTimeAsync(900); });
      expect(post).not.toHaveBeenCalled();
      await act(async () => { await vi.advanceTimersByTimeAsync(200); });
      expect(post).toHaveBeenCalledTimes(1);
      expect(post).toHaveBeenCalledWith('/api/remote-devices/zigbee/zigbee/set',
        { ieee: '0xt', payload: { current_heating_setpoint: 21.5 } });
      for (let i = 0; i < 40; i++) fireEvent.click(screen.getByLabelText('zigbee_look.less'));
      await act(async () => { await vi.advanceTimersByTimeAsync(1_100); });
      expect(post).toHaveBeenLastCalledWith('/api/remote-devices/zigbee/zigbee/set',
        { ieee: '0xt', payload: { current_heating_setpoint: 5 } });
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows a short choice as buttons, a long one as a menu tile, once each', async () => {
    renderScreen();
    fireEvent.click(screen.getByText('Zigbee'));
    fireEvent.click(await vi.waitFor(() => screen.getByText('Głowica')));
    expect(screen.getByRole('radio', { name: 'heat' }).getAttribute('aria-checked')).toBe('true');
    expect(screen.queryByText('heat', { selector: 'span.font-mono' })).toBeNull();
    fireEvent.click(screen.getByRole('radio', { name: 'off' }));
    expect(post).toHaveBeenCalledWith('/api/remote-devices/zigbee/zigbee/set',
      { ieee: '0xt', payload: { system_mode: 'off' } });
    expect(screen.queryByRole('radio', { name: 'eco' })).toBeNull();
    expect(screen.getByLabelText('Preset').textContent).toContain('comfort');
  });

  it("drives a cover with up, stop and down buttons", async () => {
    renderScreen();
    fireEvent.click(screen.getByText('Zigbee'));
    fireEvent.click(await vi.waitFor(() => screen.getByText('Roleta')));
    fireEvent.click(screen.getByLabelText('OPEN'));
    expect(post).toHaveBeenCalledWith('/api/remote-devices/zigbee/zigbee/set',
      { ieee: '0xr', payload: { state: 'OPEN' } });
    expect(screen.getByLabelText('STOP')).toBeTruthy();
    expect(screen.getByLabelText('CLOSE')).toBeTruthy();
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

  it('lists the entries whose device is gone, so they can still be opened', async () => {
    const Where = () => { const l = useLocation(); return <span data-testid="at">{l.pathname + l.search}</span>; };
    render(
      <MemoryRouter>
        <RemoteDevicesScreen
          devices={[{ id: 'zigbee', name: 'Zigbee', protocol: 'zigbee2mqtt' }]}
          remoteOutputs={[{ id: 'esp_relay', name: 'Przekaźnik ESP', device_id: 'esp', output_id: 'relay' }]}
          remoteInputs={[{ id: 'zigbee_button', device_id: 'zigbee', input_id: '0xc/action/single' }]}
          takenOutputIds={[]}
        />
        <Where />
      </MemoryRouter>,
    );
    expect(screen.getByText('remote_screen.orphans')).toBeTruthy();
    expect(screen.queryByText('zigbee_button')).toBeNull();
    fireEvent.click(screen.getByText('Przekaźnik ESP'));
    expect(screen.getByTestId('at').textContent).toContain('/settings/remote_outputs');
    expect(screen.getByTestId('at').textContent).toContain('esp_relay');
  });
});

// @vitest-environment jsdom
/**
 * A controller used over its API in the forms: its device, an output and an
 * input of it, picked by name from what it reports, live or as last read.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string, options?: { id?: string }) => (options?.id ? `${key} ${options.id}` : key) }),
}));
vi.mock('@/contexts/ConfigContext', () => ({ useConfig: () => ({}) }));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn(async () => ({ data: {} })), post: vi.fn() } }));
// Radix Select does not open in jsdom: a native select with the same props.
vi.mock('@/components/ui/select', () => ({
  Select: ({ value, onValueChange, children }: { value: string; onValueChange: (v: string) => void; children: React.ReactNode }) => (
    <select value={value} onChange={(e) => onValueChange(e.target.value)}>{children}</select>
  ),
  SelectTrigger: () => null,
  SelectValue: () => null,
  SelectContent: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  SelectGroup: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  SelectLabel: () => null,
  SelectItem: ({ value, children }: { value: string; children: React.ReactNode }) => <option value={value}>{children}</option>,
}));
vi.mock('../AiConfigAssistant', () => ({ default: () => null }));

import RemoteDeviceForm from '../RemoteDeviceForm';
import RemoteOutputForm from '../RemoteOutputForm';
import FormRenderer from '../components/FormRenderer';
import { validateItem } from '../helpers/itemValidation';

const cellar = (more = {}) => ({
  id: 'cellar', name: 'Cellar', protocol: 'boneio_api', device_type: 'boneio_black',
  boneio_api: { host: '192.168.1.50', port: 8443, serial: 'blk_abc123' },
  _link: 'connected',
  _can_outputs: [
    { id: 'pump', name: 'Pump', type: 'switch' },
    { id: 'lamp', name: 'Lamp', type: 'light', supports_brightness: true },
    { id: 'water', name: 'Water', type: 'valve' },
  ],
  _can_covers: [{ id: 'blind', name: 'Blind', supports_tilt: true, supports_position: true }],
  _inputs: [
    { id: 'stairs', name: 'Stairs', mode: 'event' },
    { id: 'door', name: 'Door', mode: 'binary_sensor', device_class: 'door' },
  ],
  ...more,
});

let shown: Record<string, unknown>;
/** A form that keeps what it is given, as the dialog around it does. */
function Holder({ start, children }: {
  start: object;
  children: (data: never, onChange: (next: object) => void) => React.ReactNode;
}) {
  const [data, setData] = useState(start);
  shown = data as Record<string, unknown>;
  return <>{children(data as never, setData)}</>;
}

const select = (option: string) =>
  screen.getAllByRole('combobox').find((s) => [...(s as HTMLSelectElement).options].some((o) => o.value === option)) as HTMLSelectElement;
const pick = (option: string) => fireEvent.change(select(option), { target: { value: option } });
const optionText = (option: string) => [...select(option).options].find((o) => o.value === option)!.textContent;

afterEach(() => cleanup());

describe('RemoteDeviceForm', () => {
  const show = (start: object) => render(<Holder start={start}>{(data, onChange) => <RemoteDeviceForm data={data} onChange={onChange} />}</Holder>);

  it('changes where the controller is and never which one it is', () => {
    show(cellar());
    fireEvent.change(screen.getByLabelText(/remote_devices\.boneio_api_host/), { target: { value: '10.0.0.4' } });
    fireEvent.change(screen.getByLabelText('remote_devices.boneio_api_port'), { target: { value: '443' } });
    fireEvent.change(screen.getByPlaceholderText('Salon boneIO'), { target: { value: 'Basement' } });
    expect(shown).toMatchObject({
      name: 'Basement', protocol: 'boneio_api', boneio_api: { host: '10.0.0.4', port: 443, serial: 'blk_abc123' },
    });
    expect((screen.getByLabelText('remote_devices.serial') as HTMLInputElement).readOnly).toBe(true);
    expect((screen.getByLabelText('remote_devices.protocol') as HTMLInputElement).value).toBe('boneIO API');
    // Neither can be chosen, so the block cannot be left behind under another protocol.
    expect(screen.queryAllByRole('combobox')).toHaveLength(0);
  });

  it('does not offer the protocol for a new device: that one is paired', () => {
    show({ protocol: 'mqtt', device_type: 'boneio_black' });
    const offered = [...select('wled').options].map((o) => [o.value, o.textContent]);
    expect(offered).toContainEqual(['esphome_api', 'ESPHome API']);
    expect(offered.map(([value]) => value)).not.toContain('boneio_api');
  });

  it('is not saved without an address', () => {
    const t = (key: string) => key;
    expect(validateItem('remote_devices', cellar(), t).isValid).toBe(true);
    expect(validateItem('remote_devices', cellar({ boneio_api: { host: '', serial: 'x' } }), t)).toEqual({
      isValid: false, errorMessage: 'remote_devices.boneio_api_host_required',
    });
  });
});

describe('RemoteOutputForm', () => {
  const show = (device: object, more = {}) => render(
    <Holder start={{ remote_source: 'boneio_api', device_id: 'cellar', ...more }}>
      {(data, onChange) => <RemoteOutputForm data={data} onChange={onChange} isNew allRemoteDevices={[device] as never} />}
    </Holder>,
  );

  it('takes the type and the name from what is picked', () => {
    show(cellar());
    pick('lamp');
    expect(shown).toMatchObject({ output_id: 'lamp', output_type: 'light', name: 'Lamp' });
    pick('pump');
    expect(shown).toMatchObject({ output_id: 'pump', output_type: 'switch', name: 'Pump' });
    pick('water');
    expect(shown).toMatchObject({ output_type: 'valve' });
    pick('cover:blind');
    expect(shown).toMatchObject({ output_id: 'blind', output_type: 'cover' });
  });

  it.each([
    ['can', { _can_outputs: [{ id: 'water', type: 'valve' }, { id: 'pump', type: 'switch' }] }],
    ['mqtt', { mqtt: { outputs: [{ id: 'water', type: 'valve' }, { id: 'pump', type: 'switch' }] } }],
  ])('makes a valve of a valve in a new entry only (%s)', (protocol, lists) => {
    const form = (entry: object, isNew: boolean) => render(
      <Holder start={{ remote_source: protocol, device_id: 'd', ...entry }}>
        {(data, onChange) => <RemoteOutputForm data={data} onChange={onChange} isNew={isNew} allRemoteDevices={[{ id: 'd', protocol, ...lists }] as never} />}
      </Holder>,
    );
    form({}, true);
    pick('water');
    expect(shown.output_type).toBe('valve');
    pick('pump');
    expect(shown.output_type).toBe('switch');
    cleanup();
    form({ output_id: 'pump', output_type: 'switch' }, false);
    pick('water');
    expect(shown.output_type).toBe('switch');
  });

  it('keeps a name the person typed', () => {
    show(cellar(), { name: 'Mine' });
    pick('pump');
    expect(shown.name).toBe('Mine');
  });

  it('says that the list is an older one while the controller is not connected', () => {
    show(cellar({ _link: 'offline' }));
    expect(screen.getByText('remote_devices.list_stored')).toBeTruthy();
    expect(optionText('pump')).toContain('Pump');
    cleanup();
    show(cellar());
    expect(screen.queryByText('remote_devices.list_stored')).toBeNull();
    cleanup();
    show(cellar({ _link: 'connecting', _can_outputs: [], _can_covers: [] }));
    expect(screen.getByText('remote_devices.list_empty')).toBeTruthy();
  });

  it('keeps an entry whose output is gone there, and says so only when that is known', () => {
    show(cellar(), { output_id: 'old', output_type: 'switch', name: 'Old' });
    expect(select('old').value).toBe('old');
    expect(optionText('old')).toBe('remote_devices.item_missing old');
    expect(screen.getByText('remote_devices.item_missing_note old')).toBeTruthy();
    cleanup();
    show(cellar({ _link: 'offline', _can_outputs: [], _can_covers: [] }), { output_id: 'old' });
    expect(optionText('old')).toBe('old');
    expect(screen.queryByText('remote_devices.item_missing_note old')).toBeNull();
  });

  it('advises an impulse on the other controller too, only for a momentary output of it', () => {
    const openAdvanced = () => fireEvent.click(screen.getByRole('tab', { name: /advanced_settings/ }));
    show(cellar(), { output_id: 'pump', momentary_turn_on: '500ms' });
    openAdvanced();
    expect(screen.getByText('remote_outputs.momentary_api_hint')).toBeTruthy();
    cleanup();
    show(cellar(), { output_id: 'pump' });
    openAdvanced();
    expect(screen.queryByText('remote_outputs.momentary_api_hint')).toBeNull();
    cleanup();
    show({ id: 'cellar', protocol: 'mqtt', mqtt: { outputs: [{ id: 'pump' }] } }, { output_id: 'pump', momentary_turn_on: '500ms' });
    openAdvanced();
    expect(screen.queryByText('remote_outputs.momentary_api_hint')).toBeNull();
  });
});

describe('RemoteInputForm', () => {
  const show = (device: object, more = {}, initialTab?: string) => render(
    <Holder start={{ remote_source: 'boneio_api', device_id: 'cellar', ...more }}>
      {(data, onChange) => (
        <FormRenderer
          {...({ schema: {}, value: [], editingIndex: 0, attemptedSubmit: false } as unknown as React.ComponentProps<typeof FormRenderer>)}
          sectionType="remote_inputs" editingItem={data} allRemoteDevices={[device] as never} initialTab={initialTab}
          onChange={onChange} onSave={vi.fn()} onCancel={vi.fn()} onValidationChange={vi.fn()} onInterlockGroupCreated={vi.fn()}
        />
      )}
    </Holder>,
  );
  const switcher = () => screen.queryByRole('button', { name: /binary_sensor/ });

  it('sets the mode from the kind of the input: a button is an event, a sensor may be either', () => {
    show(cellar());
    expect(optionText('stairs')).toBe('Stairs (stairs)');
    pick('stairs');
    expect(shown).toMatchObject({ input_id: 'stairs', mode: 'event', name: 'Stairs' });
    expect(switcher()).toBeNull();
    pick('door');
    expect(shown).toMatchObject({ input_id: 'door', name: 'Door' });
    expect(shown.mode).toBeUndefined();
    expect(switcher()).toBeTruthy();
  });

  it('warns about a button saved in the other mode, and lets it be put right', () => {
    show(cellar(), { input_id: 'stairs', name: 'Stairs' });
    expect(screen.getByText('inputs.remote_button_note')).toBeTruthy();
    expect(switcher()).toBeTruthy();
  });

  it('says whose actions these are, once an input is chosen', () => {
    show(cellar(), { name: '' });
    expect(screen.queryByText('inputs.remote_own_actions')).toBeNull();
    cleanup();
    show(cellar(), { input_id: 'stairs', name: 'Stairs', mode: 'event' });
    expect(screen.getByText('inputs.remote_own_actions')).toBeTruthy();
  });

  it('says when the list is older and when the input is gone there', () => {
    show(cellar({ _link: 'api_off' }), { input_id: 'old', name: 'Old' });
    expect(screen.getByText('remote_devices.list_stored')).toBeTruthy();
    expect(select('old').value).toBe('old');
    expect(screen.getByText('remote_devices.item_missing_note old')).toBeTruthy();
  });

  it("leaves a button's clicks to the other controller, and a sensor's to this one", () => {
    show(cellar(), { input_id: 'stairs', mode: 'event' }, 'advanced');
    expect(screen.getByText('inputs.remote_button_timings')).toBeTruthy();
    expect(screen.queryByText('event_form.double_click_duration')).toBeNull();
    cleanup();
    show(cellar(), { input_id: 'door', mode: 'event' }, 'advanced');
    expect(screen.queryByText('inputs.remote_button_timings')).toBeNull();
    expect(screen.getByText('event_form.double_click_duration')).toBeTruthy();
  });

  it('asks for periodic long presses there once, only for a hold that goes on', () => {
    const long = (action: object) => ({ input_id: 'stairs', mode: 'event', actions: { long: [{ action: 'output', boneio_output: 'l', ...action }] } });
    const hint = () => screen.queryAllByText('inputs.remote_hold_hint').length;
    show(cellar(), long({ action_output: 'BRIGHTNESS_UP', repeat: true }), 'long');
    expect(hint()).toBe(1);
    cleanup();
    show(cellar(), long({ action_output: 'TOGGLE' }), 'long');
    expect(hint()).toBe(0);
    cleanup();
    // Detected here from a sensor's state: nothing to set there.
    show(cellar(), { ...long({ action_output: 'BRIGHTNESS_UP', repeat: true }), input_id: 'door' }, 'long');
    expect(hint()).toBe(0);
  });
});

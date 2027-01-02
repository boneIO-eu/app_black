// @vitest-environment jsdom
/** An output of a device with MQTT topics of its own, such as an alarm panel: typed in, not picked. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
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
  SelectItem: ({ value }: { value: string }) => <option value={value}>{value}</option>,
}));
vi.mock('@/api/zigbee', () => ({ useZigbeeBridges: () => [] }));

import RemoteOutputForm from './RemoteOutputForm';

const devices = [
  { id: 'ropam_c4', name: 'Ropam c4', protocol: 'mqtt', device_type: 'generic' },
  { id: 'blk1', name: 'Garage', protocol: 'mqtt', device_type: 'boneio_black', mqtt: { outputs: [{ id: 'out_01' }] } },
  { id: 'old', name: 'Old', protocol: 'mqtt', device_type: 'generic', mqtt: { outputs: [{ id: 'relay' }] } },
] as never;
const siren = {
  id: 'ropam_c4_out1', name: 'Syrena', remote_source: 'mqtt', device_id: 'ropam_c4', output_id: 'out1',
  command_topic: 'n64/c4/cmd/out/1', topic: 'n64/c4/out1', payload_on: '1', payload_off: '0', availability_topic: 'n64/c4/stat',
};

function show(data: object, isNew = false) {
  const onChange = vi.fn();
  const onValidationChange = vi.fn();
  render(<RemoteOutputForm data={data as never} onChange={onChange} onValidationChange={onValidationChange} isNew={isNew}
    allRemoteDevices={devices} existingItems={[data] as never} editingIndex={0} />);
  return { onChange, hasErrors: () => onValidationChange.mock.lastCall?.[0] };
}
const field = (name: string) => screen.queryByLabelText(`remote_outputs.${name}`) as HTMLInputElement | null;

describe('RemoteOutputForm on a device with topics of its own', () => {
  afterEach(() => cleanup());

  it('shows an imported output with its device and topics, and keeps them as the name changes', () => {
    const { onChange, hasErrors } = show(siren);
    expect(screen.getByDisplayValue('ropam_c4')).toBeTruthy();
    expect(field('output_entity')!.value).toBe('out1');
    expect(['command_topic', 'topic', 'payload_on', 'payload_off', 'availability_topic'].map((f) => field(f)!.value))
      .toEqual(['n64/c4/cmd/out/1', 'n64/c4/out1', '1', '0', 'n64/c4/stat']);
    expect(hasErrors()).toBe(false);
    fireEvent.change(screen.getByDisplayValue('Syrena'), { target: { value: 'Syrena tył' } });
    expect(onChange).toHaveBeenLastCalledWith({ ...siren, name: 'Syrena tył' });
  });

  it('drops the topics with the device they are of', () => {
    const { onChange } = show(siren);
    fireEvent.change(screen.getByDisplayValue('ropam_c4'), { target: { value: 'blk1' } });
    expect(onChange).toHaveBeenLastCalledWith(
      { id: 'ropam_c4_out1', name: 'Syrena', remote_source: 'mqtt', device_id: 'blk1', output_id: '' });
  });

  it('needs a command topic only when something else of the topics is given', () => {
    const plain = { remote_source: 'mqtt', device_id: 'ropam_c4', output_id: 'out1' };
    expect(show(plain).hasErrors()).toBe(false);
    cleanup();
    expect(show({ ...plain, topic: 'n64/c4/out1' }).hasErrors()).toBe(true);
  });

  it.each([['blk1', 'out_01'], ['old', 'relay']])('lets one be picked where %s lists its outputs', (device_id, output_id) => {
    show({ remote_source: 'mqtt', device_id, output_id });
    expect(field('command_topic')).toBeNull();
    expect(screen.getByDisplayValue(output_id).tagName).toBe('SELECT');
  });
});

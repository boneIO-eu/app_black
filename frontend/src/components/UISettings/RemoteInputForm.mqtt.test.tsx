// @vitest-environment jsdom
/**
 * An MQTT input: the JSON field and the device's own on/off words, only for
 * an MQTT source, and an emptied field leaves no key in the saved entry.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import RemoteInputForm, { type RemoteInputData } from './RemoteInputForm';

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock('@/api/axios', () => ({ default: { get: vi.fn(() => Promise.resolve({ data: {} })), post: vi.fn() } }));

const FIELDS = ['inputs.mqtt_value_key', 'inputs.mqtt_payload_on', 'inputs.mqtt_payload_off'];

function renderForm(data: RemoteInputData, onChange = vi.fn()) {
  render(
    <RemoteInputForm
      data={{ id: 'zone', device_id: 'ropam', input_id: 'in1', ...data }}
      onChange={onChange}
      onSave={vi.fn()}
      onCancel={vi.fn()}
      isNew={false}
    />,
  );
  return onChange;
}

describe('RemoteInputForm - MQTT', () => {
  afterEach(() => cleanup());

  it('shows the fields for an MQTT source only', () => {
    renderForm({ remote_source: 'mqtt' });
    for (const label of FIELDS) expect(screen.getByLabelText(label)).toBeTruthy();
    cleanup();
    renderForm({ remote_source: 'esphome_api' });
    for (const label of FIELDS) expect(screen.queryByText(label)).toBeNull();
  });

  it('shows the topic a boneIO Black publishes the input on, and the bare id for another device', () => {
    const show = (device_type?: 'generic') => {
      render(
        <RemoteInputForm
          data={{ id: 'x', device_id: 'blk_mix', input_id: 'in_01', remote_source: 'mqtt' }}
          allRemoteDevices={[{ id: 'blk_mix', name: 'Mix', protocol: 'mqtt', device_type }]}
          onChange={vi.fn()} onSave={vi.fn()} onCancel={vi.fn()} isNew={false}
        />,
      );
    };
    show();
    expect(screen.getByPlaceholderText('boneio/blk_mix/input/in_01')).toBeTruthy();
    cleanup();
    show('generic');
    expect(screen.getByPlaceholderText('blk_mix/input/in_01')).toBeTruthy();
  });

  it('puts what is typed into the entry', () => {
    const onChange = renderForm({ remote_source: 'mqtt' });
    fireEvent.change(screen.getByLabelText('inputs.mqtt_value_key'), { target: { value: 'zones.0' } });
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ value_key: 'zones.0' }));
    fireEvent.change(screen.getByLabelText('inputs.mqtt_payload_off'), { target: { value: 'disarmed' } });
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ payload_off: 'disarmed' }));
  });

  it('an emptied field leaves no key in what is saved', () => {
    const onChange = renderForm({ remote_source: 'mqtt', payload_on: 'triggered' });
    fireEvent.change(screen.getByLabelText('inputs.mqtt_payload_on'), { target: { value: '' } });
    const saved = JSON.parse(JSON.stringify(onChange.mock.lastCall![0]));
    expect('payload_on' in saved).toBe(false);
  });
});

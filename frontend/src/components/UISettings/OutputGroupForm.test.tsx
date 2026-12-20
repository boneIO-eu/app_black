// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn(async () => ({ data: {} })), post: vi.fn() } }));
vi.mock('@/api/zigbee', () => ({ useZigbeeBridges: () => [] }));

import OutputGroupForm from './OutputGroupForm';
import { clearPendingRemoteOutputs, pendingRemoteOutputs } from './helpers/pendingRemoteOutputs';

describe('OutputGroupForm - remote outputs', () => {
  afterEach(() => { cleanup(); clearPendingRemoteOutputs(); });

  it('offers an output a device reports with no entry, and picks it as a pending entry', () => {
    const onChange = vi.fn();
    render(
      <OutputGroupForm
        data={{ id: 'g', outputs: [] }}
        onChange={onChange}
        allOutputs={[{ id: 'out_01', boneio_output: 'out_01', name: 'Kuchnia' }] as never}
        allRemoteDevices={[{ id: 'black2', name: 'Black 2', protocol: 'mqtt', mqtt: { outputs: [{ id: 'out_05', name: 'Salon', type: 'light' }] } }] as never}
      />,
    );
    fireEvent.click(screen.getByText('groups.select_outputs'));
    expect(screen.getByText('Kuchnia')).toBeTruthy();
    fireEvent.click(screen.getByText('Salon'));
    const [picked] = onChange.mock.lastCall![0].outputs;
    expect(pendingRemoteOutputs()).toEqual([expect.objectContaining({ id: picked, device_id: 'black2', output_id: 'out_05' })]);
  });

  it('stores an entry without its own id under the id the controller registers it by', () => {
    const onChange = vi.fn();
    render(
      <OutputGroupForm
        data={{ id: 'g', outputs: [] }}
        onChange={onChange}
        allOutputs={[{ device_id: 'dr-8ch', output_id: 'relay-1', remote_source: 'esphome_api', name: 'Pompa' }] as never}
      />,
    );
    fireEvent.click(screen.getByText('groups.select_outputs'));
    fireEvent.click(screen.getByText('Pompa'));
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ outputs: ['dr_8ch_relay_1'] }));
  });

  it('gives a new entry an id no group has, this one included', () => {
    const onChange = vi.fn();
    render(
      <OutputGroupForm
        data={{ id: 'black_2_salon_2', outputs: [] }}
        onChange={onChange}
        allOutputGroups={[{ id: 'black_2_salon', outputs: ['out_01'] }]}
        allRemoteDevices={[{ id: 'black2', name: 'Black 2', protocol: 'mqtt', mqtt: { outputs: [{ id: 'out_05', name: 'Salon' }] } }] as never}
      />,
    );
    fireEvent.click(screen.getByText('groups.select_outputs'));
    fireEvent.click(screen.getByText('Salon'));
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ outputs: ['black_2_salon_3'] }));
  });

  it('shows a member stored with dashes under the id the controller knows, and keeps it so', () => {
    const onChange = vi.fn();
    render(
      <OutputGroupForm
        data={{ id: 'g', outputs: ['dr-8ch_relay-1'] }}
        onChange={onChange}
        allOutputs={[
          { device_id: 'dr-8ch', output_id: 'relay-1', remote_source: 'esphome_api', name: 'Pompa' },
          { id: 'out_01', boneio_output: 'out_01', name: 'Kuchnia' },
        ] as never}
      />,
    );
    // Its chip is there (and opens the list): the member is recognised.
    fireEvent.click(screen.getByText('Pompa'));
    fireEvent.click(screen.getByText('Kuchnia'));
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ outputs: ['dr_8ch_relay_1', 'out_01'] }));
  });
});

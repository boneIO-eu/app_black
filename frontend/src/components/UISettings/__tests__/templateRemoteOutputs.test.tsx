// @vitest-environment jsdom
/**
 * Template and sensor forms offer the outputs remote devices report like the
 * action editor does: picking one makes a pending entry whose id the field
 * holds, and the save of a section naming it writes the entry first.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('../../../hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn(() => Promise.resolve({ data: {} })) } }));
const appendSectionEntries = vi.hoisted(() => vi.fn(() => Promise.resolve(true)));
vi.mock('@/api/zigbee', async (orig) => ({
  ...(await orig<typeof import('@/api/zigbee')>()),
  useZigbeeBridges: () => [],
  appendSectionEntries,
}));

import { clearPendingRemoteOutputs, flushPendingRemoteOutputs, pendingRemoteOutputs } from '../helpers/pendingRemoteOutputs';
import VirtualEnergySensorForm from '../VirtualEnergySensorForm';
import ThermostatForm from '../ThermostatForm';
import type { RemoteDevice } from '../ActionFields/types';
import type { ThermostatData } from '../helpers/thermostatHelpers';

const black = {
  id: 'blk_x', name: 'Black garaz', protocol: 'mqtt', device_type: 'boneio_black',
  mqtt: { outputs: [{ id: 'out_02', name: 'Lampa' }] },
} as unknown as RemoteDevice;
const entry = { id: 'black_garaz_lampa', device_id: 'blk_x', output_id: 'out_02' };

afterEach(() => { cleanup(); clearPendingRemoteOutputs(); appendSectionEntries.mockClear(); });

describe('picking a remote device output in a form', () => {
  it('energy sensor: makes the pending entry and sets its id in output_id', () => {
    const onChange = vi.fn();
    render(
      <VirtualEnergySensorForm
        data={{ name: 'Lampa' } as never} onChange={onChange} onSave={vi.fn()} onCancel={vi.fn()} isNew
        allOutputs={[]} allRemoteDevices={[black as never]}
      />,
    );
    fireEvent.click(screen.getByText('virtual_energy_sensor.select_output'));
    fireEvent.click(screen.getByText('Lampa'));
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ output_id: 'black_garaz_lampa' }));
    expect(pendingRemoteOutputs()).toEqual([expect.objectContaining(entry)]);
  });

  it('thermostat: makes the pending entry and sets its id in output_id', () => {
    const onChange = vi.fn();
    render(
      <ThermostatForm
        data={{ platform: 'thermostat', name: 'T' } as ThermostatData} onChange={onChange}
        allOutputs={[]} allRemoteDevices={[black as never]} allAreas={[]} allSensors={[]}
        allInputs={[]} allRemoteInputs={[]} allModbusDevices={[]}
      />,
    );
    fireEvent.click(screen.getByText('template.select_output'));
    fireEvent.click(screen.getByText('Lampa'));
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ output_id: 'black_garaz_lampa' }));
    expect(pendingRemoteOutputs()).toEqual([expect.objectContaining(entry)]);
  });

  it('thermostat: says under a remote output that switching off needs the device back', () => {
    render(
      <ThermostatForm
        data={{ platform: 'thermostat', name: 'T', output_id: 'lampa' } as ThermostatData} onChange={vi.fn()}
        allOutputs={[{ id: 'lampa', device_id: 'blk_x', output_id: 'out_02' } as never]} allAreas={[]} allSensors={[]}
        allInputs={[]} allRemoteInputs={[]} allModbusDevices={[]}
      />,
    );
    expect(screen.getByText('template.remote_output_hint')).toBeTruthy();
  });
});

describe('flushPendingRemoteOutputs', () => {
  it('writes an entry a template names in output_id, in a list of ids, and none that is not named', async () => {
    const { pickDeviceTarget } = await import('../helpers/pendingRemoteOutputs');
    const { deviceOutputCandidates } = await import('../helpers/deviceEntries');
    const [lampa] = deviceOutputCandidates([black], ['switch'], []);
    pickDeviceTarget(lampa, []);
    expect(await flushPendingRemoteOutputs([{ platform: 'thermostat', output_id: 'other' }])).toBeNull();
    const flushed = await flushPendingRemoteOutputs([{ platform: 'thermostat', output_id: 'black_garaz_lampa' }]);
    expect(flushed?.entries).toEqual([expect.objectContaining(entry)]);
    expect(appendSectionEntries).toHaveBeenCalledWith('remote_outputs', [expect.objectContaining(entry)]);
    expect(pendingRemoteOutputs()).toEqual([]);

    pickDeviceTarget(lampa, []);
    const inList = await flushPendingRemoteOutputs([{ platform: 'irrigation', water_sources: [{ outputs: ['black_garaz_lampa'] }] }]);
    expect(inList?.entries).toHaveLength(1);
  });
});

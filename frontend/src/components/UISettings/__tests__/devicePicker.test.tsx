// @vitest-environment jsdom
/**
 * An output a remote boneIO Black (MQTT, CAN) or an ESPHome device reports,
 * with no remote_outputs entry yet, is picked in the action editor like any
 * output; the entry waits for the action's save, as a Zigbee one does.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

import { deviceOutputCandidates, draftDeviceOutput } from '../helpers/deviceEntries';
import { clearPendingRemoteOutputs, pendingRemoteOutputs } from '../helpers/pendingRemoteOutputs';
import OutputAction from '../ActionFields/OutputAction';
import type { RemoteDevice } from '../ActionFields/types';

const black = {
  id: 'blk_x', name: 'Black garaż', protocol: 'mqtt', device_type: 'boneio_black',
  mqtt: { outputs: [{ id: 'out_01', name: 'Brama' }, { id: 'out_02', name: 'Lampa' }], covers: [{ id: 'c1', name: 'Roleta' }] },
} as unknown as RemoteDevice;
const esp = {
  id: 'esp', name: 'ESP', protocol: 'esphome_api',
  esphome_api: { switches: [{ id: 'relay', name: 'Relay' }], lights: [{ id: 'led', name: 'LED' }], covers: [] },
} as unknown as RemoteDevice;
const slave = {
  id: 'salon', name: 'Salon', protocol: 'can', _can_outputs: [
    { id: 'strip', name: 'Strip', type: 'led' }, { id: 'OUT_17', name: 'OUT 17', type: 'light' }, { id: 'OUT_18', name: 'OUT 18', type: 'switch' },
  ],
} as unknown as RemoteDevice;
const wled = { id: 'wled', name: 'WLED', protocol: 'wled' } as unknown as RemoteDevice;

describe('device output candidates', () => {
  it('lists what each device reports, by kind, except outputs that already have an entry', () => {
    const have = [{ device_id: 'blk_x', output_id: 'out_01' }];
    const all = deviceOutputCandidates([black, esp, slave, wled], ['switch', 'light'], have);
    expect(all.map((c) => `${c.device.id}/${c.id}:${c.kind}`)).toEqual([
      'blk_x/out_02:switch', 'esp/relay:switch', 'esp/led:light', 'salon/strip:light',
      'salon/OUT_17:light', 'salon/OUT_18:switch',
    ]);
    expect(deviceOutputCandidates([black], ['cover'], []).map((c) => c.id)).toEqual(['c1']);
  });

  it('drafts an entry on the device, with a free id', () => {
    const [lampa] = deviceOutputCandidates([black], ['switch'], [{ device_id: 'blk_x', output_id: 'out_01' }]);
    expect(draftDeviceOutput(lampa, ['black_garaz_lampa'])).toEqual({
      id: 'black_garaz_lampa_2', name: 'Lampa', remote_source: 'mqtt',
      device_id: 'blk_x', output_id: 'out_02', output_type: 'switch',
    });
  });
});

describe('OutputAction - an output of a remote Black with no entry', () => {
  afterEach(() => { cleanup(); clearPendingRemoteOutputs(); });

  it('is offered under its device and picking it makes the entry the action points at', () => {
    const onUpdate = vi.fn();
    render(
      <OutputAction
        action={{ action: 'output', boneio_output: '' }}
        onUpdate={onUpdate}
        t={(key: string) => key}
        allOutputs={[]}
        allOutputGroups={[]}
        allRemoteDevices={[black]}
        actionOutputOptions={['TOGGLE', 'ON', 'OFF']}
      />,
    );
    fireEvent.click(screen.getByText('event_form.select_output'));
    fireEvent.click(screen.getByText('Lampa'));
    expect(onUpdate).toHaveBeenCalledWith('__batch', expect.objectContaining({ boneio_output: 'black_garaz_lampa' }));
    expect(pendingRemoteOutputs()).toEqual([expect.objectContaining({ id: 'black_garaz_lampa', device_id: 'blk_x', output_id: 'out_02' })]);
  });
});

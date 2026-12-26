import { describe, it, expect } from 'vitest';
import { bindingLabel, bindingTooltip, extractInputs, extractOutputs } from './BindingMatrix';

/** A remote output is bound by an output or cover action on its remote_outputs id. */
describe('BindingMatrix - remote outputs', () => {
  const formData = {
    local_inputs: [{
      id: 'in_01',
      actions: {
        single: [{ action: 'output', boneio_output: 'esp_hall_lamp' }],
        double: [{ action: 'cover', boneio_cover: 'blind', action_cover: 'OPEN' }],
      },
    }],
    remote_outputs: [
      { device_id: 'esp-hall', output_id: 'lamp', output_type: 'light' },
      { id: 'blind', device_id: 'esp', output_id: 'c1', output_type: 'cover' },
    ],
  } as Parameters<typeof extractOutputs>[0];

  it('puts the binding under the remote output column', () => {
    const columns = extractOutputs(formData);
    const [row] = extractInputs(formData);
    const columnIds = new Set(columns.map((c) => c.id));

    expect(row.bindings.map((b) => b.targetId)).toEqual(['esp_hall_lamp', 'blind']);
    for (const b of row.bindings) expect(columnIds.has(b.targetId)).toBe(true);
    expect(columns.find((c) => c.id === 'esp_hall_lamp')?.remoteDevice).toBe('esp-hall');
  });
});

describe('BindingMatrix - melodies', () => {
  it('tells a melody from turning the buzzer on', () => {
    const [row] = extractInputs({
      local_inputs: [{ id: 'in_01', actions: { single: [
        { action: 'output', boneio_output: 'buzzer', action_output: 'ON', melody: 'sos' },
        { action: 'output', boneio_output: 'buzzer', action_output: 'ON' },
      ] } }],
    } as Parameters<typeof extractInputs>[0]);
    const t = (key: string) => key;
    expect(row.bindings.map((b) => bindingLabel(b, t))).toEqual(['1× actions.short_melody', '1× actions.short_on']);
    expect(row.bindings.map((b) => bindingTooltip(b, t))).toEqual(['single → actions.melody melody sos', 'single → ON']);
  });
});

describe('BindingMatrix - remote inputs', () => {
  const formData = {
    remote_inputs: [
      { remote_source: 'can', device_id: 'black_2', input_id: '3', name: 'Hall' },
      { remote_source: 'esphome_api', device_id: 'esp1', input_id: 'btn', mode: 'event' },
    ],
  } as unknown as Parameters<typeof extractInputs>[0];

  it('reads device_id and input_id, and the kind from mode (binary_sensor by default)', () => {
    const [can, esp] = extractInputs(formData);
    expect(can).toMatchObject({ id: 'black_2/3', name: 'Hall', remoteDevice: 'black_2', inputKind: 'binary_sensor', index: 0 });
    expect(esp).toMatchObject({ id: 'esp1/btn', name: 'btn', remoteDevice: 'esp1', inputKind: 'event', index: 1 });
  });
});

describe('BindingMatrix - columns', () => {
  const formData = {
    local_inputs: [{
      id: 'in_01',
      _type: 'event',
      actions: {
        single: [{ action: 'cover', boneio_cover: 'cover_out_01_out_02' }],
        double: [{ action: 'output', boneio_output: 'all_lights' }],
        long: [{ action: 'cover', boneio_cover: 'all_blinds' }],
      },
    }],
    cover: [{ open_relay: 'OUT_01', close_relay: 'OUT_02', name: 'Salon' }],
    remote_outputs: [{ id: 'esp_blind', device_id: 'esp', output_id: 'c1', output_type: 'cover' }],
    output_group: [{ id: 'all_lights', outputs: ['a', 'b'], output_type: 'light' }],
    cover_group: [{ id: 'all_blinds', covers: ['cover_out_01_out_02', 'esp_blind'] }],
  } as unknown as Parameters<typeof extractOutputs>[0];

  it('keys a cover without its own id as cover_<open>_<close>, as actions name it', () => {
    const cover = extractOutputs(formData).find((c) => c.section === 'cover');
    expect(cover).toMatchObject({ id: 'cover_out_01_out_02', name: 'Salon', index: 0 });
    expect(cover?.remoteDevice).toBeUndefined();
  });

  it('gives output and cover groups columns, so every binding has a cell', () => {
    const columnIds = new Set(extractOutputs(formData).map((c) => c.id));
    const [row] = extractInputs(formData);
    expect(row.bindings).toHaveLength(3);
    for (const b of row.bindings) expect(columnIds.has(b.targetId)).toBe(true);
    const groups = extractOutputs(formData).filter((c) => c.type === 'group');
    expect(groups.map((g) => [g.id, g.section, g.outputType])).toEqual([
      ['all_lights', 'output_group', 'light'],
      ['all_blinds', 'cover_group', 'cover'],
    ]);
  });

  it('marks a remote cover by its device, in remote_outputs', () => {
    const remote = extractOutputs(formData).find((c) => c.id === 'esp_blind');
    expect(remote).toMatchObject({ type: 'cover', remoteDevice: 'esp', section: 'remote_outputs', index: 0 });
  });
});

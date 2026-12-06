/**
 * Tests for itemValidation helper — validateItem and areAllItemsUsed.
 */
import { describe, it, expect } from 'vitest';
import { validateItem, areAllItemsUsed } from '../helpers/itemValidation';

const t = (key: string) => key;

describe('validateItem', () => {
  it('binary_sensor requires boneio_input', () => {
    expect(validateItem('binary_sensor', {}, t).isValid).toBe(false);
    expect(validateItem('binary_sensor', { boneio_input: 'in_01' }, t).isValid).toBe(true);
  });

  it('event requires boneio_input', () => {
    expect(validateItem('event', {}, t).isValid).toBe(false);
    expect(validateItem('event', { boneio_input: 'in_02' }, t).isValid).toBe(true);
  });

  it('local_inputs validates based on _type', () => {
    expect(validateItem('local_inputs', { _type: 'event', boneio_input: 'in_03' }, t).isValid).toBe(true);
    expect(validateItem('local_inputs', { _type: 'binary_sensor' }, t).isValid).toBe(false);
  });

  it('remote_inputs requires id or name', () => {
    expect(validateItem('remote_inputs', {}, t).isValid).toBe(false);
    expect(validateItem('remote_inputs', { id: 'motion' }, t).isValid).toBe(true);
    expect(validateItem('remote_inputs', { name: 'PIR Sensor' }, t).isValid).toBe(true);
  });

  it('output on the controller needs boneio_output', () => {
    expect(validateItem('output', {}, t).isValid).toBe(false);
    expect(validateItem('output', { boneio_output: 'OUT_01' }, t).isValid).toBe(true);
  });

  it('output on an MCP expander needs expander, pin, type and id', () => {
    const full = { kind: 'mcp', mcp_id: 'mcp_ext_1', pin: 0, output_type: 'switch', id: 'pump' };
    expect(validateItem('output', full, t).isValid).toBe(true);
    for (const key of ['mcp_id', 'pin', 'output_type', 'id'] as const) {
      const { [key]: _dropped, ...rest } = full;
      expect(validateItem('output', rest, t).isValid).toBe(false);
    }
  });

  it('output of another kind set up in YAML saves with its id', () => {
    expect(validateItem('output', { kind: 'pcf', pin: 3, id: 'x' }, t).isValid).toBe(true);
    expect(validateItem('output', { kind: 'pcf', pin: 3 }, t).isValid).toBe(false);
  });

  it('output requires boneio_output', () => {
    expect(validateItem('output', {}, t).isValid).toBe(false);
    expect(validateItem('output', { boneio_output: 'rel_01' }, t).isValid).toBe(true);
  });

  it('cover requires all relay/time fields', () => {
    expect(validateItem('cover', { open_relay: 'rel_01' }, t).isValid).toBe(false);
    expect(validateItem('cover', {
      open_relay: 'rel_01', close_relay: 'rel_02', open_time: '30s', close_time: '30s',
    }, t).isValid).toBe(true);
  });

  it('modbus_devices rejects update_interval < 1s', () => {
    const result = validateItem('modbus_devices', {
      address: 1, model: 'sdm120', update_interval: '500ms',
    }, t);
    expect(result.isValid).toBe(false);
  });

  it('remote_devices requires id, name, protocol + host for esphome', () => {
    expect(validateItem('remote_devices', { id: 'x', name: 'X', protocol: 'mqtt' }, t).isValid).toBe(true);
    expect(validateItem('remote_devices', { id: 'x', name: 'X', protocol: 'esphome_api' }, t).isValid).toBe(false);
    expect(validateItem('remote_devices', {
      id: 'x', name: 'X', protocol: 'esphome_api', esphome_api: { host: '192.168.1.5' },
    }, t).isValid).toBe(true);
  });

  it('template requires platform', () => {
    expect(validateItem('template', {}, t).isValid).toBe(false);
    expect(validateItem('template', { platform: 'thermostat', sensor_id: 's', output_id: 'o' }, t).isValid).toBe(true);
  });

  it('unknown section type always valid', () => {
    expect(validateItem('unknown_thing', {}, t).isValid).toBe(true);
  });
});

describe('areAllItemsUsed', () => {
  const schema = { items: { properties: { boneio_input: { enum: ['in_01', 'in_02', 'in_03'] } } } };

  it('returns false when inputs remain', () => {
    const result = areAllItemsUsed(
      'binary_sensor', [{ boneio_input: 'in_01' }], schema, undefined,
      [{ boneio_input: 'in_01' }], [],
    );
    expect(result).toBe(false);
  });

  it('returns true when all inputs used', () => {
    const result = areAllItemsUsed(
      'local_inputs', [], schema, undefined,
      [{ boneio_input: 'in_01' }],
      [{ boneio_input: 'in_02' }, { boneio_input: 'in_03' }],
    );
    expect(result).toBe(true);
  });

  it('handles case-insensitive input matching', () => {
    const result = areAllItemsUsed(
      'event', [], schema, undefined,
      [{ boneio_input: 'IN_01' }, { boneio_input: 'IN_02' }, { boneio_input: 'IN_03' }], [],
    );
    expect(result).toBe(true);
  });

  it('never blocks adding an output: one may go on an expander', () => {
    const used = Array.from({ length: 32 }, (_, i) => ({ boneio_output: `OUT_${i + 1}` }));
    expect(areAllItemsUsed('output', used, schema, '32x10A', [], [])).toBe(false);
  });

  it('returns false for non-input sections', () => {
    expect(areAllItemsUsed('sensor', [], schema, undefined, [], [])).toBe(false);
  });
});

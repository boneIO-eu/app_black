import { describe, it, expect } from 'vitest';
import { extractInputs, extractOutputs } from './BindingMatrix';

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

import { expect, it } from 'vitest';
import { countHardware } from './hardwareErrors';

it('counts the hardware only', () => {
  expect(countHardware([{ type: 'expander' }, { type: 'config' }, { type: 'output' }])).toBe(2);
  expect(countHardware([{ type: 'config' }])).toBe(0);
  expect(countHardware(undefined)).toBe(0);
});

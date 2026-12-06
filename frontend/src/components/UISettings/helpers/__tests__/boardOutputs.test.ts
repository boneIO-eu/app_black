import { describe, it, expect } from 'vitest';
import { boardOutputs } from '../boardOutputs';

describe('boardOutputs', () => {
  it.each([
    ['32x10A', 32, 'OUT_32'], ['32x5', 32, 'OUT_32'], ['24x16A', 24, 'OUT_24'], ['48x4a', 48, 'OUT_48'],
    ['cover', 32, '16_down'], ['Cover Mix', 16, '08_down'], ['cm', 16, '08_down'],
  ])('%s has %i outputs ending at %s', (type, count, last) => {
    const outs = boardOutputs(type);
    expect(outs).toHaveLength(count);
    expect(outs[outs.length - 1]).toBe(last);
  });

  it('an unset or unknown type has none, not a made-up OUT_01-49', () => {
    expect(boardOutputs(undefined)).toEqual([]);
    expect(boardOutputs('custom')).toEqual([]);
  });
});

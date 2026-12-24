import { describe, expect, it } from 'vitest';
import { addedEntries, convertTimeperiodToMilliseconds, dropDisplayOnlyKeys } from './configSchemaUtils';

describe('convertTimeperiodToMilliseconds', () => {
  // Every unit TimePeriod.__str__ writes, as GET /api/config now serves it.
  it.each([
    ['2500us', 2.5],
    ['120ms', 120],
    ['30s', 30_000],
    ['1min', 60_000],
    ['2h', 7_200_000],
    ['1d', 86_400_000],
    ['30', 30],
  ])('reads %s', (value, ms) => {
    expect(convertTimeperiodToMilliseconds(value)).toBe(ms);
  });
});

describe('dropDisplayOnlyKeys', () => {
  it('keeps a CAN slave\'s live outputs out of the file but keeps _type', () => {
    const item: Record<string, unknown> = {
      id: 'black_22fda742', protocol: 'can', _type: 'event',
      _can_outputs: [{ id: 'OUT_17', state: 'ON' }], _can_covers: [], _device_name: 'Floor',
    };
    dropDisplayOnlyKeys(item);
    expect(item).toEqual({ id: 'black_22fda742', protocol: 'can', _type: 'event' });
  });
});

describe('addedEntries', () => {
  const held = [{ id: 'a', name: 'A', _link: 'offline' }];

  it('finds what was only added, whatever the order of keys and the display-only ones', () => {
    expect(addedEntries(held, [{ name: 'A', id: 'a' }, { id: 'b' }])).toEqual([{ id: 'b' }]);
    expect(addedEntries(held, [{ id: 'a', name: 'A' }])).toEqual([]);
    expect(addedEntries(undefined, [{ id: 'b' }])).toEqual([{ id: 'b' }]);
  });

  it('is null for a change, a removal, or no list', () => {
    expect(addedEntries(held, [{ id: 'a', name: 'B' }, { id: 'b' }])).toBeNull();
    expect(addedEntries(held, [])).toBeNull();
    expect(addedEntries(held, { id: 'a' })).toBeNull();
  });
});

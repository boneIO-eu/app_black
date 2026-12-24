import { describe, expect, it } from 'vitest';
import { addedEntries, convertFormDataToOriginalTypes, convertTimeperiodToMilliseconds, dropDisplayOnlyKeys } from './configSchemaUtils';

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

describe('convertFormDataToOriginalTypes', () => {
  const duration = { type: 'string', 'x-timeperiod': true };
  const zones = { type: 'array', items: { type: 'object', properties: { id: { type: 'string' }, run_duration: duration } } };
  const schema = {
    type: 'array',
    items: { type: 'object', properties: { id: { type: 'string' }, bounce_time: duration, zones, limits: { type: 'object', properties: { delay: duration } } } },
  };
  // In the form as numbers of ms.
  const garden = { id: 'garden', zones: [{ id: 'lawn', run_duration: 600_000 }, { id: 'hedge', run_duration: 90_000 }], limits: { delay: 5000 } };
  const written = { id: 'garden', zones: [{ id: 'lawn', run_duration: '10min' }, { id: 'hedge', run_duration: '90s' }], limits: { delay: '5s' } };

  it('takes the types of an entry from itself, not from the one deleted before it', () => {
    const originals = [{ id: 'a', address: 1 }, { id: 'b', address: '0x2a' }, { id: 'c', address: 7 }];
    expect(convertFormDataToOriginalTypes([{ id: 'b', address: '0x2a' }, { id: 'c', address: '7' }], originals, schema))
      .toEqual([{ id: 'b', address: '0x2a' }, { id: 'c', address: 7 }]);
  });

  it('writes the durations inside an entry with their unit after another was deleted', () => {
    // As a bare number the controller reads them as seconds.
    expect(convertFormDataToOriginalTypes([garden], [{ id: 'hall' }, garden], schema)).toEqual([written]);
  });

  it('writes them so in an entry that is new or has a new id, too', () => {
    expect(convertFormDataToOriginalTypes([{ ...garden, id: 'yard' }], [garden], schema)).toEqual([{ ...written, id: 'yard' }]);
    expect(convertFormDataToOriginalTypes([garden], [], schema)).toEqual([written]);
    expect(convertFormDataToOriginalTypes([garden], undefined, schema)).toEqual([written]);
  });

  it('pairs the entries inside an entry by id as well', () => {
    const entry = (...ports: object[]) => [{ id: 'x', zones: ports }];
    const originals = entry({ id: 'p1', port: 1 }, { id: 'p2', port: '0x10' });
    expect(convertFormDataToOriginalTypes(entry({ id: 'p2', port: '0x10' }), originals, schema)).toEqual(entry({ id: 'p2', port: '0x10' }));
  });

  it('tells an event from a binary sensor of the same id', () => {
    const originals = [{ id: 'in_01', _type: 'binary_sensor', pin: 1 }, { id: 'in_01', _type: 'event', pin: '0x1' }];
    expect(convertFormDataToOriginalTypes([originals[1]], originals, schema)).toEqual([originals[1]]);
  });

  it('goes by the place in the list only where neither has an id', () => {
    expect(convertFormDataToOriginalTypes([{ address: '7' }], [{ address: 1 }], schema)).toEqual([{ address: 7 }]);
    expect(convertFormDataToOriginalTypes([{ address: '0x2a' }], [{ id: 'a', address: 1 }], schema)).toEqual([{ address: '0x2a' }]);
  });
});

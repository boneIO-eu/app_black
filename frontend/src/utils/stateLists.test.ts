import { describe, expect, it } from 'vitest';
import { keepSeen, upsert } from './stateLists';

const out = (id: string, name: string, area: string | null = null) => ({ entity_id: id, state: { name, area, state: 'OFF' } });

describe('upsert', () => {
  it('replaces a renamed entry in place', () => {
    const list = [out('a', 'A'), out('b', 'B')];
    expect(upsert(list, out('a', 'Lampa')).map(e => e.state.name)).toEqual(['Lampa', 'B']);
  });

  it('takes a new area though nothing else changed', () => {
    expect(upsert([out('a', 'A')], out('a', 'A', 'taras'))[0].state.area).toBe('taras');
  });

  it('returns the same list when nothing differs', () => {
    const list = [out('a', 'A')];
    expect(upsert(list, out('a', 'A'))).toBe(list);
  });

  it('adds an entity it has not seen', () => {
    expect(upsert([out('a', 'A')], out('b', 'B'))).toHaveLength(2);
  });
});

describe('keepSeen', () => {
  it('drops what the controller no longer has', () => {
    expect(keepSeen([out('a', 'A'), out('b', 'B')], new Set(['b'])).map(e => e.entity_id)).toEqual(['b']);
  });

  it('returns the same list when all were seen', () => {
    const list = [out('a', 'A')];
    expect(keepSeen(list, new Set(['a']))).toBe(list);
  });
});

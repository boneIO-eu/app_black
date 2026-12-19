import { describe, expect, it, vi } from 'vitest';

vi.mock('./panelHelp.json', () => ({
  default: {
    version: 1,
    sections: { x: { path: 'current/x', anchor: 'top' } },
    fields: { 'x.f': { path: 'current/y', anchor: 'field-a' } },
  },
}));

import { helpUrl } from './helpUrl';

describe('helpUrl anchors', () => {
  it('appends the section anchor after the query', () => {
    expect(helpUrl('x', 'en', { embed: true })).toBe('https://boneio.eu/docs/black/current/x?embed=1#top');
  });

  it('prefers a field entry and falls back to the section', () => {
    expect(helpUrl('x', 'pl', { field: 'f' })).toBe('https://boneio.eu/pl/docs/black/current/y#field-a');
    expect(helpUrl('x', 'pl', { field: 'other' })).toBe('https://boneio.eu/pl/docs/black/current/x#top');
  });
});

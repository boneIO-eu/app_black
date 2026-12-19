import { describe, expect, it } from 'vitest';
import { ALL_SECTIONS } from '@/components/UISettings/constants/sectionDefinitions';
import panelHelp from './panelHelp.json';
import { helpUrl } from './helpUrl';

describe('helpUrl', () => {
  it('builds the embed url per language', () => {
    expect(helpUrl('can', 'en', { embed: true })).toBe(
      'https://boneio.eu/docs/black/current/configuration/canbus?embed=1',
    );
    expect(helpUrl('can', 'pl', { embed: true })).toBe(
      'https://boneio.eu/pl/docs/black/current/configuration/canbus?embed=1',
    );
  });

  it('omits embed for the new-tab url', () => {
    expect(helpUrl('can', 'en')).toBe('https://boneio.eu/docs/black/current/configuration/canbus');
  });

  it('returns null for an unknown key', () => {
    expect(helpUrl('no_such_section', 'en')).toBeNull();
  });

  it('every mapped section is a real settings section', () => {
    const names = new Set(ALL_SECTIONS.map((s) => s.name));
    for (const key of Object.keys(panelHelp.sections)) expect(names.has(key), key).toBe(true);
    for (const key of Object.keys(panelHelp.fields)) expect(names.has(key.split('.')[0]), key).toBe(true);
  });
});

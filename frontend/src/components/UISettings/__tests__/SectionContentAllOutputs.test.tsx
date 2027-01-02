// @vitest-environment jsdom
/**
 * The output table asks the controller for its interlock groups whenever
 * `allOutputs` changes. Built afresh on every render, it sent that request
 * on every keystroke in the page; it must change only with the outputs.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render } from '@testing-library/react';
import type { ConfigSection, SettingsFormData } from '../types/section';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (k: string) => k, language: 'en' }) }));

const seen: unknown[] = [];
vi.mock('../ArrayTableWidget', () => ({
  default: (props: { allOutputs: unknown }) => {
    seen.push(props.allOutputs);
    return null;
  },
}));

const { default: SectionContent } = await import('../components/SectionContent');

const section = { name: 'output', schema: {}, normalizedSchema: {}, uiSchema: {}, data: [] } as unknown as ConfigSection;

const view = (formData: SettingsFormData) => (
  <SectionContent
    activeSection="output"
    activeSectionData={section}
    formData={formData}
    originalData={formData}
    isDirty={false}
    schemaLoaded
    onSectionChange={() => {}}
    onSaveSection={async () => true}
  />
);

describe('allOutputs passed to the output table', () => {
  afterEach(() => {
    cleanup();
    seen.length = 0;
  });

  it('is the same array across renders while the outputs are unchanged', () => {
    const formData = { output: [{ id: 'a' }], remote_outputs: [{ id: 'r' }] } as SettingsFormData;
    const { rerender } = render(view(formData));
    rerender(view({ ...formData, areas: [] } as SettingsFormData));
    expect(seen.length).toBeGreaterThan(1);
    expect(seen[seen.length - 1]).toBe(seen[0]);
    expect(seen[0]).toEqual([{ id: 'a' }, { id: 'r' }]);
  });

  it('is a new array once the local or remote outputs change', () => {
    const formData = { output: [{ id: 'a' }], remote_outputs: [] } as SettingsFormData;
    const { rerender } = render(view(formData));
    const first = seen[seen.length - 1];
    rerender(view({ ...formData, output: [{ id: 'a', interlock_group: 'g' }] } as SettingsFormData));
    const second = seen[seen.length - 1];
    expect(second).not.toBe(first);
    expect(second).toEqual([{ id: 'a', interlock_group: 'g' }]);
    rerender(view({ output: [{ id: 'a', interlock_group: 'g' }], remote_outputs: [{ id: 'r' }] } as SettingsFormData));
    expect(seen[seen.length - 1]).not.toBe(second);
  });
});

// @vitest-environment jsdom
/**
 * The matrix opens the same editor as the settings sections. The lists it
 * hands that editor and the way into it must match theirs.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (k: string) => k, language: 'en' }) }));

type DialogProps = { open: boolean; sectionType: string; editingItem: unknown; allBinarySensors: unknown[]; allEvents: unknown[] };
const dialogs: DialogProps[] = [];
vi.mock('../components/EditItemDialog', () => ({
  default: (props: DialogProps) => {
    dialogs.push(props);
    return null;
  },
}));

const { default: BindingMatrix } = await import('../BindingMatrix');

const formData = {
  local_inputs: [
    { id: 'door', _type: 'binary_sensor' },
    { id: 'button', _type: 'event' },
  ],
  output: [{ id: 'lamp' }],
  remote_outputs: [{ id: 'esp_blind', device_id: 'esp', output_id: 'c1', output_type: 'cover', name: 'Esp blind' }],
};

const view = () => render(
  <BindingMatrix formData={formData} sections={[]} onSaveSection={async () => true} onUpdateFormData={() => {}} />,
);

/** The input editor is the first of the two dialogs; the last render holds its current props. */
const inputDialog = () => {
  const inputs = dialogs.filter((_, i) => i % 2 === 0);
  return inputs[inputs.length - 1];
};

describe('BindingMatrix editor', () => {
  afterEach(() => {
    cleanup();
    dialogs.length = 0;
  });

  it('splits local inputs into binary sensors and events by _type', () => {
    view();
    expect(inputDialog().allBinarySensors).toEqual([formData.local_inputs[0]]);
    expect(inputDialog().allEvents).toEqual([formData.local_inputs[1]]);
  });

  it('opens the editor from a phone for an input with nothing bound yet', () => {
    view();
    // jsdom renders the desktop and the mobile view together; the accordion row is a button
    const row = screen.getAllByText('button').map((el) => el.closest('button')).find(Boolean)!;
    expect(row.disabled).toBe(false);
    fireEvent.click(row);
    expect(inputDialog()).toMatchObject({ open: true, sectionType: 'local_inputs', editingItem: formData.local_inputs[1] });
  });

  it('lists a free remote cover under remote, not under local covers', () => {
    view();
    const remoteBlock = screen.getByText('binding_matrix.unconfigured_remote').closest('div.rounded-xl')!;
    expect(remoteBlock.textContent).toContain('Esp blind');
    const localBlock = screen.getByText('binding_matrix.unconfigured_local').closest('div.rounded-xl')!;
    expect(localBlock.textContent).not.toContain('Esp blind');
  });
});

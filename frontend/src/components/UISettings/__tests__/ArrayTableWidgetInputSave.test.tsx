// @vitest-environment jsdom
/**
 * Saving an input, output or cover in its dialog commits the section: the user
 * used to have to press Save a second time on the section bar before the device
 * saw anything, and lost every edit by leaving the page without it.
 * The dialog stays open, and cannot be closed, until that save lands, so the
 * next edit cannot start on a list the finishing save is about to replace. A
 * save that is refused leaves it open with what was typed.
 */
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ConfigRecord } from '@/types/jsonSchema';

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock('../../../hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock('../components/TableRenderer', () => ({
  default: ({ onEdit }: { onEdit: (index: number) => void }) => (
    <button type="button" onClick={() => onEdit(0)}>edit first</button>
  ),
}));

vi.mock('../components/EditItemDialog', () => ({
  default: (props: {
    open: boolean;
    isSaving?: boolean;
    saveDisabled?: boolean;
    saveDisabledTitle?: string;
    editingItem: ConfigRecord | null;
    onSave: (e?: { formData?: ConfigRecord }) => void;
    onOpenChange: (open: boolean) => void;
  }) =>
    props.open ? (
      <div>
        <span>{props.isSaving ? 'saving' : 'idle'}</span>
        <span data-testid="why-off">{props.saveDisabled ? props.saveDisabledTitle ?? 'validation' : ''}</span>
        <button type="button" onClick={() => props.onSave({ formData: { ...props.editingItem, name: 'Hall' } })}>
          save item
        </button>
        <button type="button" onClick={() => props.onOpenChange(false)}>close dialog</button>
      </div>
    ) : null,
}));

const { default: ArrayTableWidget } = await import('../ArrayTableWidget');

const ITEMS: ConfigRecord[] = [{
  id: 'one', name: 'IN_01', boneio_input: 'in_01', boneio_output: 'out_01', _type: 'event',
  open_relay: 'up', close_relay: 'down', open_time: '30s', close_time: '30s', outputs: ['out_01'],
}];

function Host({ sectionType, onSaveSection, onChange }: {
  sectionType: 'local_inputs' | 'output' | 'cover' | 'output_group';
  onSaveSection: (section: string, data?: unknown[]) => Promise<boolean>;
  onChange?: (value: ConfigRecord[]) => void;
}) {
  const [value, setValue] = useState<ConfigRecord[]>(ITEMS);
  return (
    <ArrayTableWidget
      value={value}
      onChange={(next: ConfigRecord[]) => { onChange?.(next); setValue(next); }}
      schema={{}}
      sectionType={sectionType}
      onSaveSection={onSaveSection}
    />
  );
}

describe('ArrayTableWidget dialog save', () => {
  afterEach(cleanup);

  it.each(['local_inputs', 'output', 'cover'] as const)('commits %s from the dialog and holds the dialog until it lands', async (sectionType) => {
    let finish: (stored: boolean) => void = () => {};
    const onSaveSection = vi.fn(() => new Promise<boolean>((resolve) => { finish = resolve; }));
    const user = userEvent.setup();
    render(<Host sectionType={sectionType} onSaveSection={onSaveSection} />);

    await user.click(screen.getByText('edit first'));
    await user.click(screen.getByText('save item'));

    expect(onSaveSection).toHaveBeenCalledTimes(1);
    const { id, ...rest } = ITEMS[0];
    // An input goes by its name alone.
    const saved = { ...(sectionType === 'local_inputs' ? rest : { id, ...rest }), name: 'Hall' };
    expect(onSaveSection).toHaveBeenCalledWith(sectionType, [saved]);
    expect(screen.getByText('saving')).toBeTruthy();

    await user.click(screen.getByText('close dialog'));
    await user.click(screen.getByText('save item'));
    expect(screen.getByText('saving')).toBeTruthy();
    expect(onSaveSection).toHaveBeenCalledTimes(1);

    finish(true);
    await waitFor(() => expect(screen.queryByText('save item')).toBeNull());
  });

  it('says an unchanged item has nothing to save, not that it has errors', async () => {
    const user = userEvent.setup();
    render(<Host sectionType="output" onSaveSection={vi.fn(() => Promise.resolve(true))} />);

    await user.click(screen.getByText('edit first'));
    expect(screen.getByTestId('why-off').textContent).toBe('settings.no_changes_to_save');
  });

  it.each(['local_inputs', 'output', 'cover'] as const)('keeps the %s dialog open when the save is refused', async (sectionType) => {
    const onSaveSection = vi.fn(() => Promise.resolve(false));
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<Host sectionType={sectionType} onSaveSection={onSaveSection} onChange={onChange} />);

    await user.click(screen.getByText('edit first'));
    await user.click(screen.getByText('save item'));

    await waitFor(() => expect(screen.getByText('idle')).toBeTruthy());
    expect(screen.getByText('save item')).toBeTruthy();
    // Cancelling now leaves nothing of the refused edit behind in the form.
    expect(onChange).not.toHaveBeenCalled();
  });

  it('leaves other sections to the section bar', async () => {
    const onSaveSection = vi.fn(() => Promise.resolve(true));
    const user = userEvent.setup();
    render(<Host sectionType="output_group" onSaveSection={onSaveSection} />);

    await user.click(screen.getByText('edit first'));
    await user.click(screen.getByText('save item'));

    expect(onSaveSection).not.toHaveBeenCalled();
    expect(screen.queryByText('save item')).toBeNull();
  });
});

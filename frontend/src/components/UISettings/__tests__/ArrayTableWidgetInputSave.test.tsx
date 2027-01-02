// @vitest-environment jsdom
/**
 * Whatever changes a list writes it to the controller: Save in an entry's
 * dialog, a deletion, an import. It took a second Save on the section bar, and
 * leaving the page without it lost every edit.
 * The dialog stays open, and cannot be closed, until that save lands, so the
 * next edit cannot start on a list the finishing save is about to replace. A
 * save that is refused leaves it open with what was typed.
 */
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ConfigRecord } from '@/types/jsonSchema';
import { ARRAY_SECTIONS } from '../constants/sectionDefinitions';

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string, vars?: { name?: string }) => (vars?.name ? `${key} ${vars.name}` : key) }),
}));
vi.mock('../../../hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string, vars?: { name?: string }) => (vars?.name ? `${key} ${vars.name}` : key) }),
}));

vi.mock('../components/TableRenderer', () => ({
  default: ({ onEdit, onDelete }: { onEdit: (index: number) => void; onDelete: (index: number) => void }) => (
    <>
      <button type="button" onClick={() => onEdit(0)}>edit first</button>
      <button type="button" onClick={() => onDelete(0)}>delete first</button>
    </>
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

// What an entry of every list needs to be valid.
const ITEMS: ConfigRecord[] = [{
  id: 'one', name: 'IN_01', boneio_input: 'in_01', boneio_output: 'out_01', _type: 'event',
  open_relay: 'up', close_relay: 'down', open_time: '30s', close_time: '30s', outputs: ['out_01'],
  covers: ['a', 'b'], address: 1, model: 'sdm630', port: 'uart4', protocol: 'mqtt', platform: 'alarm_control_panel', pin: 'P9_33',
}];

type ListSection = (typeof ARRAY_SECTIONS)[number];

function Host({ sectionType, onSaveSection, onChange }: {
  sectionType: ListSection;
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

  it.each(ARRAY_SECTIONS)('commits %s from the dialog and holds the dialog until it lands', async (sectionType) => {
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

  it.each(ARRAY_SECTIONS)('keeps the %s dialog open when the save is refused', async (sectionType) => {
    const onSaveSection = vi.fn(() => Promise.resolve(false));
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<Host sectionType={sectionType} onSaveSection={onSaveSection} onChange={onChange} />);

    await user.click(screen.getByText('edit first'));
    await user.click(screen.getByText('save item'));

    await waitFor(() => expect(screen.getByText('idle')).toBeTruthy());
    expect(onSaveSection).toHaveBeenCalledTimes(1);
    expect(screen.getByText('save item')).toBeTruthy();
    // Cancelling now leaves nothing of the refused edit behind in the form.
    expect(onChange).not.toHaveBeenCalled();
  });

  it.each(ARRAY_SECTIONS)('deletes from %s at once, but asks first', async (sectionType) => {
    const onSaveSection = vi.fn(() => Promise.resolve(true));
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<Host sectionType={sectionType} onSaveSection={onSaveSection} onChange={onChange} />);

    await user.click(screen.getByText('delete first'));
    expect(screen.getByText('settings.delete_item_title IN_01')).toBeTruthy();
    await user.click(screen.getByText('common.cancel'));
    expect(onSaveSection).not.toHaveBeenCalled();

    await user.click(screen.getByText('delete first'));
    await user.click(screen.getByText('common.delete'));
    expect(onSaveSection).toHaveBeenCalledTimes(1);
    expect(onSaveSection).toHaveBeenCalledWith(sectionType, []);
    expect(onChange).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByText('common.delete')).toBeNull());
  });

  it('takes the actions of a deleted output along, unless the deletion is refused', async () => {
    const action = { action: 'output', boneio_output: 'one' };
    const events = [{ name: 'Hall', actions: { single: [action, { action: 'output', boneio_output: 'two' }] } }];
    const onSaveSection = vi.fn((_section: string, _data?: unknown[]) => Promise.resolve(false));
    const user = userEvent.setup();
    render(<ArrayTableWidget value={ITEMS} onChange={vi.fn()} schema={{}} sectionType="output" onSaveSection={onSaveSection} allEvents={events as never} />);

    await user.click(screen.getByText('delete first'));
    await user.click(screen.getByText('settings.delete_and_remove_actions'));
    expect(onSaveSection.mock.calls).toEqual([['output', []]]);

    onSaveSection.mockClear();
    onSaveSection.mockResolvedValue(true);
    await user.click(await screen.findByText('delete first'));
    await user.click(screen.getByText('settings.delete_and_remove_actions'));
    await waitFor(() => expect(onSaveSection.mock.calls).toEqual([
      ['output', []],
      ['event', [{ name: 'Hall', actions: { single: [{ action: 'output', boneio_output: 'two' }] } }]],
    ]));
  });

  it('writes an import at once, and keeps its dialog when it is refused', async () => {
    const onSaveSection = vi.fn(() => Promise.resolve(false));
    const user = userEvent.setup();
    const { container } = render(<Host sectionType="output_group" onSaveSection={onSaveSection} />);
    const file = new File(['section: output_group\ndata:\n- {id: one}\n- {id: two}\n'], 'groups.yaml');
    await user.upload(container.querySelector('input[type=file]') as HTMLInputElement, file);

    await user.click(await screen.findByText('import_export.confirm_import'));
    expect(onSaveSection).toHaveBeenCalledWith('output_group', [...ITEMS, { id: 'two' }]);
    expect(screen.getByText('import_export.confirm_import')).toBeTruthy();

    onSaveSection.mockResolvedValue(true);
    await user.click(screen.getByText('import_export.confirm_import'));
    await waitFor(() => expect(screen.queryByText('import_export.confirm_import')).toBeNull());
  });
});

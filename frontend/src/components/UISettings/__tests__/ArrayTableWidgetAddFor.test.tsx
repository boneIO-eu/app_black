// @vitest-environment jsdom
/**
 * The Remote devices screen links to a section with ?add=<device>: the add
 * form opens with that device and its protocol chosen.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import type { ConfigRecord } from '@/types/jsonSchema';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('../../../hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('../components/TableRenderer', () => ({ default: () => null }));
vi.mock('../components/EditItemDialog', () => ({
  default: (props: { open: boolean; editingItem: ConfigRecord }) =>
    props.open ? <pre data-testid="item">{JSON.stringify(props.editingItem)}</pre> : null,
}));

const { default: ArrayTableWidget } = await import('../ArrayTableWidget');

describe('ArrayTableWidget add for a remote device', () => {
  afterEach(() => cleanup());

  it('opens a new remote_inputs entry on the device, once', () => {
    const opened = vi.fn();
    const widget = (addItemFor?: string) => (
      <ArrayTableWidget
        value={[]}
        onChange={vi.fn()}
        schema={{}}
        sectionType="remote_inputs"
        allRemoteDevices={[{ id: 'ein4', protocol: 'can' }] as never}
        addItemFor={addItemFor}
        onEditItemOpened={opened}
      />
    );
    const { rerender } = render(widget('ein4'));
    expect(JSON.parse(screen.getByTestId('item').textContent!)).toEqual({ device_id: 'ein4', remote_source: 'can' });
    rerender(widget('ein4'));
    expect(opened).toHaveBeenCalledTimes(1);
  });

  it('opens it again when the next link names the same device', () => {
    const opened = vi.fn();
    const widget = (addItemFor?: string) => (
      <ArrayTableWidget value={[]} onChange={vi.fn()} schema={{}} sectionType="remote_inputs"
        allRemoteDevices={[{ id: 'ein4', protocol: 'can' }] as never} addItemFor={addItemFor} onEditItemOpened={opened} />
    );
    const { rerender } = render(widget('ein4'));
    rerender(widget(undefined));
    rerender(widget('ein4'));
    expect(opened).toHaveBeenCalledTimes(2);
  });

  it('opens an entry again when the next "go to entry" names the same one', () => {
    const opened = vi.fn();
    const widget = (editItemName?: string) => (
      <ArrayTableWidget value={[{ id: 'lampa', device_id: 'zigbee', output_id: '0xb/state' }]} onChange={vi.fn()} schema={{}}
        sectionType="remote_outputs" editItemName={editItemName} onEditItemOpened={opened} />
    );
    const { rerender } = render(widget('lampa'));
    rerender(widget(undefined));
    rerender(widget('lampa'));
    expect(opened).toHaveBeenCalledTimes(2);
  });

  it('opens a virtual switch named only by its name, by the id made from it', () => {
    render(
      <ArrayTableWidget value={[{ name: 'Tryb nocny' }]} onChange={vi.fn()} schema={{}}
        sectionType="virtual_switch" editItemName="tryb_nocny" />,
    );
    expect(JSON.parse(screen.getByTestId('item').textContent!)).toEqual({ name: 'Tryb nocny' });
  });
});

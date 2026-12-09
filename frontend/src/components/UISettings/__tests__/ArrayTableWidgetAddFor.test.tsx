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
    render(
      <ArrayTableWidget
        value={[]}
        onChange={vi.fn()}
        schema={{}}
        sectionType="remote_inputs"
        allRemoteDevices={[{ id: 'ein4', protocol: 'can' }] as never}
        addItemFor="ein4"
        onEditItemOpened={opened}
      />,
    );
    expect(JSON.parse(screen.getByTestId('item').textContent!)).toEqual({ device_id: 'ein4', remote_source: 'can' });
    expect(opened).toHaveBeenCalledTimes(1);
  });
});

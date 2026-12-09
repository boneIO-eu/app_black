// @vitest-environment jsdom
/** Deleting a remote device says first which entries use it; they stay. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('../../../hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('../components/TableRenderer', () => ({
  default: (props: { onDelete: (i: number) => void }) => <button type="button" onClick={() => props.onDelete(0)}>delete</button>,
}));
vi.mock('../components/EditItemDialog', () => ({ default: () => null }));
vi.mock('../components/DeleteConfirmDialog', () => ({
  default: (props: { open: boolean; sectionType: string; affectedActions: { name: string }[]; onConfirm: () => void }) =>
    props.open ? (
      <div>
        <ul>{props.affectedActions.map((a) => <li key={a.name}>{a.name}</li>)}</ul>
        <button type="button" onClick={props.onConfirm}>confirm</button>
      </div>
    ) : null,
}));

const { default: ArrayTableWidget } = await import('../ArrayTableWidget');

const devices = [{ id: 'zigbee', name: 'Zigbee', protocol: 'zigbee2mqtt' }, { id: 'esp', name: 'ESP' }];

describe('deleting a remote device', () => {
  afterEach(() => cleanup());

  it('lists the entries on it before deleting, and deletes only the device', () => {
    const onChange = vi.fn();
    const onSaveSection = vi.fn();
    render(
      <ArrayTableWidget value={devices as never} onChange={onChange} schema={{}} sectionType="remote_devices"
        allRemoteDevices={devices as never} onSaveSection={onSaveSection}
        allOutputs={[{ id: 'lampa', name: 'Lampa', device_id: 'zigbee', output_id: '0xb/state' }, { id: 'relay', device_id: 'esp' }] as never}
        allRemoteInputs={[{ id: 'przycisk', device_id: 'zigbee', input_id: '0xc/action/single' }]} />,
    );
    fireEvent.click(screen.getByText('delete'));
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByText('Lampa')).toBeTruthy();
    expect(screen.getByText('przycisk')).toBeTruthy();
    expect(screen.queryByText('relay')).toBeNull();
    fireEvent.click(screen.getByText('confirm'));
    expect(onChange).toHaveBeenCalledWith([devices[1]]);
    expect(onSaveSection).toHaveBeenCalledTimes(1);
    expect(onSaveSection).toHaveBeenCalledWith('remote_devices', [devices[1]]);
  });

  it('deletes a device no entry uses at once', () => {
    const onChange = vi.fn();
    render(
      <ArrayTableWidget value={devices as never} onChange={onChange} schema={{}} sectionType="remote_devices"
        allRemoteDevices={devices as never} allOutputs={[]} allRemoteInputs={[]} />,
    );
    fireEvent.click(screen.getByText('delete'));
    expect(onChange).toHaveBeenCalledWith([devices[1]]);
  });
});

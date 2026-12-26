// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn(async () => ({ data: {} })), post: vi.fn() } }));
vi.mock('@/api/zigbee', () => ({ useZigbeeBridges: () => [] }));

import CoverGroupForm from './CoverGroupForm';
import { validateItem } from './helpers/itemValidation';
import { clearPendingRemoteOutputs, pendingRemoteOutputs } from './helpers/pendingRemoteOutputs';

const locals = [{ id: 'salon', name: 'Salon' }, { id: 'kuchnia', name: 'Kuchnia' }];
const remoteOutputs = [
  { id: 'sypialnia_remote', device_id: 'esp1', output_id: 'blind', output_type: 'cover', name: 'Sypialnia' },
  { id: 'lampa', device_id: 'esp1', output_id: 'light', output_type: 'light', name: 'Lampa' },
];
const devices = [{ id: 'esp1', protocol: 'esphome' }];

describe('CoverGroupForm', () => {
  afterEach(() => cleanup());

  it('blocks saving a group of one cover', () => {
    const t = (k: string) => k;
    expect(validateItem('cover_group', { id: 'g', covers: ['salon'] }, t).isValid).toBe(false);
    expect(validateItem('cover_group', { id: 'g', covers: ['salon', 'kuchnia'] }, t).isValid).toBe(true);
  });

  it('offers local and remote covers, but no other groups', () => {
    render(
      <CoverGroupForm
        data={{ id: 'g', covers: [] }}
        onChange={vi.fn()}
        allCovers={[...locals, { id: 'other_group', covers: ['salon', 'kuchnia'] }] as never}
        allOutputs={remoteOutputs as never}
        allRemoteDevices={devices as never}
      />,
    );
    fireEvent.click(screen.getByText('groups.select_covers'));
    expect(screen.getByText('Salon')).toBeTruthy();
    expect(screen.getByText('Kuchnia')).toBeTruthy();
    expect(screen.getByText('Sypialnia')).toBeTruthy();
    expect(screen.queryByText('Lampa')).toBeNull();
    expect(screen.queryByText('other_group')).toBeNull();
  });
});

describe('CoverGroupForm - cover without its own id', () => {
  afterEach(() => cleanup());

  it('offers it under cover_<open>_<close>, the id the controller gives it', () => {
    const onChange = vi.fn();
    render(
      <CoverGroupForm
        data={{ id: 'g', covers: [] }}
        onChange={onChange}
        allCovers={[...locals, { open_relay: 'OUT_01', close_relay: 'OUT_02', name: 'Taras' }] as never}
      />,
    );
    fireEvent.click(screen.getByText('groups.select_covers'));
    fireEvent.click(screen.getByText('Taras'));
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ covers: ['cover_out_01_out_02'] }));
  });
});

describe('CoverGroupForm - remote covers with no entry yet', () => {
  afterEach(() => { cleanup(); clearPendingRemoteOutputs(); });

  it('offers a cover a device reports, says it is venetian, and picks it as a pending entry', () => {
    const onChange = vi.fn();
    render(
      <CoverGroupForm
        data={{ id: 'g', covers: [] }}
        onChange={onChange}
        allCovers={[{ id: 'salon', name: 'Salon', platform: 'venetian' }] as never}
        allRemoteDevices={[{ id: 'black2', name: 'Black 2', protocol: 'mqtt', mqtt: { covers: [{ id: 'c1', name: 'Gabinet', supports_tilt: true }] } }] as never}
      />,
    );
    fireEvent.click(screen.getByText('groups.select_covers'));
    expect(screen.getAllByText('covers.type_venetian')).toHaveLength(2);
    fireEvent.click(screen.getByText('Gabinet'));
    const [picked] = onChange.mock.lastCall![0].covers;
    expect(pendingRemoteOutputs()).toEqual([expect.objectContaining({ id: picked, device_id: 'black2', output_id: 'c1', output_type: 'cover' })]);
  });
  it('gives the new entry an id other than the group being made', () => {
    const onChange = vi.fn();
    render(
      <CoverGroupForm
        data={{ id: 'black_2_gabinet', covers: [] }}
        onChange={onChange}
        allRemoteDevices={[{ id: 'black2', name: 'Black 2', protocol: 'mqtt', mqtt: { covers: [{ id: 'c1', name: 'Gabinet' }] } }] as never}
      />,
    );
    fireEvent.click(screen.getByText('groups.select_covers'));
    fireEvent.click(screen.getByText('Gabinet'));
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ covers: ['black_2_gabinet_2'] }));
  });
});

describe('CoverGroupForm - a member that is gone', () => {
  afterEach(() => cleanup());
  const form = (covers: string[], onChange = vi.fn(), allCovers: unknown = locals) => {
    render(<CoverGroupForm data={{ id: 'g', covers }} onChange={onChange} allCovers={allCovers as never} />);
    return onChange;
  };

  it('is shown and can be taken out', () => {
    const onChange = form(['salon', 'deleted_cover', 'kuchnia']);
    const chip = screen.getByText('deleted_cover');
    expect(chip.getAttribute('title')).toBe('entity_picker.missing');
    fireEvent.click(chip.querySelector('[role=button]')!);
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ covers: ['salon', 'kuchnia'] }));
  });

  it('is in the list too, under a title of its own', () => {
    form(['salon', 'deleted_cover']);
    fireEvent.click(screen.getByText('Salon'));
    expect(screen.getByText('entity_picker.missing_group')).toBeTruthy();
    expect(screen.getAllByText('deleted_cover')).toHaveLength(2);
  });

  it('is not claimed to be gone while the covers are not there yet', () => {
    form(['salon', 'kuchnia'], vi.fn(), []);
    expect(screen.queryByText('salon')).toBeNull();
  });
});

// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn(async () => ({ data: {} })), post: vi.fn() } }));
vi.mock('@/api/zigbee', () => ({ useZigbeeBridges: () => [] }));

import CoverGroupForm from './CoverGroupForm';
import { validateItem } from './helpers/itemValidation';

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

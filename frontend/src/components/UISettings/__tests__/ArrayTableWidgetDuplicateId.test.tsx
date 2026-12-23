// @vitest-environment jsdom
/**
 * Two entities with one id share their MQTT topics and HA entity, so the
 * second silently replaces the first. A cover keeps the id generated from its
 * first relays; the dialog refuses a save that would collide.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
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
    <button type="button" onClick={() => onEdit(1)}>edit second</button>
  ),
}));

let saved: ConfigRecord = {};
vi.mock('../components/EditItemDialog', () => ({
  default: (props: { open: boolean; onSave: (e?: { formData?: ConfigRecord }) => void }) =>
    props.open ? (
      <button type="button" onClick={() => props.onSave({ formData: saved })}>save item</button>
    ) : null,
}));

const { default: ArrayTableWidget } = await import('../ArrayTableWidget');

const TIMES = { open_time: '30s', close_time: '30s' };
const COVERS: ConfigRecord[] = [
  { id: 'cover_out_01_out_02', open_relay: 'out_01', close_relay: 'out_02', ...TIMES },
  { id: 'cover_out_03_out_04', open_relay: 'out_03', close_relay: 'out_04', ...TIMES },
];

async function save(item: ConfigRecord, value: ConfigRecord[] = COVERS, sectionType: 'cover' | 'remote_inputs' | 'remote_outputs' = 'cover') {
  saved = item;
  const onChange = vi.fn();
  const alert = vi.spyOn(window, 'alert').mockImplementation(() => {});
  const user = userEvent.setup();
  render(<ArrayTableWidget value={value} onChange={onChange} schema={{}} sectionType={sectionType} />);
  await user.click(screen.getByText('edit second'));
  await user.click(screen.getByText('save item'));
  return { onChange, alert };
}

describe('ArrayTableWidget duplicate id', () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it('refuses a cover whose id another cover already has', async () => {
    const { onChange, alert } = await save({ ...COVERS[1], id: 'cover_out_01_out_02' });
    expect(alert).toHaveBeenCalledWith('array_table_widget.id_duplicate');
    expect(onChange).not.toHaveBeenCalled();
  });

  it('refuses a cover without an id whose relays give a taken one', async () => {
    const { onChange, alert } = await save({ open_relay: 'out_01', close_relay: 'out_02', ...TIMES });
    expect(alert).toHaveBeenCalledWith('array_table_widget.id_duplicate');
    expect(onChange).not.toHaveBeenCalled();
  });

  it('saves the cover under its own id', async () => {
    const { onChange, alert } = await save({ ...COVERS[1], name: 'Kitchen' });
    expect(alert).not.toHaveBeenCalled();
    expect(onChange).toHaveBeenCalledWith([COVERS[0], { ...COVERS[1], name: 'Kitchen' }]);
  });

  // A remote input without an id is reached as <device>_<input>.
  const INPUT = { remote_source: 'can', device_id: 'ein', input_id: '1' };

  it('refuses a remote input whose id another one has', async () => {
    const value = [INPUT, { ...INPUT, input_id: '2' }];
    const { onChange, alert } = await save({ ...value[1], id: 'ein_1' }, value, 'remote_inputs');
    expect(alert).toHaveBeenCalledWith('array_table_widget.id_duplicate');
    expect(onChange).not.toHaveBeenCalled();
  });

  it('saves an entry that was already a duplicate and keeps its id', async () => {
    const value = [{ ...INPUT }, { ...INPUT, name: 'Again' }];
    const edited = { ...value[1], name: 'Renamed' };
    const { onChange, alert } = await save(edited, value, 'remote_inputs');
    expect(alert).not.toHaveBeenCalled();
    expect(onChange).toHaveBeenCalledWith([value[0], edited]);
  });

  // A remote cover and a remote output are two entities: one id may name both.
  const PAIR = ['switch', 'valve'].map((output_type, i) => ({
    id: `gate_${i}`, remote_source: 'esphome_api', device_id: 'esp', output_id: 'gate', output_type,
  }));

  it('saves a remote cover under the id of a remote output', async () => {
    const cover = { ...PAIR[1], id: 'gate_0', output_type: 'cover' };
    const { onChange, alert } = await save(cover, PAIR, 'remote_outputs');
    expect(alert).not.toHaveBeenCalled();
    expect(onChange).toHaveBeenCalledWith([PAIR[0], cover]);
  });

  it('refuses a second remote output under one id', async () => {
    const { alert } = await save({ ...PAIR[1], id: 'gate_0' }, PAIR, 'remote_outputs');
    expect(alert).toHaveBeenCalledWith('array_table_widget.id_duplicate');
  });
});

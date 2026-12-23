// @vitest-environment jsdom
/**
 * A cover and an output may share one id (an ESPHome cover.gate and
 * switch.gate). Deleting, opening and picking one of them leaves the other.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, renderHook, screen } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import pl from '@/locales/pl/common.json';
import type { ConfigRecord } from '@/types/jsonSchema';

const translate = (key: string): string => {
  const found = key.split('.').reduce<unknown>((node, part) => (node as Record<string, unknown> | undefined)?.[part], pl);
  return typeof found === 'string' ? found : key;
};
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: translate }) }));
vi.mock('../../../hooks/useTranslation', () => ({ useTranslation: () => ({ t: translate }) }));
vi.mock('@/hooks/useAuth', () => ({ useAuth: () => ({ isAdmin: true }) }));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn(async () => ({ data: {} })), post: vi.fn() } }));
vi.mock('@/api/zigbee', async (importOriginal) => ({ ...(await importOriginal<object>()), useZigbeeBridges: () => [] }));
vi.mock('@/components/ui/select', () => ({
  Select: ({ value, onValueChange, children }: { value: string; onValueChange: (v: string) => void; children: React.ReactNode }) => (
    <select value={value} onChange={(e) => onValueChange(e.target.value)}>{children}</select>
  ),
  SelectTrigger: () => null,
  SelectValue: () => null,
  SelectContent: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  SelectGroup: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  SelectLabel: () => null,
  SelectItem: ({ value, children }: { value: string; children: React.ReactNode }) => <option value={value}>{children}</option>,
}));
vi.mock('../components/TableRenderer', () => ({ default: () => null }));
vi.mock('../components/EditItemDialog', () => ({
  default: (props: { open: boolean; editingItem: ConfigRecord }) =>
    props.open ? <pre data-testid="editing">{JSON.stringify(props.editingItem)}</pre> : null,
}));

import { useItemActions } from '../hooks/useItemActions';
import RemoteDevicesScreen from '../RemoteDevicesScreen';
import RemoteOutputForm from '../RemoteOutputForm';
import { deviceOutputCandidates } from '../helpers/deviceEntries';
import { clearPendingRemoteOutputs, pendingRemoteOutputs, pickDeviceTarget } from '../helpers/pendingRemoteOutputs';
const { default: ArrayTableWidget } = await import('../ArrayTableWidget');

afterEach(() => { cleanup(); clearPendingRemoteOutputs(); });

const out = { action: 'output', boneio_output: 'gate', action_output: 'TOGGLE' };
const cov = { action: 'cover', boneio_cover: 'gate', action_cover: 'TOGGLE' };
const oldOut = { action: 'output', pin: 'gate' };
const oldCov = { action: 'cover', pin: 'gate' };
const all = [out, cov, oldOut, oldCov];

describe.each([
  ['output', false, [cov, oldCov]],
  ['cover', true, [out, oldOut]],
] as const)('deleting the %s of a pair', (_kind, isCover, kept) => {
  const run = () => {
    const onUpdateEvents = vi.fn();
    const onUpdateBinarySensors = vi.fn();
    const { result } = renderHook(() => useItemActions({
      allEvents: [{ name: 'e', actions: { single: all, triple: all, double_then_long: all } }] as never,
      allBinarySensors: [{ name: 'b', actions: { pressed: all, released: all } }] as never,
      allOutputs: [], allOutputGroups: [], allCovers: [], allSensors: [], allModbusDevices: [],
      allVirtualEnergySensors: [], onUpdateEvents, onUpdateBinarySensors,
    }));
    return { result, onUpdateEvents, onUpdateBinarySensors };
  };

  it('removes its own actions only, in every press type', () => {
    const { result, onUpdateEvents, onUpdateBinarySensors } = run();
    result.current.removeOrphanedActions('gate', isCover);
    expect(onUpdateEvents.mock.calls[0][0][0].actions).toEqual({ single: kept, triple: kept, double_then_long: kept });
    expect(onUpdateBinarySensors.mock.calls[0][0][0].actions).toEqual({ pressed: kept, released: kept });
  });

  it('lists its own actions only, in the words of the panel', () => {
    const listed = run().result.current.findAffectedActions('gate', isCover);
    expect(listed).toHaveLength(10);
    const action = isCover ? pl.actions.type_cover : pl.actions.type_output;
    expect(listed[0].actionType).toBe(`${pl.quick_action.click_types.single} → ${action}`);
    expect(listed.map((a) => a.actionType)).toContain(`${pl.quick_action.click_types.released} → ${action}`);
  });
});

const entry = (output_type: string) => ({ id: 'gate', remote_source: 'esphome_api', device_id: 'esp', output_id: 'gate', output_type });
const PAIR = [entry('switch'), entry('cover')];

describe('opening one of a pair', () => {
  it.each([['gate', 'switch'], ['cover:gate', 'cover']])('%s opens the %s', (name, type) => {
    render(<ArrayTableWidget value={PAIR} onChange={vi.fn()} schema={{}} sectionType="remote_outputs" editItemName={name} />);
    expect(JSON.parse(screen.getByTestId('editing').textContent!).output_type).toBe(type);
  });

  it('the remote devices screen asks for the kind it lists', () => {
    const Where = () => <span data-testid="at">{decodeURIComponent(useLocation().search)}</span>;
    render(
      <MemoryRouter>
        <RemoteDevicesScreen devices={[{ id: 'esp', name: 'ESP', protocol: 'esphome_api' }]}
          remoteOutputs={[{ ...PAIR[0], name: 'Relay' }, { ...PAIR[1], name: 'Blind' }]} remoteInputs={[]} takenOutputIds={[]} />
        <Where />
      </MemoryRouter>,
    );
    fireEvent.click(screen.getByText('ESP'));
    fireEvent.click(screen.getByText('Blind'));
    expect(screen.getByTestId('at').textContent).toBe('?edit=cover:gate');
    fireEvent.click(screen.getByText('Relay'));
    expect(screen.getByTestId('at').textContent).toBe('?edit=gate');
  });
});

const esp = {
  id: 'esp', name: 'ESP', protocol: 'esphome_api',
  esphome_api: { switches: [{ id: 'gate', name: 'Gate' }], covers: [{ id: 'gate', name: 'Gate' }] },
} as never;

describe('the two entities of a pair', () => {
  it('are chosen apart in the remote output form', () => {
    const onChange = vi.fn();
    const { container } = render(
      <RemoteOutputForm data={PAIR[0] as never} onChange={onChange} isNew={false} allRemoteDevices={[esp]} />,
    );
    const select = [...container.querySelectorAll('select')].find((s) => s.textContent!.includes('Gate'))!;
    const [relay, blind] = [...select.options].filter((o) => o.textContent!.includes('Gate'));
    expect(relay.value).not.toBe(blind.value);
    fireEvent.change(select, { target: { value: blind.value } });
    expect(onChange).toHaveBeenCalledWith({ ...PAIR[0], output_id: 'gate', output_type: 'cover' });
    cleanup();
    const chosen = render(<RemoteOutputForm data={PAIR[1] as never} onChange={vi.fn()} isNew={false} allRemoteDevices={[esp]} />);
    expect([...chosen.container.querySelectorAll('select')].map((s) => s.value)).toContain(blind.value);
  });

  it('one with an entry still leaves the other offered', () => {
    const offered = (have: object[]) => deviceOutputCandidates([esp], ['switch', 'cover'], have).map((c) => c.kind);
    expect(offered([PAIR[0]])).toEqual(['cover']);
    expect(offered([PAIR[1]])).toEqual(['switch']);
  });

  it('wait for a save as two entries', () => {
    const [relay, blind] = deviceOutputCandidates([esp], ['switch', 'cover'], []);
    const first = pickDeviceTarget(relay, []);
    const second = pickDeviceTarget(blind, [first]);
    expect(second).not.toBe(first);
    expect(pickDeviceTarget(blind, [])).toBe(second);
    expect(pendingRemoteOutputs().map((e) => e.output_type)).toEqual(['switch', 'cover']);
  });
});

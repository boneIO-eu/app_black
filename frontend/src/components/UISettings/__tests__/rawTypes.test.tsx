// @vitest-environment jsdom
/**
 * No raw English type in a Polish panel: tables, type selects and pickers use
 * the translated words. Also what a remote device with live lists offers.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import pl from '@/locales/pl/common.json';

const translate = vi.hoisted(() => ({ t: (key: string) => key }));
const captured = vi.hoisted(() => ({ items: [] as { id: string; badge?: unknown }[], byKey: {} as Record<string, { id: string; badge?: unknown }[]> }));
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: translate.t }) }));
vi.mock('@/contexts/ConfigContext', () => ({ useConfig: () => ({ hasLocation: false }) }));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn(async () => ({ data: {} })), post: vi.fn() } }));
vi.mock('@/api/zigbee', () => ({ useZigbeeBridges: () => [] }));
vi.mock('@/hooks/useAuth', () => ({ useAuth: () => ({ isAdmin: true }) }));
vi.mock('react-router-dom', () => ({ useNavigate: () => vi.fn() }));
vi.mock('@/hooks/useActionEditorData', async (importOriginal) => ({ ...(await importOriginal<object>()), useActionEditorData: () => ({ data: { allOutputs: [], allOutputGroups: [], allCovers: [], allAreas: [], allRemoteDevices: [], allBinarySensors: [], allRemoteInputs: [], allVirtualSwitches: [], allThresholds: [] }, loading: false }) }));
vi.mock('../SearchableEntityPicker', () => ({
  default: (p: { items: { id: string; badge?: unknown }[]; recentKey?: string }) => { captured.items = p.items; captured.byKey[p.recentKey ?? ''] = p.items; return null; },
}));
vi.mock('@/components/ui/select', () => {
  const Box = ({ children }: { children?: React.ReactNode }) => <div>{children}</div>;
  const Item = ({ value, children }: { value: string; children?: React.ReactNode }) => <div data-value={value}>{children}</div>;
  const None = () => null;
  return { Select: Box, SelectContent: Box, SelectGroup: Box, SelectLabel: Box, SelectItem: Item, SelectTrigger: None, SelectValue: None };
});

const fields = vi.hoisted(() => ({ entityId: '' }));
vi.mock('../ActionFields/RemoteOutputFields', () => ({
  default: (p: { entityId: string }) => { fields.entityId = p.entityId; return null; },
}));

translate.t = (key: string): string => {
  const found = key.split('.').reduce<unknown>((node, part) => (node as Record<string, unknown> | undefined)?.[part], pl);
  return typeof found === 'string' ? found : key;
};

import { WebSocketContext } from '@/contexts/WebSocketContext';
import TeachMode from '../../TeachMode';
import OutputAction from '../ActionFields/OutputAction';
import OutputForm from '../OutputForm';
import OutputGroupForm from '../OutputGroupForm';
import RemoteOutputForm from '../RemoteOutputForm';
import ScheduleForm from '../ScheduleForm';
import OutputTable from '../tables/OutputTable';
import OutputGroupTable from '../tables/OutputGroupTable';
import RemoteOutputTable from '../tables/RemoteOutputTable';
import CoverTable from '../tables/CoverTable';
import { remoteDeviceHasOutputs, remoteOutputId } from '../ActionFields/helpers';
import { outputTypeBadge } from '../helpers/outputPicker';

afterEach(() => { cleanup(); captured.items = []; });

const noop = () => {};
const schema = (values: string[]) => ({ items: { properties: { output_type: { enum: values } } } });
const option = (container: HTMLElement, value: string) => container.querySelector(`[data-value="${value}"]`)?.textContent;
const badgeTexts = (container: HTMLElement) => [...container.querySelectorAll('.badge')].map((b) => b.textContent);

describe('type selects', () => {
  it.each([undefined, 'mcp'])('translates the output type options (%s)', (kind) => {
    const { container } = render(
      <OutputForm data={{ kind } as never} onChange={noop} schema={schema(['switch', 'none']) as never} allAreas={[]} isNew onSave={noop} onCancel={noop} />,
    );
    expect(option(container, 'switch')).toBe('Przełącznik');
    expect(option(container, 'none')).toBe('Brak');
  });

  it('translates the output group type options', () => {
    const { container } = render(<OutputGroupForm data={{} as never} onChange={noop} allOutputs={[]} schema={schema(['switch', 'light']) as never} />);
    expect(option(container, 'light')).toBe('Światło');
  });
});

describe('tables', () => {
  it('translates the output type', () => {
    const { container } = render(
      <OutputTable items={[{ id: 'a', boneio_output: 'a', output_type: 'switch' }] as never} allAreas={[]} onEdit={noop} onDelete={noop} />,
    );
    expect(badgeTexts(container)).toContain('Przełącznik');
    expect(badgeTexts(container)).not.toContain('switch');
  });

  it('translates the output group type, the default included', () => {
    const { container } = render(
      <OutputGroupTable items={[{ id: 'g', output_type: 'light' }, { id: 'h' }]} allAreas={[]} onEdit={noop} onDelete={noop} />,
    );
    expect(badgeTexts(container)).toContain('Światło');
    expect(badgeTexts(container)).not.toContain('light');
    expect(badgeTexts(container)).not.toContain('switch');
  });

  it('translates the remote output type', () => {
    const { container } = render(
      <RemoteOutputTable items={[{ id: 'c', output_type: 'cover' }] as never} allAreas={[]} allRemoteDevices={[]} onEdit={noop} onDelete={noop} />,
    );
    expect(badgeTexts(container)).toContain('Roleta');
    expect(badgeTexts(container)).not.toContain('cover');
  });

  it('translates the cover platform', () => {
    const { container } = render(
      <CoverTable items={[{ id: 'a', platform: 'venetian' }, { id: 'b', platform: 'time_based' }] as never} allAreas={[]} onEdit={noop} onDelete={noop} />,
    );
    expect(badgeTexts(container)).toEqual(expect.arrayContaining(['Żaluzja', 'Roleta']));
    expect(badgeTexts(container)).not.toContain('venetian');
  });
});

it('translates the input type in teach mode', () => {
  const input = (entity_id: string, type: string) => ({ entity_id, event_type: 'input', state: { name: entity_id, type } });
  render(
    <WebSocketContext.Provider value={{ inputs: [input('e', 'input'), input('b', 'input_sensor')], outputs: [], covers: [] } as never}>
      <TeachMode open onClose={noop} />
    </WebSocketContext.Provider>,
  );
  fireEvent.click(screen.getByText(pl.teach_mode.manual_select));
  expect(captured.byKey['teach-inputs'].map((i) => i.badge)).toEqual([pl.inputs.event_entity, pl.inputs.binary_sensor]);
});

describe('a remote device with live lists', () => {
  const live = (protocol: string) => ({
    id: 'd', name: 'D', protocol,
    _can_outputs: [{ id: 'sw', name: 'Pump', type: 'switch' }, { id: 'li', name: 'Strip', type: 'led' }],
    _can_covers: [{ id: 'co', name: 'Blind', tilt: true }],
  });

  it.each(['can', 'boneio_api'])('is offered by the remote output form, with its outputs (%s)', (protocol) => {
    expect(remoteDeviceHasOutputs(live(protocol) as never)).toBe(true);
    const { container } = render(
      <RemoteOutputForm data={{ remote_source: protocol, device_id: 'd', output_id: 'sw' } as never} onChange={noop} isNew={false}
        allRemoteDevices={[live(protocol)] as never} />,
    );
    expect(option(container, 'd')).toContain('D');
    expect(option(container, 'sw')).toContain('Pump');
    expect(option(container, 'li')).toContain('Strip');
    expect(option(container, 'cover:co')).toContain('Żaluzja');
  });

  it('labels a group of its venetian covers as one, in a schedule and its conditions', () => {
    const { container } = render(
      <ScheduleForm
        data={{ trigger: { type: 'sun', event: 'facade_sun_enter' }, condition: { type: 'state', entity: 'cover', entity_id: '', state: '' } } as never}
        onChange={noop}
        allCovers={[{ id: 'all', covers: ['remote_blind'] }] as never}
        allOutputs={[{ id: 'remote_blind', device_id: 'd', output_id: 'co', output_type: 'cover', remote_source: 'can' }] as never}
        allRemoteDevices={[live('can')] as never}
      />,
    );
    expect(container.textContent).toContain('all · Żaluzja');
    expect(captured.items.find((i) => i.id === 'all')?.badge).toBe('Żaluzja');
  });
});

it('trims a remote output id as the server does, and names no unknown type', () => {
  expect(remoteOutputId({ id: ' lamp ' })).toBe('lamp');
  expect(remoteOutputId({ id: '  ', device_id: 'a-b', output_id: '1' })).toBe('a_b_1');
  expect(outputTypeBadge(translate.t, 'light')).toBe('Światło');
});

it('takes the output, not the cover of the same id, for an output action', () => {
  const entry = (output_type: string, output_id: string) => ({ id: 'gate', device_id: 'd', output_id, output_type });
  render(
    <OutputAction
      action={{ action: 'output', boneio_output: 'gate' }} onUpdate={noop} t={translate.t} actionOutputOptions={['TOGGLE']}
      allOutputs={[entry('cover', 'blind'), entry('switch', 'relay')] as never} allOutputGroups={[]}
    />,
  );
  expect(fields.entityId).toBe('relay');
});

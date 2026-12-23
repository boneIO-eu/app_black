// @vitest-environment jsdom
/**
 * Every picker of outputs and covers labels their type with the same
 * translated words, in both languages.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render } from '@testing-library/react';
import axios from '@/api/axios';
import en from '@/locales/en/common.json';
import pl from '@/locales/pl/common.json';

const i18n = vi.hoisted(() => ({ lang: 'en' as 'en' | 'pl' }));
const translate = (key: string): string => {
  const found = key.split('.').reduce<unknown>(
    (node, part) => (node as Record<string, unknown> | undefined)?.[part],
    i18n.lang === 'pl' ? pl : en,
  );
  return typeof found === 'string' ? found : key;
};

type Item = { id: string; badge?: string };
const captured = vi.hoisted(() => ({ items: [] as { id: string; badge?: string }[] }));
vi.mock('../SearchableEntityPicker', () => ({
  default: (p: { items: Item[] }) => { captured.items = p.items; return null; },
}));
// Radix Select does not open in jsdom: its options as plain text.
vi.mock('@/components/ui/select', () => {
  const Box = ({ children }: { children?: React.ReactNode }) => <div>{children}</div>;
  const None = () => null;
  return { Select: Box, SelectContent: Box, SelectGroup: Box, SelectLabel: Box, SelectItem: Box, SelectTrigger: None, SelectValue: None };
});
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: translate }) }));
vi.mock('@/contexts/ConfigContext', () => ({ useConfig: () => ({ hasLocation: false }) }));

import { enrichRemoteDevicesWithCan } from '@/hooks/useActionEditorData';
import { deviceOutputCandidates } from '../helpers/deviceEntries';
import { buildOutputItems } from '../helpers/thermostatHelpers';
import { getDeviceCovers, getDeviceEntities, remoteCoverEntities } from '../ActionFields/helpers';
import ActionConditions from '../ActionFields/ActionConditions';
import CoverAction from '../ActionFields/CoverAction';
import GateCoverForm from '../GateCoverForm';
import RemoteOutputForm from '../RemoteOutputForm';
import ScheduleForm from '../ScheduleForm';
import type { RemoteDevice } from '../ActionFields/types';

const words = {
  en: { roller: 'Roller', blind: 'Blind', light: 'Light', switch: 'Switch', cover: 'Cover', none: 'None' },
  pl: { roller: 'Roleta', blind: 'Żaluzja', light: 'Światło', switch: 'Przełącznik', cover: 'Roleta', none: 'Brak' },
};
const badges = () => Object.fromEntries(captured.items.map((i) => [i.id, i.badge]));
const outputs = [
  { id: 'lamp', output_type: 'light' }, { id: 'sw', output_type: 'switch' },
  { id: 'relay', output_type: 'cover' }, { id: 'gate', output_type: 'none' },
];
const salon = {
  id: 'salon', name: 'Salon', protocol: 'mqtt',
  mqtt: { covers: [{ id: 'added', supports_tilt: true }, { id: 'free', name: 'Free' }] },
} as unknown as RemoteDevice;

afterEach(() => { cleanup(); captured.items = []; vi.restoreAllMocks(); });

describe.each(['en', 'pl'] as const)('type labels (%s)', (lang) => {
  const w = words[lang];
  const use = () => { i18n.lang = lang; };

  it('labels a local, an added remote and a not-added cover in an action', () => {
    use();
    const added = remoteCoverEntities(
      [{ id: 'salon_added', device_id: 'salon', output_id: 'added', output_type: 'cover' }],
      [salon],
    );
    const free = deviceOutputCandidates([salon], ['cover'], [{ device_id: 'salon', output_id: 'added', output_type: 'cover' }]);
    const zigbee = [{ device: { bridge: 'z', ieee: '0x1', friendly_name: 'Z' }, entity: { key: 'c', kind: 'cover' } }];
    render(
      <CoverAction
        action={{ action: 'cover' } as never} onUpdate={vi.fn()} t={translate}
        allCovers={[{ id: 'local', platform: 'time_based' }, ...added] as never}
        allAreas={[]} actionCoverOptions={['OPEN']} isCoverSaved={() => true}
        deviceCandidates={free} zigbeeCandidates={zigbee as never}
      />,
    );
    expect(badges()).toMatchObject({ local: w.roller, salon_added: w.blind, 'device:salon:free': w.roller });
    expect(captured.items.map((i) => i.badge)).toEqual([w.roller, w.blind, w.roller, w.roller]);
  });

  it('labels the covers of a schedule and of a remote output form', () => {
    use();
    const { container } = render(
      <ScheduleForm
        data={{ trigger: { type: 'sun', event: 'facade_sun_enter' } } as never} onChange={vi.fn()}
        allCovers={[{ id: 'kitchen', platform: 'venetian', facade_azimuth: 90 }, { id: 'all', covers: ['kitchen'] }] as never}
      />,
    );
    expect(container.textContent).toContain(`kitchen · ${w.blind}`);
    expect(container.textContent).toContain(`all · ${w.blind}`);
    cleanup();
    const form = render(
      <RemoteOutputForm
        data={{ device_id: 'e', output_type: 'cover' } as never} onChange={vi.fn()} isNew
        allRemoteDevices={[{ id: 'e', protocol: 'esphome_api', esphome_api: { covers: [{ id: 'v', name: 'V', supports_tilt: true }] } }] as never}
      />,
    );
    expect(form.container.textContent).toContain(`V (v) · ${w.blind}`);
  });

  it('labels the outputs of a template', () => {
    use();
    expect(buildOutputItems(outputs, translate).map((i) => i.badge)).toEqual([w.light, w.switch, w.cover, w.none]);
  });

  it('labels the outputs of a gate, relays without a type included', () => {
    use();
    render(<GateCoverForm data={{} as never} onChange={vi.fn()} allOutputs={outputs as never} allAreas={[]} allInputs={[]} {...({} as { allSensors: never; allRemoteInputs: never; allModbusDevices: never })} />);
    expect(Object.values(badges())).toEqual([w.light, w.switch, w.cover, w.none]);
  });

  it.each([
    ['output', { lamp: 'light', sw: 'switch', relay: 'cover', gate: 'none' }],
    ['cover', { a: 'blind', b: 'roller', group: 'blind' }],
  ] as const)('labels the %s entities of a condition', (entity, expected) => {
    use();
    render(
      <ActionConditions
        action={{ condition: { type: 'state', entity, entity_id: '', state: '' } } as never}
        onUpdate={vi.fn()} t={translate} allOutputs={outputs as never}
        allCovers={[{ id: 'a', platform: 'venetian' }, { id: 'b' }, { id: 'group', covers: ['a'] }] as never}
      />,
    );
    expect(badges()).toEqual(Object.fromEntries(Object.entries(expected).map(([id, key]) => [id, w[key]])));
  });
});

describe('another controller over its API', () => {
  it('offers its outputs and covers with their type, read from the running controller', async () => {
    const device = { id: 'b', name: 'B', protocol: 'boneio_api' } as unknown as RemoteDevice;
    vi.spyOn(axios, 'get').mockResolvedValue({ data: { devices: [{
      id: 'b',
      outputs: [{ id: 'l', type: 'light' }, { id: 's', type: 'switch' }],
      covers: [{ id: 'v', kind: 'venetian', supports_tilt: true }, { id: 'r', kind: 'time', supports_tilt: false }],
    }] } });
    await enrichRemoteDevicesWithCan([device]);
    expect(deviceOutputCandidates([device], ['switch', 'light', 'cover'], []).map((c) => `${c.id}:${c.kind}`))
      .toEqual(['l:light', 's:switch', 'v:cover', 'r:cover']);
    expect(getDeviceCovers(device).map((c) => c.supports_tilt)).toEqual([true, false]);
    expect(getDeviceEntities(device).map((o) => o.id)).toEqual(['l', 's']);
  });
});

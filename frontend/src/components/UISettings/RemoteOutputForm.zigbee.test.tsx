// @vitest-environment jsdom
/** A Zigbee entity with an entry already is not offered for another one. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render } from '@testing-library/react';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn(async () => ({ data: {} })), post: vi.fn() } }));
// Radix Select does not open in jsdom: a native select with the same props.
vi.mock('@/components/ui/select', () => ({
  Select: ({ value, onValueChange, children }: { value: string; onValueChange: (v: string) => void; children: React.ReactNode }) => (
    <select value={value} onChange={(e) => onValueChange(e.target.value)}>{children}</select>
  ),
  SelectTrigger: () => null,
  SelectValue: () => null,
  SelectContent: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  SelectGroup: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  SelectLabel: () => null,
  SelectItem: ({ value }: { value: string }) => <option value={value}>{value}</option>,
}));
const entity = (key: string) => ({ key, kind: 'switch', property: key.split('/')[1], label: 'State', controllable: true, diagnostic: false });
vi.mock('@/api/zigbee', () => ({
  useZigbeeBridges: () => [{
    id: 'zigbee', name: 'Zigbee', protocol: 'zigbee2mqtt', bridge_online: true,
    devices: [
      { ieee: '0xa', friendly_name: 'Gniazdko', available: true, entities: [entity('0xa/state')] },
      { ieee: '0xb', friendly_name: 'Lampa', available: true, entities: [entity('0xb/state')] },
    ],
  }],
}));

import RemoteOutputForm from './RemoteOutputForm';

const devices = [{ id: 'zigbee', name: 'Zigbee', protocol: 'zigbee2mqtt' }] as never;
const taken = [{ id: 'gniazdko', remote_source: 'zigbee2mqtt', device_id: 'zigbee', output_id: '0xa/state' }];
const options = (container: HTMLElement) => [...container.querySelectorAll('option')].map((o) => o.value);

describe('RemoteOutputForm on a Zigbee bridge', () => {
  afterEach(() => cleanup());

  it('offers only the entities without an entry', () => {
    const { container } = render(
      <RemoteOutputForm data={{ remote_source: 'zigbee2mqtt', device_id: 'zigbee' } as never} onChange={vi.fn()} isNew
        allRemoteDevices={devices} existingItems={taken as never} editingIndex={null} />,
    );
    expect(options(container)).toContain('0xb/state');
    expect(options(container)).not.toContain('0xa/state');
  });

  it('keeps the entity of the entry being edited', () => {
    const { container } = render(
      <RemoteOutputForm data={taken[0] as never} onChange={vi.fn()} isNew={false}
        allRemoteDevices={devices} existingItems={taken as never} editingIndex={0} />,
    );
    expect(options(container)).toContain('0xa/state');
  });
});

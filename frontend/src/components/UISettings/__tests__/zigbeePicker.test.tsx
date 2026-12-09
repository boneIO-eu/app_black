// @vitest-environment jsdom
/**
 * A Zigbee entity with no remote_outputs entry is picked in the action editor
 * like any output; the entry is written when the action is saved, before it.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';

const calls: string[] = [];
const put = vi.fn();
const post = vi.fn();
const remoteOutputs: Record<string, unknown>[] = [{ id: 'old', device_id: 'esp', output_id: 'relay' }];
/** remote_outputs as the controller has it. */
let server: Record<string, unknown>[] = remoteOutputs;

vi.mock('@/api/axios', () => ({
  default: {
    get: vi.fn(() => Promise.resolve({ data: { devices: [] } })),
    put: (...args: unknown[]) => put(...args),
    post: (...args: unknown[]) => post(...args),
  },
}));
vi.mock('@/api/configCache', () => ({
  fetchConfig: vi.fn(async () => ({ config: { remote_outputs: server } })),
  invalidateConfigCache: vi.fn(),
}));
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

import {
  draftRemoteInput,
  draftRemoteOutput,
  entityLabel,
  outputCandidates,
  OUTPUT_KINDS,
  type ZigbeeBridge,
  uniqueId,
} from '../helpers/zigbeeEntries';
import {
  clearPendingRemoteOutputs,
  describeSaveError,
  flushPendingRemoteOutputs,
  pendingRemoteOutputs,
  pickZigbeeTarget,
} from '../helpers/pendingRemoteOutputs';
import OutputAction from '../ActionFields/OutputAction';
import { TILT_ACTIONS, filterCoverActionsByPosition, remoteCoverEntities } from '../ActionFields/helpers';
import RemoteOutputFields from '../ActionFields/RemoteOutputFields';

const entity = (over: Record<string, unknown>) => ({
  property: 'state', label: 'State', controllable: true, diagnostic: false, endpoint: null,
  features: [], value: 'ON', entry: null, ...over,
});

const bridge: ZigbeeBridge = {
  id: 'zigbee', protocol: 'zigbee2mqtt', devices: [
    {
      ieee: '0xa', friendly_name: 'Łazienka gniazdko', available: true,
      entities: [
        entity({ key: '0xa/state', kind: 'switch' }),
        entity({ key: '0xa/child_lock', kind: 'lock', property: 'child_lock', label: 'Child lock' }),
        entity({ key: '0xa/temperature', kind: 'numeric', property: 'temperature', controllable: false, diagnostic: true }),
      ],
    },
    {
      ieee: '0xb', friendly_name: 'Kitchen', available: true,
      entities: [
        entity({ key: '0xb/state_l1', kind: 'switch', property: 'state_l1', endpoint: 'l1' }),
        entity({ key: '0xb/state_l2', kind: 'switch', property: 'state_l2', endpoint: 'l2' }),
      ],
    },
    {
      ieee: '0xc', friendly_name: 'Remote', available: true,
      entities: [entity({ key: '0xc/action', kind: 'action', property: 'action', label: 'Action', controllable: false, values: ['single', 'double'] })],
    },
  ],
} as unknown as ZigbeeBridge;

const [plug, kitchen, remote] = bridge.devices;

describe('Zigbee entries', () => {
  it('names an entry after the device and its channel, with an id free of Polish letters', () => {
    expect(draftRemoteOutput({ bridgeId: 'zigbee', device: plug, entity: plug.entities[0] }, [])).toEqual({
      id: 'lazienka_gniazdko_state', name: 'Łazienka gniazdko', remote_source: 'zigbee2mqtt',
      device_id: 'zigbee', output_id: '0xa/state', output_type: 'switch',
    });
    const l2 = draftRemoteOutput({ bridgeId: 'zigbee', device: kitchen, entity: kitchen.entities[1] }, ['kitchen_state_l2']);
    expect(l2.id).toBe('kitchen_state_l2_2');
    expect(l2.name).toBe('Kitchen L2');
    expect(entityLabel(kitchen.entities[1])).toBe('State L2');
  });

  it('makes a button press an event input on its one value', () => {
    expect(draftRemoteInput({ bridgeId: 'zigbee', device: remote, entity: remote.entities[0] }, [], 'double')).toEqual({
      id: 'remote_action_double', name: 'Remote double', remote_source: 'zigbee2mqtt',
      device_id: 'zigbee', input_id: '0xc/action/double', mode: 'event',
    });
  });

  it('offers the switches with no entry, and no settings or diagnostics', () => {
    const keys = outputCandidates([bridge], OUTPUT_KINDS, [{ device_id: 'zigbee', output_id: '0xb/state_l1' }])
      .map((c) => c.entity.key);
    expect(keys).toEqual(['0xa/state', '0xb/state_l2']);
  });
});

describe('uniqueId', () => {
  it('numbers the fallback for an empty base, never a bare _2', () => {
    expect(uniqueId('', [])).toBe('zigbee');
    expect(uniqueId('', ['zigbee'])).toBe('zigbee_2');
    expect(uniqueId('lampa', ['lampa', 'lampa_2'])).toBe('lampa_3');
  });
});

/** What the controller's append does: skip an entry there as it is, refuse a clash, write the rest. */
let reloadOk = true;
let writes = 0;
function appendOnServer(entries: Record<string, unknown>[]) {
  const target = (e: Record<string, unknown>) => `${String(e.device_id)}\n${String(e.output_id)}`;
  const fresh = entries.filter((e) => !server.some((c) => c.id === e.id && target(c) === target(e)));
  if (fresh.length === 0) return { status: 200, data: { written: false, reloaded: true } };
  const clash = fresh.find((e) => server.some((c) => c.id === e.id || target(c) === target(e)));
  if (clash) throw Object.assign(new Error('409'), { response: { status: 409, data: { detail: { code: 'entry_clash', id: clash.id } } } });
  server = [...server, ...fresh];
  writes += 1;
  return { status: 200, data: { written: true, reloaded: reloadOk } };
}

describe('saving an action on a picked Zigbee entity', () => {
  beforeEach(() => {
    calls.length = 0;
    clearPendingRemoteOutputs();
    server = remoteOutputs;
    reloadOk = true;
    writes = 0;
    put.mockReset();
    post.mockReset().mockImplementation(async (url: string, body: unknown) => {
      calls.push(`POST ${url}`);
      if (url === '/api/config/remote_outputs/append') return appendOnServer(body as Record<string, unknown>[]);
      return { status: 200, data: {} };
    });
  });
  afterEach(() => cleanup());

  it('picking reuses one entry per entity', () => {
    const target = { bridgeId: 'zigbee', device: plug, entity: plug.entities[0] };
    expect(pickZigbeeTarget(target, ['old'])).toBe('lazienka_gniazdko_state');
    expect(pickZigbeeTarget(target, ['old'])).toBe('lazienka_gniazdko_state');
    expect(pendingRemoteOutputs()).toHaveLength(1);
  });

  it('writes remote_outputs, reloads it, and only then lets the section be saved', async () => {
    pickZigbeeTarget({ bridgeId: 'zigbee', device: plug, entity: plug.entities[0] }, []);
    const section = [{ name: 'btn', actions: { single: [{ action: 'output', boneio_output: 'lazienka_gniazdko_state' }] } }];

    const saved = await flushPendingRemoteOutputs(section);

    expect(calls).toEqual(['POST /api/config/remote_outputs/append']);
    expect(post.mock.calls[0][1]).toEqual([expect.objectContaining({ id: 'lazienka_gniazdko_state', output_id: '0xa/state' })]);
    expect(server).toEqual([...remoteOutputs, expect.objectContaining({ id: 'lazienka_gniazdko_state' })]);
    expect(saved).toEqual({ entries: [expect.objectContaining({ id: 'lazienka_gniazdko_state' })], reloaded: true });
    expect(pendingRemoteOutputs()).toHaveLength(0);
  });

  it('an editor still holding the list from before the write gets the same entry, written once', async () => {
    const target = { bridgeId: 'zigbee', device: plug, entity: plug.entities[0] };
    const id = pickZigbeeTarget(target, []);
    await flushPendingRemoteOutputs({ boneio_output: id });
    calls.length = 0;

    expect(pickZigbeeTarget(target, [])).toBe(id);
    expect(await flushPendingRemoteOutputs({ boneio_output: id })).toEqual({ entries: [expect.objectContaining({ id })], reloaded: true });
    expect(writes).toBe(1);
    expect(server).toHaveLength(remoteOutputs.length + 1);
    expect(pendingRemoteOutputs()).toHaveLength(0);
  });

  it('a cancelled pick, written meanwhile from another editor or tab, does not block the save', async () => {
    const target = { bridgeId: 'zigbee', device: plug, entity: plug.entities[0] };
    const id = pickZigbeeTarget(target, []);
    server = [...remoteOutputs, { id, name: 'x', device_id: 'zigbee', output_id: '0xa/state' }];

    expect((await flushPendingRemoteOutputs({ boneio_output: id }))?.entries).toHaveLength(1);
    expect(writes).toBe(0);
    expect(pendingRemoteOutputs()).toHaveLength(0);
  });

  it('an entry written and then deleted is not an output any more; picking it again writes it again', async () => {
    const target = { bridgeId: 'zigbee', device: plug, entity: plug.entities[0] };
    const id = pickZigbeeTarget(target, []);
    await flushPendingRemoteOutputs({ boneio_output: id });
    server = remoteOutputs;
    expect(pendingRemoteOutputs()).toHaveLength(0);

    expect(pickZigbeeTarget(target, [])).toBe(id);
    await flushPendingRemoteOutputs({ boneio_output: id });
    expect(writes).toBe(2);
  });

  it('a pick the action no longer holds is offered as a candidate again, not as an output', () => {
    pickZigbeeTarget({ bridgeId: 'zigbee', device: plug, entity: plug.entities[0] }, []);
    render(
      <OutputAction
        action={{ action: 'output', boneio_output: '' }}
        onUpdate={vi.fn()}
        t={(key: string) => key}
        allOutputs={[]}
        allOutputGroups={[]}
        actionOutputOptions={['TOGGLE', 'ON', 'OFF']}
        zigbeeBridges={[bridge]}
      />,
    );
    fireEvent.click(screen.getByText('event_form.select_output'));
    expect(screen.getAllByText(/zigbee\.from_remote_devices/).length).toBeGreaterThan(0);
    expect(screen.queryByText('Łazienka gniazdko')).toBeNull();
  });

  it('refuses an entry on an entity that already has one on the controller', async () => {
    pickZigbeeTarget({ bridgeId: 'esp', device: { ...plug, friendly_name: 'Relay' }, entity: { ...plug.entities[0], key: 'relay' } }, []);
    const refused = await flushPendingRemoteOutputs({ boneio_output: 'relay_state' }).catch((e: unknown) => e);
    expect(writes).toBe(0);
    const t = vi.fn((key: string, params?: Record<string, string>) => `${key} ${params?.id}`);
    expect(describeSaveError(refused, t)).toBe('zigbee.entry_clash relay_state');
  });

  it('says when remote_outputs is written but the controller did not reload it', async () => {
    reloadOk = false;
    pickZigbeeTarget({ bridgeId: 'zigbee', device: plug, entity: plug.entities[0] }, []);
    expect(await flushPendingRemoteOutputs({ boneio_output: 'lazienka_gniazdko_state' })).toMatchObject({ reloaded: false });
    expect(pendingRemoteOutputs()).toHaveLength(0);
  });

  it('writes nothing when the saved data does not use the picked entity', async () => {
    pickZigbeeTarget({ bridgeId: 'zigbee', device: plug, entity: plug.entities[0] }, []);
    expect(await flushPendingRemoteOutputs([{ actions: { single: [{ action: 'output', boneio_output: 'x' }] } }])).toBeNull();
    expect(calls).toEqual([]);
    expect(pendingRemoteOutputs()).toHaveLength(1);
  });

  it('keeps the entry pending and fails when remote_outputs cannot be written', async () => {
    post.mockRejectedValueOnce(new Error('422'));
    pickZigbeeTarget({ bridgeId: 'zigbee', device: plug, entity: plug.entities[0] }, []);
    await expect(flushPendingRemoteOutputs({ boneio_output: 'lazienka_gniazdko_state' })).rejects.toThrow('422');
    expect(writes).toBe(0);
    expect(pendingRemoteOutputs()).toHaveLength(1);
  });

  it('the output picker lists the entity under its device and points the action at the new entry', () => {
    const onUpdate = vi.fn();
    render(
      <OutputAction
        action={{ action: 'output', boneio_output: '' }}
        onUpdate={onUpdate}
        t={(key: string) => key}
        allOutputs={[]}
        allOutputGroups={[]}
        actionOutputOptions={['TOGGLE', 'ON', 'OFF']}
        zigbeeBridges={[bridge]}
      />,
    );
    fireEvent.click(screen.getByText('event_form.select_output'));
    expect(screen.queryByText('Child lock')).toBeNull();
    fireEvent.click(screen.getByText('State L2'));
    expect(onUpdate).toHaveBeenCalledWith('__batch', expect.objectContaining({ boneio_output: 'kitchen_state_l2' }));
    expect(pendingRemoteOutputs()).toEqual([expect.objectContaining({ id: 'kitchen_state_l2', name: 'Kitchen L2' })]);
  });
});

describe('an output action on a Zigbee entry', () => {
  afterEach(() => cleanup());
  const zigbeeDevice = { id: 'zigbee', protocol: 'zigbee2mqtt' } as never;

  const renderOn = (kind: string, features: string[]) => render(
    <RemoteOutputFields
      action={{ action: 'output', boneio_output: 'bulb', action_output: 'ON', brightness: 100 }}
      onUpdate={vi.fn()}
      t={(key: string) => key}
      remoteDevice={zigbeeDevice}
      entityId="0xd/state"
      actionOutputOptions={['TOGGLE', 'ON', 'OFF', 'SET_BRIGHTNESS', 'CYCLE_COLOR']}
      zigbeeEntity={entity({ key: '0xd/state', kind, features }) as never}
    />,
  );

  it('switches a bulb that dims on at a brightness', () => {
    renderOn('light', ['brightness', 'color_temp']);
    expect(screen.getByText('event_form.brightness')).toBeTruthy();
  });

  it('only switches a plug', () => {
    renderOn('switch', []);
    expect(screen.queryByText('event_form.brightness')).toBeNull();
  });
});

describe('a Zigbee cover in the cover picker', () => {
  const blind = (features: string[]) => ({
    id: 'zigbee', protocol: 'zigbee2mqtt', devices: [{
      ieee: '0xc', friendly_name: 'Roleta', available: true,
      entities: [entity({ key: '0xc/state', kind: 'cover', features })],
    }],
  }) as unknown as ZigbeeBridge;
  const entry = { id: 'roleta', name: 'Roleta', device_id: 'zigbee', output_id: '0xc/state', output_type: 'cover' };
  const options = ['OPEN', 'SET_POSITION', 'TILT_OPEN'];
  const offered = (features: string[]) => {
    const [cover] = remoteCoverEntities([entry] as never, [{ id: 'zigbee', protocol: 'zigbee2mqtt' }] as never, [blind(features)]);
    // As CoverAction filters them: tilt for a venetian cover only.
    const tilt = cover.platform === 'venetian' ? options : options.filter((o) => !TILT_ACTIONS.includes(o));
    return filterCoverActionsByPosition(tilt, cover);
  };

  it('is offered a position and tilt only when it has them', () => {
    expect(offered([])).toEqual(['OPEN']);
    expect(offered(['position'])).toEqual(['OPEN', 'SET_POSITION']);
    expect(offered(['position', 'tilt'])).toEqual(options);
  });
});

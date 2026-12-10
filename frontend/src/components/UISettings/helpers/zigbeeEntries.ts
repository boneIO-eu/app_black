/**
 * Zigbee2MQTT entities as the panel reads them from `/api/remote-devices/all`,
 * and the `remote_outputs` / `remote_inputs` entries made from them.
 *
 * An entity is reached by its `key` (`<ieee>/<property>`, or
 * `<ieee>/action/<value>` for one button press); that key is the entry's
 * `output_id` / `input_id`, and the bridge's id is its `device_id`.
 */
import { slugifyId } from './slugifyId';

export type ZigbeeEntityKind =
  | 'switch' | 'light' | 'cover' | 'climate' | 'binary' | 'action' | 'numeric' | 'enum' | 'lock' | 'other';

export interface ZigbeeEntity {
  key: string;
  kind: ZigbeeEntityKind;
  property: string;
  label: string;
  unit?: string | null;
  controllable: boolean;
  /** Zigbee2MQTT takes a value for it (a lock never: it is only shown). */
  settable?: boolean;
  diagnostic: boolean;
  endpoint?: string | null;
  values?: string[];
  value_min?: number | null;
  value_max?: number | null;
  value_step?: number | null;
  value_on?: unknown;
  value_off?: unknown;
  features?: string[];
  value?: unknown;
  sensor_id?: string | null;
  /** Id of the entry on this entity, remote_outputs first; null for none. */
  entry?: string | null;
  /** Action entities only: value -> id of its remote_inputs entry. */
  entries?: Record<string, string>;
}

export interface ZigbeeDevice {
  ieee: string;
  friendly_name: string;
  model?: string;
  vendor?: string;
  description?: string;
  available: boolean;
  entities: ZigbeeEntity[];
}

/** One configured Zigbee2MQTT bridge, as `/api/remote-devices/all` lists it. */
export interface ZigbeeBridge {
  id: string;
  name?: string;
  protocol: 'zigbee2mqtt';
  base_topic?: string;
  bridge_online?: boolean;
  overlapping_mqtt_inputs?: string[];
  devices: ZigbeeDevice[];
}

/** An entity together with where it lives. */
export interface ZigbeeTarget {
  bridgeId: string;
  device: ZigbeeDevice;
  entity: ZigbeeEntity;
}

/** Entity kinds an output action can drive; a thermostat head is switched on and off. */
export const OUTPUT_KINDS: ZigbeeEntityKind[] = ['switch', 'light', 'climate'];
/** Entity kinds a cover action can drive. */
export const COVER_KINDS: ZigbeeEntityKind[] = ['cover'];
/** Entity kinds an input entry can be made from. */
export const INPUT_KINDS: ZigbeeEntityKind[] = ['binary', 'action'];

/** The bridges in a `/api/remote-devices/all` answer. */
export function zigbeeBridgesOf(devices: unknown): ZigbeeBridge[] {
  if (!Array.isArray(devices)) return [];
  return devices
    .filter((d) => d && d.protocol === 'zigbee2mqtt')
    .map((d) => ({ ...d, devices: Array.isArray(d.devices) ? d.devices : [] }));
}

/** "L2" for a channel of a multi-channel device; empty for a single one. */
export function channelOf(entity: ZigbeeEntity): string {
  return entity.endpoint ? entity.endpoint.toUpperCase() : '';
}

/** What an entity is called within its device: its label, with the channel. */
export function entityLabel(entity: ZigbeeEntity): string {
  const channel = channelOf(entity);
  return channel ? `${entity.label} ${channel}` : entity.label;
}

/** An id built from `base`, made unique against `taken` with _2, _3, ... */
export function uniqueId(base: string, taken: Iterable<string>): string {
  const used = new Set(taken);
  const stem = base || 'zigbee';
  let id = stem;
  for (let n = 2; used.has(id); n++) id = `${stem}_${n}`;
  return id;
}

/** The output type an entry on this entity gets. */
export function outputTypeFor(kind: ZigbeeEntityKind): 'light' | 'cover' | 'switch' {
  return kind === 'light' ? 'light' : kind === 'cover' ? 'cover' : 'switch';
}

/** A new `remote_outputs` entry driving this entity. */
export function draftRemoteOutput(target: ZigbeeTarget, takenIds: Iterable<string>): Record<string, string> {
  const { bridgeId, device, entity } = target;
  const channel = channelOf(entity);
  return {
    id: uniqueId(slugifyId(`${device.friendly_name} ${entity.property}`), takenIds),
    name: channel ? `${device.friendly_name} ${channel}` : device.friendly_name,
    remote_source: 'zigbee2mqtt',
    device_id: bridgeId,
    output_id: entity.key,
    output_type: outputTypeFor(entity.kind),
  };
}

/**
 * A new `remote_inputs` entry on this entity. An action entity needs the one
 * value it reacts to, and runs as an event; a binary one is a binary sensor.
 */
export function draftRemoteInput(
  target: ZigbeeTarget,
  takenIds: Iterable<string>,
  actionValue?: string,
): Record<string, string> {
  const { bridgeId, device, entity } = target;
  const channel = channelOf(entity);
  const isAction = entity.kind === 'action';
  const suffix = isAction ? `action ${actionValue}` : entity.property;
  const entry: Record<string, string> = {
    id: uniqueId(slugifyId(`${device.friendly_name} ${suffix}`), takenIds),
    name: [device.friendly_name, channel, isAction ? actionValue : ''].filter(Boolean).join(' '),
    remote_source: 'zigbee2mqtt',
    device_id: bridgeId,
    input_id: isAction ? `${device.ieee}/action/${actionValue}` : entity.key,
  };
  if (isAction) entry.mode = 'event';
  return entry;
}

/** Every entity of these kinds that can be set and is not a diagnostic. */
export function controllableTargets(bridges: ZigbeeBridge[], kinds: ZigbeeEntityKind[]): ZigbeeTarget[] {
  const out: ZigbeeTarget[] = [];
  for (const bridge of bridges) {
    for (const device of bridge.devices) {
      for (const entity of device.entities || []) {
        if (entity.controllable && !entity.diagnostic && kinds.includes(entity.kind)) {
          out.push({ bridgeId: bridge.id, device, entity });
        }
      }
    }
  }
  return out;
}

/** The entity a remote_outputs entry points at, when it is on a Zigbee bridge. */
export function findZigbeeTarget(
  bridges: ZigbeeBridge[],
  deviceId: string | undefined,
  key: string | undefined,
): ZigbeeTarget | undefined {
  const bridge = bridges.find((b) => b.id === deviceId);
  if (!bridge || !key) return undefined;
  for (const device of bridge.devices) {
    const entity = (device.entities || []).find((e) => e.key === key);
    if (entity) return { bridgeId: bridge.id, device, entity };
  }
  return undefined;
}

/** The picker id of an entity that has no entry yet; never a valid entry id. */
export const candidateId = (target: ZigbeeTarget): string => `zigbee:${target.bridgeId}:${target.entity.key}`;

/**
 * Entities of these kinds with no remote_outputs entry in `outputs` (the
 * configuration as edited, so an entry still unsaved counts).
 */
export function outputCandidates(
  bridges: ZigbeeBridge[],
  kinds: ZigbeeEntityKind[],
  outputs: Array<{ device_id?: string; output_id?: string }>,
): ZigbeeTarget[] {
  const used = new Set(outputs.filter((o) => o.device_id).map((o) => `${o.device_id}\n${o.output_id}`));
  return controllableTargets(bridges, kinds).filter((t) => !used.has(`${t.bridgeId}\n${t.entity.key}`));
}

/**
 * What a remote_inputs entry on these bridges can listen to: each sensor,
 * and each value of a button's action (one entry per press kind).
 */
export function zigbeeInputOptions(bridges: ZigbeeBridge[]): Array<{ id: string; name: string }> {
  const out: Array<{ id: string; name: string }> = [];
  for (const bridge of bridges) {
    for (const device of bridge.devices) {
      for (const entity of device.entities || []) {
        if (entity.kind === 'binary') {
          out.push({ id: entity.key, name: `${device.friendly_name} · ${entityLabel(entity)}` });
        } else if (entity.kind === 'action') {
          for (const value of entity.values || []) {
            out.push({ id: `${device.ieee}/action/${value}`, name: `${device.friendly_name} · ${value}` });
          }
        }
      }
    }
  }
  return out;
}

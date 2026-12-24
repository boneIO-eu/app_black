/**
 * Outputs and covers a remote device reports (a boneIO Black over MQTT, CAN or
 * its API, an ESPHome device) that have no `remote_outputs` entry yet, offered in
 * an action picker the way Zigbee entities are: picking one makes the entry.
 * Zigbee bridges list theirs in zigbeeEntries; WLED segments are not offered.
 */
import type { RemoteDevice } from '../ActionFields/types';
import { slugifyId } from './slugifyId';
import { uniqueId } from './zigbeeEntries';

export type DeviceOutputKind = 'switch' | 'light' | 'cover';

/** One output or cover of a remote device. */
export interface DeviceTarget {
  device: RemoteDevice;
  id: string;
  name: string;
  kind: DeviceOutputKind;
  /** A valve is switched like any relay, but its entry says it is one. */
  valve?: boolean;
}

type Reported = { id?: string; name?: string; type?: string } | null | undefined;

/** What the device reports, by kind. */
function reportedTargets(device: RemoteDevice): DeviceTarget[] {
  const list = (items: Reported[] | undefined, kind: (i: Reported) => DeviceOutputKind): DeviceTarget[] =>
    (items || []).filter((i) => i?.id).map((i) => ({
      device, id: i!.id!, name: i!.name || i!.id!, kind: kind(i), ...(i!.type === 'valve' ? { valve: true } : {}),
    }));
  const as = (kind: DeviceOutputKind) => () => kind;
  switch (device.protocol) {
    case 'esphome_api':
      return [
        ...list(device.esphome_api?.switches, as('switch')),
        ...list(device.esphome_api?.lights, as('light')),
        ...list(device.esphome_api?.covers, as('cover')),
      ];
    case 'mqtt':
      return [
        ...list(device.mqtt?.outputs, (i) => (i?.type === 'light' ? 'light' : 'switch')),
        ...list(device.mqtt?.covers, as('cover')),
      ];
    // What a CAN slave or another controller over its API has, read live.
    case 'can':
    case 'boneio_api':
      return [
        ...list(device._can_outputs, (i) => (i?.type === 'led' || i?.type === 'light' ? 'light' : 'switch')),
        ...list(device._can_covers, as('cover')),
      ];
    default:
      return [];
  }
}

/**
 * Targets of these kinds with no entry in `outputs` (the configuration as
 * edited, so an entry still unsaved counts).
 */
export function deviceOutputCandidates(
  devices: RemoteDevice[],
  kinds: DeviceOutputKind[],
  outputs: Array<{ device_id?: string; output_id?: string; output_type?: string }>,
): DeviceTarget[] {
  // A cover and an output may have one id on a device: two entities.
  const key = (device?: string, id?: string, cover?: boolean) => `${device}\n${id}\n${!!cover}`;
  const used = new Set(outputs.filter((o) => o.device_id).map((o) => key(o.device_id, o.output_id, o.output_type === 'cover')));
  return devices
    .flatMap(reportedTargets)
    .filter((t) => kinds.includes(t.kind) && !used.has(key(t.device.id, t.id, t.kind === 'cover')));
}

/** The picker id of a target that has no entry yet; never a valid entry id. */
export const deviceCandidateId = (target: DeviceTarget): string => `device:${target.device.id}:${target.id}`;

/** A new `remote_outputs` entry driving this target. */
export function draftDeviceOutput(target: DeviceTarget, takenIds: Iterable<string>): Record<string, string> {
  const { device } = target;
  return {
    id: uniqueId(slugifyId(`${device.name || device.id} ${target.name}`), takenIds),
    name: target.name,
    remote_source: device.protocol || 'mqtt',
    device_id: device.id,
    output_id: target.id,
    output_type: target.valve ? 'valve' : target.kind,
  };
}

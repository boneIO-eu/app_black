/**
 * What an output picker offers beyond the configured outputs: the outputs
 * remote devices report and Zigbee entities that have no `remote_outputs`
 * entry yet, listed under their device. Picking one makes a pending entry
 * (see pendingRemoteOutputs) and yields the id the field then holds.
 * Shared by the action editor and the template and sensor forms.
 */
import type { EntityItem } from '../EntitySelectDropdown';
import type { OutputEntity } from '@/types/config';
import type { RemoteDevice } from '../ActionFields/types';
import { coverSupportsTilt, getDeviceCovers, remoteOutputId } from '../ActionFields/helpers';
import { OUTPUT_KINDS, candidateId, entityLabel, outputCandidates, type ZigbeeBridge, type ZigbeeEntityKind } from './zigbeeEntries';
import { deviceCandidateId, deviceOutputCandidates, type DeviceOutputKind } from './deviceEntries';
import { pickDeviceTarget, pickZigbeeTarget, usePendingRemoteOutputs } from './pendingRemoteOutputs';

type Translate = (key: string, params?: Record<string, string | number>) => string;

/** The id an output entry is reached by: its own, or a remote output's registered one. */
export const outputId = (output: OutputEntity): string => output.id || output.boneio_output || remoteOutputId(output);

/** Short label for an output type, from the i18n texts. */
export const outputTypeBadge = (t: Translate, outputType?: string): string | undefined => {
  if (!outputType) return undefined;
  return t(`outputs.output_types.${outputType}`);
};

/** Badge colour class for an output type. */
export const outputBadgeClass = (outputType?: string): string => {
  switch (outputType) {
    case 'light': return 'badge-warning';
    case 'switch': return 'badge-info';
    case 'valve': return 'badge-accent';
    case 'button': return 'badge-secondary';
    default: return 'badge-ghost';
  }
};

/** A cover says whether it is a roller or a venetian blind. */
export const coverTypeBadge = (t: Translate, venetian: boolean) => ({
  badge: t(venetian ? 'covers.type_venetian' : 'covers.type_time_based'),
  badgeClass: venetian ? 'badge-accent' : 'badge-info',
});

/** Zigbee kinds a template or sensor switches: a thermostat head is not a relay. */
export const SWITCHED_KINDS: ZigbeeEntityKind[] = ['switch', 'light'];

/**
 * Candidates for a picker over `outputs`, and how to pick one.
 *
 * `selected` are the ids the fields hold now: a pending entry only stays in
 * `outputs` while a field holds it, so a pick nobody keeps goes back to being
 * a candidate. `items` are the candidates only; the caller lists `outputs` itself.
 */
export function useRemoteOutputPicker(
  outputs: OutputEntity[],
  selected: string[],
  devices: RemoteDevice[],
  bridges: ZigbeeBridge[],
  t: Translate,
  zigbeeKinds: ZigbeeEntityKind[] = OUTPUT_KINDS,
  deviceKinds: DeviceOutputKind[] = ['switch', 'light'],
) {
  const stored = usePendingRemoteOutputs() as OutputEntity[];
  const known = new Set(outputs.map(outputId));
  const pending = stored.filter((p) => selected.includes(outputId(p)) && !known.has(outputId(p)));
  const all = pending.length ? [...outputs, ...pending] : outputs;
  const zigbee = outputCandidates(bridges, zigbeeKinds, all);
  const fromDevices = deviceOutputCandidates(devices, deviceKinds, all);

  const items: EntityItem[] = [
    ...zigbee.map((c): EntityItem => ({
      id: candidateId(c),
      name: entityLabel(c.entity),
      group: `${t('zigbee.from_remote_devices')} · ${c.device.friendly_name}`,
      ...(c.entity.kind === 'cover'
        ? coverTypeBadge(t, !!c.entity.features?.includes('tilt'))
        : { badge: t(`zigbee.kinds.${c.entity.kind}`), badgeClass: 'badge-ghost' }),
    })),
    ...fromDevices.map((c): EntityItem => ({
      id: deviceCandidateId(c),
      name: c.name,
      group: `${t('zigbee.from_remote_devices')} · ${c.device.name || c.device.id}`,
      ...(c.kind === 'cover'
        ? coverTypeBadge(t, coverSupportsTilt(getDeviceCovers(c.device).find((r) => r.id === c.id)))
        : { badge: outputTypeBadge(t, c.valve ? 'valve' : c.kind), badgeClass: outputBadgeClass(c.valve ? 'valve' : c.kind) }),
    })),
  ];

  /** The id to store for a picked item: a candidate becomes a pending entry, anything else stays. */
  const pick = (picked: string, otherIds: Iterable<string> = []): string => {
    const taken = [...all.map(outputId), ...otherIds];
    const candidate = zigbee.find((c) => candidateId(c) === picked);
    if (candidate) return pickZigbeeTarget(candidate, taken);
    const deviceCandidate = fromDevices.find((c) => deviceCandidateId(c) === picked);
    return deviceCandidate ? pickDeviceTarget(deviceCandidate, taken) : picked;
  };

  /** Whether `id` is an entry on another device's output. */
  const isRemote = (id: string): boolean => !!id && all.some((o) => !!o.device_id && outputId(o) === id);

  return { outputs: all, pending, items, pick, isRemote };
}

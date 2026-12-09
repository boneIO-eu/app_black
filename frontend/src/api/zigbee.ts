/**
 * The live picture of remote devices (`/api/remote-devices/all`), shared by
 * every picker and the Remote devices screen, and the one way they add an
 * entry to `remote_outputs` / `remote_inputs`.
 */
import { useEffect, useState } from 'react';
import axios from '@/api/axios';
import { fetchConfig, invalidateConfigCache } from '@/api/configCache';
import { zigbeeBridgesOf, type ZigbeeBridge } from '@/components/UISettings/helpers/zigbeeEntries';

/** One element of `/api/remote-devices/all`; Zigbee bridges carry more (see ZigbeeBridge). */
export type LiveRemoteDevice = Record<string, unknown> & { id: string; name?: string; protocol?: string };

// Every action row of a long form asks; one request answers them all for a while.
const MAX_AGE_MS = 10_000;
let cached: { at: number; promise: Promise<LiveRemoteDevice[]> } | null = null;

/** The live remote devices; a failed request reads as none. */
export function fetchLiveRemoteDevices(fresh = false): Promise<LiveRemoteDevice[]> {
  if (!fresh && cached && Date.now() - cached.at < MAX_AGE_MS) return cached.promise;
  const promise = axios
    .get<{ devices?: LiveRemoteDevice[] }>('/api/remote-devices/all')
    .then(({ data }) => (Array.isArray(data?.devices) ? data.devices : []))
    .catch(() => [] as LiveRemoteDevice[]);
  cached = { at: Date.now(), promise };
  return promise;
}

/**
 * The live remote devices, refreshed every `pollMs` while mounted (0: once).
 * Returns them and a function to refresh at once.
 */
export function useLiveRemoteDevices(pollMs = 0): { devices: LiveRemoteDevice[]; refresh: () => void } {
  const [devices, setDevices] = useState<LiveRemoteDevice[]>([]);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let cancelled = false;
    const load = (fresh: boolean) => fetchLiveRemoteDevices(fresh).then((d) => { if (!cancelled) setDevices(d); });
    void load(tick > 0);
    const timer = pollMs > 0 ? setInterval(() => void load(true), pollMs) : undefined;
    return () => { cancelled = true; if (timer) clearInterval(timer); };
  }, [pollMs, tick]);
  return { devices, refresh: () => setTick((n) => n + 1) };
}

/** The configured Zigbee2MQTT bridges with their devices, live. */
export function useZigbeeBridges(): ZigbeeBridge[] {
  return zigbeeBridgesOf(useLiveRemoteDevices().devices);
}

/** An entry refused because its id or its entity already has one in the section. */
export class EntryClashError extends Error {
  constructor(readonly id: string, readonly section: string) {
    super(`'${id}' or its entity is already in ${section}`);
  }
}

/**
 * Append entries to `remote_outputs` or `remote_inputs` and apply them.
 *
 * The list is read fresh from the controller, so whatever else is in it
 * stays; an entry already there as it is is skipped, one whose id or entity
 * is already taken is refused rather than written twice. Throws when the save
 * is refused; the reload failing is not an error, the file is written.
 * Returns whether the controller runs what is in the file (false: the
 * reload failed, worth telling the user).
 */
export async function appendSectionEntries(
  section: 'remote_outputs' | 'remote_inputs',
  entries: Record<string, unknown>[],
): Promise<boolean> {
  invalidateConfigCache();
  const { config } = (await fetchConfig()) as { config?: Record<string, unknown> };
  const current = Array.isArray(config?.[section]) ? (config![section] as Record<string, unknown>[]) : [];
  // One entry per entity: a second one on the same key would leave one of them deaf.
  const target = (e: Record<string, unknown>) => `${String(e.device_id)}\n${String(e.output_id ?? e.input_id)}`;
  const ids = new Set(current.map((e) => e.id).filter(Boolean));
  const targets = new Set(current.map(target));
  // Already there as it is (written from another editor or tab): nothing to write.
  const present = (e: Record<string, unknown>) => current.some((c) => c.id === e.id && target(c) === target(e));
  const fresh = entries.filter((e) => !present(e));
  if (fresh.length === 0) return true;
  const clash = fresh.find((e) => ids.has(e.id) || targets.has(target(e)));
  if (clash) throw new EntryClashError(String(clash.id), section);
  const next = [...current, ...fresh];
  await axios.put(`/api/config/${section}`, next, { timeout: 30_000 });
  const reloaded = await axios.post('/api/config/reload', [section], { timeout: 30_000 }).then(() => true, () => false);
  invalidateConfigCache();
  cached = null;
  return reloaded;
}

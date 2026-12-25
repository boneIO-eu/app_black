/**
 * The live picture of remote devices (`/api/remote-devices/all`), shared by
 * every picker and the Remote devices screen, and the one way they add an
 * entry to `remote_outputs` / `remote_inputs`.
 */
import { useEffect, useState } from 'react';
import axios from '@/api/axios';
import { invalidateConfigCache } from '@/api/configCache';
import { notApplied, recordNotApplied, type NotApplied } from '@/api/notApplied';
import { zigbeeBridgesOf, type ZigbeeBridge } from '@/components/UISettings/helpers/zigbeeEntries';

/** One element of `/api/remote-devices/all`; Zigbee bridges carry more (see ZigbeeBridge). */
export type LiveRemoteDevice = Record<string, unknown> & { id: string; name?: string; protocol?: string };

// Every action row of a long form asks; one request answers them all for a while.
const MAX_AGE_MS = 10_000;
let cached: { at: number; promise: Promise<LiveRemoteDevice[] | null> } | null = null;

/** The live remote devices, or null when the request failed (never kept). */
function loadLiveRemoteDevices(fresh: boolean): Promise<LiveRemoteDevice[] | null> {
  if (!fresh && cached && Date.now() - cached.at < MAX_AGE_MS) return cached.promise;
  const promise: Promise<LiveRemoteDevice[] | null> = axios
    .get<{ devices?: LiveRemoteDevice[] }>('/api/remote-devices/all')
    .then(({ data }) => (Array.isArray(data?.devices) ? data.devices : []))
    .catch(() => {
      if (cached?.promise === promise) cached = null;
      return null;
    });
  cached = { at: Date.now(), promise };
  return promise;
}

/** What was read before no longer holds: a device was just added. */
export function forgetLiveRemoteDevices(): void {
  cached = null;
}

/** The live remote devices; a failed request reads as none. */
export function fetchLiveRemoteDevices(fresh = false): Promise<LiveRemoteDevice[]> {
  return loadLiveRemoteDevices(fresh).then((devices) => devices ?? []);
}

/**
 * The live remote devices, refreshed every `pollMs` while mounted and the
 * page is shown (0: once, null: not at all). A failed read keeps what was shown, and an answer
 * older than the one shown is dropped. Returns them and a function to
 * refresh at once.
 */
export function useLiveRemoteDevices(pollMs: number | null = 0): { devices: LiveRemoteDevice[]; refresh: () => void } {
  const [devices, setDevices] = useState<LiveRemoteDevice[]>([]);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (pollMs === null) return;
    let cancelled = false;
    let asked = 0;
    let shown = 0;
    const load = (fresh: boolean) => {
      const seq = ++asked;
      void loadLiveRemoteDevices(fresh).then((d) => {
        if (cancelled || d === null || seq < shown) return;
        shown = seq;
        setDevices(d);
      });
    };
    load(tick > 0);
    if (pollMs <= 0) return () => { cancelled = true; };
    const timer = setInterval(() => { if (!document.hidden) load(true); }, pollMs);
    const onShown = () => { if (!document.hidden) load(true); };
    document.addEventListener('visibilitychange', onShown);
    return () => {
      cancelled = true;
      clearInterval(timer);
      document.removeEventListener('visibilitychange', onShown);
    };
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
 * The controller adds them to the file as it is, so whatever else is in the
 * section stays as written; an entry already there as it is is skipped, one
 * whose id or entity is already taken is refused rather than written twice.
 * Throws when the save is refused; the reload failing is not an error, the
 * file is written and the failure is shown by the notice. Returns whether the
 * controller runs what is in the file.
 */
export async function appendSectionEntries(
  section: 'remote_outputs' | 'remote_inputs',
  entries: Record<string, unknown>[],
): Promise<boolean> {
  try {
    const { data } = await axios.post<{ written: boolean; reloaded: boolean; applied?: boolean; not_applied?: NotApplied[] }>(
      `/api/config/${section}/append`, entries, { timeout: 30_000 },
    );
    recordNotApplied([section], notApplied([section], data));
    return data.reloaded;
  } catch (err) {
    const detail = (err as { response?: { status?: number; data?: { detail?: { code?: string; id?: string } } } })
      .response;
    if (detail?.status === 409 && detail.data?.detail?.code === 'entry_clash') {
      throw new EntryClashError(String(detail.data.detail.id), section);
    }
    throw err;
  } finally {
    invalidateConfigCache();
    cached = null;
  }
}

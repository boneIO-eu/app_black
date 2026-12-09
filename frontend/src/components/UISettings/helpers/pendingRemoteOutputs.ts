/**
 * remote_outputs entries picked in an action editor and not written yet.
 *
 * Picking a Zigbee entity with no entry points the action at the id its entry
 * will have; the entry itself is written by the save of that action, first,
 * so the action never names an output the controller does not have. One
 * entry per entity: two actions picking the same switch share it. Whether an
 * entry is written is read from the controller at the save, never kept here:
 * a written entry leaves this list, and the configuration lists it from then on.
 */
import { useSyncExternalStore } from 'react';
import { EntryClashError, appendSectionEntries } from '@/api/zigbee';
import { draftRemoteOutput, type ZigbeeTarget } from './zigbeeEntries';

type Entry = Record<string, string>;

let pending: Entry[] = [];
const listeners = new Set<() => void>();
const changed = (next: Entry[]) => { pending = next; listeners.forEach((l) => l()); };

/** The entries picked and still waiting for a save. */
export const pendingRemoteOutputs = (): Entry[] => pending;

/** Forget every picked entry. */
export const clearPendingRemoteOutputs = (): void => changed([]);

/** The picked entries, re-rendering on change. */
export function usePendingRemoteOutputs(): Entry[] {
  return useSyncExternalStore(
    (listener) => { listeners.add(listener); return () => { listeners.delete(listener); }; },
    pendingRemoteOutputs,
  );
}

/**
 * The entry id an action on this entity uses; the entry waits for the save.
 * @param takenIds ids an output can already be reached by (outputs, groups, covers).
 */
export function pickZigbeeTarget(target: ZigbeeTarget, takenIds: Iterable<string>): string {
  const found = pending.find((e) => e.device_id === target.bridgeId && e.output_id === target.entity.key);
  if (found) return found.id;
  const entry = draftRemoteOutput(target, [...takenIds, ...pending.map((e) => e.id)]);
  changed([...pending, entry]);
  return entry.id;
}

/** Every output and cover an action in `data` names. */
function referencedTargets(data: unknown, into = new Set<string>()): Set<string> {
  if (Array.isArray(data)) data.forEach((d) => referencedTargets(d, into));
  else if (data && typeof data === 'object') {
    for (const [key, value] of Object.entries(data)) {
      if ((key === 'boneio_output' || key === 'boneio_cover') && typeof value === 'string') into.add(value);
      else referencedTargets(value, into);
    }
  }
  return into;
}

/**
 * Write the waiting entries that `data` (what is about to be saved) uses.
 * Call before saving it; a throw means nothing was written and the save
 * must not go ahead. One already on the controller as it is (written from
 * another editor or tab) is not written again. Returns the entries `data`
 * needed, all on the controller now, and whether the controller reloaded
 * them; null when it needed none.
 */
export async function flushPendingRemoteOutputs(data: unknown): Promise<{ entries: Entry[]; reloaded: boolean } | null> {
  const used = referencedTargets(data);
  const due = pending.filter((e) => used.has(e.id));
  if (due.length === 0) return null;
  const reloaded = await appendSectionEntries('remote_outputs', due);
  changed(pending.filter((e) => !due.includes(e)));
  return { entries: due, reloaded };
}

/** What a refused save says: the validation errors, else the message. */
export function describeSaveError(error: unknown, t: (key: string, params?: Record<string, string>) => string): string {
  if (error instanceof EntryClashError) return t('zigbee.entry_clash', { id: error.id });
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  if (detail && typeof detail === 'object' && Array.isArray((detail as { errors?: unknown }).errors)) {
    return ((detail as { errors: unknown[] }).errors).join('\n');
  }
  if (typeof detail === 'string') return detail;
  return error instanceof Error ? error.message : String(error);
}

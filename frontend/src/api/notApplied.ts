/**
 * What was saved and does not run: the reasons the controller gives for a
 * reload that failed, kept until their section is saved well, they are
 * closed, the session ends or the controller restarts (shown by
 * `NotAppliedNotice`).
 */
import { useSyncExternalStore } from 'react';
import axios from '@/api/axios';
import { apiErrorMessage } from '@/api/errorMessage';
import { ALL_SECTIONS } from '@/components/UISettings/constants/sectionDefinitions';

export interface NotApplied {
  section: string;
  /** The controller's words; empty when it gave none. */
  error: string;
}

/** What adding a device rebuilds. */
export const ADDED_TO = ['remote_devices', 'remote_inputs', 'remote_outputs'];

/** Sections one reload applies together, by one name. */
export const reloadName = (section: string): string =>
  section === 'output_group' ? 'output'
    : ['event', 'binary_sensor', 'local_inputs'].includes(section) ? 'input'
      : section;

const KNOWN = [...ALL_SECTIONS.map((s) => s.name), 'event', 'binary_sensor', 'input', 'irrigation'].join('|');
/** Where one section's reason ends and the next begins: a reason may hold "; " itself. */
const NEXT_SECTION = new RegExp(`; (?=(?:${KNOWN}): )`);

/**
 * What an answer to a save or a reload, or the error of a reload, says is not
 * applied. A save that waits for a restart is the restart notice's.
 */
export function notApplied(asked: string[], answer: unknown): NotApplied[] {
  const body = answer as {
    response?: unknown; restart_required?: boolean; applied?: boolean; status?: unknown;
    not_applied?: NotApplied[]; failed_sections?: NotApplied[];
  } | null | undefined;
  if (!(answer instanceof Error) && !body?.response) {
    if (body?.restart_required) return [];
    if (body?.applied === false) return body.not_applied ?? [];
    return body?.status === 'partial' || body?.status === 'error' ? body.failed_sections ?? [] : [];
  }
  // Silence, or a proxy's own page: nothing the controller said.
  if (!(body?.response as { data?: { detail?: unknown } } | undefined)?.data?.detail) {
    return asked.map((section) => ({ section, error: '' }));
  }
  const text = apiErrorMessage(answer).replace(/^(Reload|Error reloading config): /, '');
  const parts = text.split(NEXT_SECTION).map((part) => part.match(new RegExp(`^(${KNOWN}): ([\\s\\S]*)$`)));
  return parts.every(Boolean)
    ? parts.map((part) => ({ section: part![1], error: part![2] }))
    : asked.map((section) => ({ section, error: text }));
}

/** An item and the sections whose save found it. */
type Item = NotApplied & { by: string[] };

let items: Item[] = [];
const listeners = new Set<() => void>();
const changed = (next: Item[]) => {
  items = next;
  listeners.forEach((listener) => listener());
};

/**
 * A save of `asked` found `failed`: what an earlier save of them found is
 * gone, as each reload tells every failure of its sections again, and so is
 * what the reload put right beside them (`cleared`).
 */
export function recordNotApplied(asked: string[], failed: NotApplied[], cleared: string[] = []): void {
  const names = asked.map(reloadName);
  const told = [...names, ...cleared.map(reloadName), ...failed.map((f) => reloadName(f.section))];
  const kept = items.filter((i) => !told.includes(reloadName(i.section)) && !i.by.every((s) => names.includes(s)));
  if (kept.length === items.length && failed.length === 0) return;
  changed([...kept, ...failed.map((f) => ({ ...f, by: names }))]);
}

/** The notice was closed. */
export const clearNotApplied = (): void => changed([]);

let session = 0;
/** The session ended or the controller restarted: nothing told before holds. */
export function forgetNotApplied(): void {
  session += 1;
  clearNotApplied();
}

/**
 * Call before a request that applies `asked`; give the answer, or the error of
 * a reload, to what it returns. One that comes after the session ended is not
 * recorded.
 */
export function recorder(asked: string[]): (answer: unknown) => NotApplied[] {
  const at = session;
  return (answer) => {
    const failed = notApplied(asked, answer);
    const failure = answer as { response?: { data?: unknown } } | null | undefined;
    const body = failure?.response ? failure.response.data : answer;
    const cleared = (body as { cleared_sections?: string[] } | null | undefined)?.cleared_sections;
    if (at === session) recordNotApplied(asked, failed, cleared);
    return failed;
  };
}

/**
 * As `recorder`, for a change of one input's actions; the answer names its
 * section. When it runs, what an earlier save of the inputs found is gone only
 * if the answer says so.
 */
export function inputRecorder(): (answer: unknown) => NotApplied[] {
  const at = session;
  return (answer) => {
    const body = answer as { applied?: boolean; section?: string; cleared_sections?: string[] } | null;
    const asked = body?.applied === false ? [body.section ?? 'input'] : [];
    const failed = asked.length > 0 ? notApplied(asked, answer) : [];
    if (at === session) recordNotApplied(asked, failed, body?.cleared_sections);
    return failed;
  };
}

export const notAppliedList = (): NotApplied[] => items;

export function useNotApplied(): NotApplied[] {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    notAppliedList,
  );
}

/** Reload `sections`, which are saved already. Never throws: a failure is recorded and returned. */
export async function reloadSections(sections: string[]): Promise<NotApplied[]> {
  const record = recorder(sections);
  try {
    const { data } = await axios.post('/api/config/reload', sections, { timeout: 30_000 });
    return record(data);
  } catch (error) {
    console.warn('Saved, but not applied:', sections, error);
    return record(error);
  }
}

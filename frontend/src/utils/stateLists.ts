/** An entry of one of the panel's live lists: outputs, inputs, covers, ... */
export interface Entry {
  entity_id: string;
  state: object;
}

/**
 * `list` with `message` in place of the entry of its entity, or added at the
 * end; `list` itself when nothing in the state differs, so nothing redraws.
 * Every field counts: a rename or a move to another area changes no state.
 */
export function upsert<T extends Entry>(list: T[], message: T): T[] {
  const index = list.findIndex(e => e.entity_id === message.entity_id);
  if (index < 0) return [...list, message];
  if (JSON.stringify(list[index].state) === JSON.stringify(message.state)) return list;
  const next = [...list];
  next[index] = message;
  return next;
}

/** `list` without the entries not in `seen`; `list` itself when it keeps them all. */
export function keepSeen<T extends Entry>(list: T[], seen: Set<string>): T[] {
  const kept = list.filter(e => seen.has(e.entity_id));
  return kept.length === list.length ? list : kept;
}

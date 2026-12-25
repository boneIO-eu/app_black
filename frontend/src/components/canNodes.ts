/** CAN nodes as /api/can/nodes and /api/can/scan report them. */

export type CanNodeKind = 'unknown' | 'black' | 'edge_input4' | 'foreign';

export interface CanNode {
  node_id: number;
  kind: CanNodeKind | string;
  serial: string;
  fw_version: string | null;
  /** Another Black: "revision" - its CAN does not match this one's; "version" - another boneIO version. */
  mismatch?: 'revision' | 'version' | null;
  nmt_state: string;
  last_heartbeat: number | null;
  online: boolean;
  /** An Edge Input 4 or a slave Black already in remote_devices. */
  configured: boolean;
  /** A slave Black: what it describes having. */
  io?: { inputs: number; outputs: number; covers: number; own_network: boolean };
  device_id: string | null;
  /** Click events of a module that never arrived (gaps in its sequence). */
  lost_events: number;
}

export interface CanHistoryEntry {
  time: number;
  event: 'assigned' | 'no_free_id' | 'foreign_waiting' | 'error' | string;
  serial: string | null;
  node_id: number | null;
}

export interface CanNodesAnswer {
  nodes: CanNode[];
  history: CanHistoryEntry[];
  /** Another CAN master heard in the last minute. */
  other_master?: boolean;
}

/** Fired after something saved the configuration on the server, so the
 *  settings page reloads it instead of saving its stale copy over it. With
 *  `detail` ({@link SavedEntries}) only those entries were added: the page
 *  takes them into that section and keeps its unsaved edits. */
export const CONFIG_SAVED_ELSEWHERE = 'boneio:config-saved-elsewhere';

/** Entries appended to one section on the server. */
export interface SavedEntries {
  section: string;
  entries: Record<string, unknown>[];
}

/** Sections written on the server, to be read again beside what is unsaved. */
export interface SavedSections {
  sections: string[];
}

/**
 * Asked before a save on the server that makes the settings page reload all of
 * it. A listener says no with preventDefault(), or puts its later answer in
 * `detail.answers`.
 */
export const CONFIG_RELOAD_ASK = 'boneio:config-reload-ask';

export interface ReloadAsk {
  answers: Promise<boolean>[];
}

/**
 * Whether a save that reloads the whole settings page may go ahead: the page
 * asks first when it holds unsaved changes, which the reload drops.
 */
export const mayReloadConfig = async (): Promise<boolean> => {
  const answers: Promise<boolean>[] = [];
  if (!window.dispatchEvent(new CustomEvent<ReloadAsk>(CONFIG_RELOAD_ASK, { cancelable: true, detail: { answers } }))) {
    return false;
  }
  return (await Promise.all(answers)).every(Boolean);
};

const KINDS = new Set(['black', 'edge_input4', 'foreign']);

export function kindKey(kind: string): string {
  return `can.kind_${KINDS.has(kind) ? kind : 'unknown'}`;
}

export function historyKey(entry: CanHistoryEntry): string {
  return `can.history_${entry.event}`;
}

/** Edge Input 4 modules and slave Blacks on the bus that are not in remote_devices yet. */
export function modulesToAdd(nodes: CanNode[]): CanNode[] {
  return nodes.filter((n) => (n.kind === 'edge_input4' || n.kind === 'black') && n.serial && !n.configured);
}

/** What "Add" sends for a node found on CAN. */
export function addKind(node: CanNode): 'edge_input4' | 'can_black' {
  return node.kind === 'black' ? 'can_black' : 'edge_input4';
}

/** The short "what it has" of a found node: "4 in", or a slave's "12 in · 8 out · 2 covers". */
export function ioSummary(node: CanNode): string {
  if (node.kind !== 'black') return '4 in';
  if (!node.io) return '';
  return [`${node.io.inputs} in`, `${node.io.outputs} out`, ...(node.io.covers ? [`${node.io.covers} cov`] : [])].join(' · ');
}

/** The inputs of a device on CAN, as remote_inputs names them: 1-4 on an
 * Edge Input 4, the IN number on a slave Black. */
export function canInputOptions(deviceType?: string): Array<{ id: string; name: string }> {
  if (deviceType === 'boneio_black') {
    return Array.from({ length: 64 }, (_, i) => ({ id: String(i + 1), name: `IN_${String(i + 1).padStart(2, '0')}` }));
  }
  return ['1', '2', '3', '4'].map((id) => ({ id, name: `IN${id}` }));
}

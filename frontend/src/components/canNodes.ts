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
  /** An Edge Input 4 already in remote_devices. */
  configured: boolean;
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
 *  settings page reloads it instead of saving its stale copy over it. */
export const CONFIG_SAVED_ELSEWHERE = 'boneio:config-saved-elsewhere';

const KINDS = new Set(['black', 'edge_input4', 'foreign']);

export function kindKey(kind: string): string {
  return `can.kind_${KINDS.has(kind) ? kind : 'unknown'}`;
}

export function historyKey(entry: CanHistoryEntry): string {
  return `can.history_${entry.event}`;
}

/** Edge Input 4 modules on the bus that are not in remote_devices yet. */
export function modulesToAdd(nodes: CanNode[]): CanNode[] {
  return nodes.filter((n) => n.kind === 'edge_input4' && !n.configured);
}

/** The inputs of a device on CAN, as remote_inputs names them: 1-4 on an
 * Edge Input 4, the IN number on a slave Black. */
export function canInputOptions(deviceType?: string): Array<{ id: string; name: string }> {
  if (deviceType === 'boneio_black') {
    return Array.from({ length: 64 }, (_, i) => ({ id: String(i + 1), name: `IN_${String(i + 1).padStart(2, '0')}` }));
  }
  return ['1', '2', '3', '4'].map((id) => ({ id, name: `IN${id}` }));
}

import { describe, expect, it } from 'vitest';
import { historyKey, kindKey, modulesToAdd, type CanNode } from './canNodes';

const node = (over: Partial<CanNode>): CanNode => ({
  node_id: 3,
  kind: 'edge_input4',
  serial: 'a83c6b64',
  fw_version: '0.1',
  nmt_state: 'OPERATIONAL',
  last_heartbeat: 0,
  online: true,
  configured: false,
  device_id: null,
  lost_events: 0,
  ...over,
});

describe('canNodes', () => {
  it('names each kind', () => {
    expect(kindKey('black')).toBe('can.kind_black');
    expect(kindKey('edge_input4')).toBe('can.kind_edge_input4');
    expect(kindKey('foreign')).toBe('can.kind_foreign');
    expect(kindKey('whatever')).toBe('can.kind_unknown');
  });

  it('names each history event', () => {
    expect(historyKey({ time: 0, event: 'assigned', serial: 'a83c6b64', node_id: 2 })).toBe('can.history_assigned');
    expect(historyKey({ time: 0, event: 'no_free_id', serial: 'a83c6b64', node_id: null })).toBe('can.history_no_free_id');
    expect(historyKey({ time: 0, event: 'foreign_waiting', serial: null, node_id: null })).toBe('can.history_foreign_waiting');
    expect(historyKey({ time: 0, event: 'error', serial: 'x', node_id: 2 })).toBe('can.history_error');
  });

  it('offers only modules not configured yet', () => {
    const nodes = [
      node({ node_id: 2 }),
      node({ node_id: 3, configured: true, device_id: 'ein4_x' }),
      node({ node_id: 7, kind: 'black', serial: '' }),
    ];
    expect(modulesToAdd(nodes).map((n) => n.node_id)).toEqual([2]);
  });
});

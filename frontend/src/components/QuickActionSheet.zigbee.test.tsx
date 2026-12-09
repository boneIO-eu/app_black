// @vitest-environment jsdom
/**
 * An action on a Zigbee entity picked with no entry: saving it writes
 * remote_outputs first and the action after; a refused write saves no action.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

const calls: string[] = [];
const put = vi.fn();
const post = vi.fn();

vi.mock('@/api/axios', () => ({
  default: {
    get: vi.fn(async () => ({ data: {} })),
    put: (...args: unknown[]) => put(...args),
    post: (...args: unknown[]) => post(...args),
  },
}));
vi.mock('@/api/configCache', () => ({
  fetchConfig: vi.fn(async () => ({ config: { remote_outputs: [] } })),
  invalidateConfigCache: vi.fn(),
}));
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('@/hooks/useActionEditorData', () => ({
  useActionEditorData: () => ({ data: {}, loading: false }),
}));
// The editor itself is covered elsewhere: here it has picked the plug.
vi.mock('@/components/InputActionEditor', () => ({
  default: ({ onChange }: { onChange: (a: Record<string, unknown>) => void }) => (
    <button type="button" onClick={() => onChange({ action: 'output', boneio_output: 'plug_state', action_output: 'ON' })}>
      pick
    </button>
  ),
}));

import QuickActionSheet from './QuickActionSheet';
import { clearPendingRemoteOutputs, pickZigbeeTarget } from './UISettings/helpers/pendingRemoteOutputs';

const plug = {
  ieee: '0xa', friendly_name: 'Plug', available: true,
  entities: [{ key: '0xa/state', kind: 'switch', property: 'state', label: 'State', controllable: true, diagnostic: false }],
} as never as Parameters<typeof pickZigbeeTarget>[0]['device'];

const inputEvent = {
  entity_id: 'btn', state: { name: 'Button', type: 'input', area: null },
} as never;

async function saveOnce() {
  render(<QuickActionSheet open onOpenChange={vi.fn()} inputEvent={inputEvent} />);
  fireEvent.click(screen.getByText('pick'));
  fireEvent.click(screen.getByText('quick_action.save'));
}

describe('QuickActionSheet on a picked Zigbee entity', () => {
  beforeEach(() => {
    calls.length = 0;
    clearPendingRemoteOutputs();
    pickZigbeeTarget({ bridgeId: 'zigbee', device: plug, entity: plug.entities[0] }, []);
    put.mockReset().mockImplementation(async (url: string) => { calls.push(`PUT ${url}`); return { status: 200, data: {} }; });
    post.mockReset().mockImplementation(async (url: string) => {
      calls.push(`POST ${url}`);
      return { status: 200, data: url.endsWith('/append') ? { written: true, reloaded: true } : {} };
    });
  });
  afterEach(() => cleanup());

  it('writes remote_outputs, then the action', async () => {
    await saveOnce();
    await waitFor(() => expect(calls).toContain('POST /api/config/quick-action'));
    expect(calls).toEqual(['POST /api/config/remote_outputs/append', 'POST /api/config/quick-action']);
    expect(post.mock.calls[1][1]).toEqual(expect.objectContaining({
      action_def: expect.objectContaining({ boneio_output: 'plug_state' }),
    }));
  });

  it('saves no action when remote_outputs is refused', async () => {
    post.mockRejectedValueOnce(new Error('refused'));
    await saveOnce();
    await waitFor(() => expect(post).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 20));
    expect(calls).not.toContain('POST /api/config/quick-action');
  });
});

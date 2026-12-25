// @vitest-environment jsdom
/** A new remote output that is written and not loaded keeps the sheet open, with the reason. */
import { afterEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/api/axios', () => ({ default: { post: vi.fn(() => Promise.resolve({ data: {} })), get: vi.fn() } }));
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('@/hooks/useActionEditorData', () => ({ useActionEditorData: () => ({ data: {}, loading: false }) }));
vi.mock('@/components/InputActionEditor', () => ({ default: () => null }));
vi.mock('@/components/UISettings/ActionFields', () => ({ validateAction: () => null }));
vi.mock('@/components/UISettings/helpers/actionSummary', () => ({ actionIsIncomplete: () => false }));
vi.mock('@/components/UISettings/helpers/pendingRemoteOutputs', async () => {
  const { recordNotApplied } = await import('@/api/notApplied');
  return {
    describeSaveError: () => '',
    flushPendingRemoteOutputs: vi.fn(async () => {
      recordNotApplied(['remote_outputs'], [{ section: 'remote_outputs', error: "output 'x': no bridge" }]);
      return { entries: [], reloaded: false };
    }),
  };
});

import QuickActionSheet from './QuickActionSheet';
import type { InputEvent } from '@/hooks/useWebSocket';

afterEach(() => { cleanup(); vi.useRealTimers(); });

it('stays open and shows the reason', async () => {
  vi.useFakeTimers();
  const onOpenChange = vi.fn();
  const inputEvent = { entity_id: 'in_01', state: { name: 'Hall', type: 'input' } } as unknown as InputEvent;
  render(<QuickActionSheet open onOpenChange={onOpenChange} inputEvent={inputEvent} />);
  fireEvent.click(screen.getByText('quick_action.save'));
  await act(() => vi.advanceTimersByTimeAsync(3000));
  expect(onOpenChange).not.toHaveBeenCalled();
  expect(screen.getByRole('alert').textContent).toContain("output 'x': no bridge");
});

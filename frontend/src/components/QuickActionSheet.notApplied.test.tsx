// @vitest-environment jsdom
/** A new remote output that is written and not loaded keeps the sheet open, with the reason. */
import { afterEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/api/axios', () => ({ default: { post: vi.fn(() => Promise.resolve({ data: {} })), get: vi.fn(() => Promise.resolve({ data: {} })) } }));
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

import axios from '@/api/axios';
import { clearNotApplied, notAppliedList, recordNotApplied } from '@/api/notApplied';
import { flushPendingRemoteOutputs } from '@/components/UISettings/helpers/pendingRemoteOutputs';
import QuickActionSheet from './QuickActionSheet';
import type { InputEvent } from '@/hooks/useWebSocket';

afterEach(() => { cleanup(); clearNotApplied(); vi.useRealTimers(); });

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

it.each([
  [{ status: 'ok', applied: false, not_applied: [{ section: 'event', error: "input 'btn': it is not running" }] }, false],
  [{ status: 'ok', applied: true }, true],
])('an action that is stored and does not run keeps it open too: %j', async (data, closes) => {
  vi.useFakeTimers();
  // What an earlier save of the inputs found is not put right by one action that runs.
  recordNotApplied(['input'], [{ section: 'input', error: "event 'other': no pin" }]);
  vi.mocked(flushPendingRemoteOutputs).mockResolvedValueOnce(undefined as never);
  vi.mocked(axios.post).mockResolvedValueOnce({ data });
  const onOpenChange = vi.fn();
  const inputEvent = { entity_id: 'in_01', state: { name: 'Hall', type: 'input' } } as unknown as InputEvent;
  render(<QuickActionSheet open onOpenChange={onOpenChange} inputEvent={inputEvent} />);
  fireEvent.click(screen.getByText('quick_action.save'));
  await act(() => vi.advanceTimersByTimeAsync(3000));
  expect(onOpenChange).toHaveBeenCalledTimes(closes ? 1 : 0);
  expect(notAppliedList().map((item) => item.error)).toEqual([closes ? "event 'other': no pin" : "input 'btn': it is not running"]);
});

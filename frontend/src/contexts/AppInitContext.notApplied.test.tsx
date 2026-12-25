// @vitest-environment jsdom
/** What was told before a restart of the controller is not shown after it; a lost network changes nothing. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { act, cleanup, render } from '@testing-library/react';

/** `boot` null: no answer. */
const net = vi.hoisted(() => ({ boot: 'a' as string | null | undefined, reload: null as null | ((data: unknown) => void) }));
vi.mock('@/api/axios', () => ({
  default: {
    get: vi.fn(async () => {
      if (net.boot === null) throw new Error('no answer');
      return { data: { version: '1', boot_id: net.boot } };
    }),
    post: vi.fn(() => new Promise((resolve) => { net.reload = (data) => resolve({ data }); })),
  },
}));
vi.mock('@/api/configCache', () => ({ prefetchConfig: vi.fn() }));

import { forgetNotApplied, notAppliedList, recordNotApplied, reloadSections } from '@/api/notApplied';
import { AppInitProvider } from './AppInitContext';

const OLD = { section: 'output', error: 'old' };
const told = () => notAppliedList().map(({ section, error }) => ({ section, error }));
/** Past the next check, with its retries. */
const check = () => act(() => vi.advanceTimersByTimeAsync(33_000));

beforeEach(async () => {
  vi.useFakeTimers();
  net.boot = 'a';
  render(<AppInitProvider><span /></AppInitProvider>);
  await act(() => vi.advanceTimersByTimeAsync(0));
  recordNotApplied(['output'], [OLD]);
});
afterEach(() => { cleanup(); vi.useRealTimers(); forgetNotApplied(); });

it('keeps what does not work when only the network was gone', async () => {
  net.boot = null;
  await check();
  net.boot = 'a';
  await check();
  expect(told()).toEqual([OLD]);
});

it('forgets it once the controller restarted, however short that took', async () => {
  net.boot = 'b';
  await check();
  expect(told()).toEqual([]);
});

it('keeps it with firmware that does not tell one start from another', async () => {
  net.boot = undefined;
  await check();
  net.boot = 'a';
  await check();
  expect(told()).toEqual([OLD]);
});

it('records the answer to a reload that ran while the network was gone', async () => {
  const reload = reloadSections(['cover']);
  net.boot = null;
  await check();
  net.boot = 'a';
  await check();
  const gone = { section: 'cover', error: 'relay not found' };
  net.reload!({ status: 'partial', failed_sections: [gone] });
  await reload;
  expect(told()).toEqual([OLD, gone]);
});

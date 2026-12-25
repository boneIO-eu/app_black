// @vitest-environment jsdom
/** What was told before the controller went away is not shown when it is back. */
import { afterEach, expect, it, vi } from 'vitest';
import { act, cleanup, render } from '@testing-library/react';

vi.mock('@/api/axios', () => ({ default: { get: vi.fn(() => Promise.reject(new Error('no answer'))) } }));

import { notAppliedList, recordNotApplied } from '@/api/notApplied';
import { AppInitProvider } from './AppInitContext';

afterEach(() => { cleanup(); vi.useRealTimers(); });

it('forgets what did not work once the controller does not answer', async () => {
  vi.useFakeTimers();
  recordNotApplied(['output'], [{ section: 'output', error: 'old' }]);
  render(<AppInitProvider><span /></AppInitProvider>);
  await act(() => vi.advanceTimersByTimeAsync(2500));
  expect(notAppliedList()).toEqual([]);
});

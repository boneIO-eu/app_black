// @vitest-environment jsdom
/**
 * Who is signed in, asked again while the controller restarts: an unanswered
 * /api/account/me must not leave an administrator's pages waiting for a role
 * forever. A 401 is not asked again.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, render, screen } from '@testing-library/react';
import { AuthProvider, useAuth } from './useAuth';
import { notAppliedList, recordNotApplied } from '@/api/notApplied';

const get = vi.fn();

vi.mock('@/api/axios', () => ({
  default: { get: (...args: unknown[]) => get(...args), post: vi.fn() },
  UNAUTHORIZED_EVENT: 'unauthorized',
}));
vi.mock('./useWebSocket', () => ({ closeWebSocket: vi.fn() }));
// One object, as the real context keeps it between renders.
const init = vi.hoisted(() => ({ data: { auth_required: true }, isLoading: false, refetch: () => {} }));
vi.mock('@/contexts/AppInitContext', () => ({ useAppInit: () => init }));

function Role() {
  const { role } = useAuth();
  return <span>{role ?? 'unknown'}</span>;
}

beforeEach(() => {
  vi.useFakeTimers();
  localStorage.setItem('token', 't');
  get.mockReset();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  localStorage.clear();
});

describe('AuthProvider', () => {
  it('asks who is signed in again until the restarted controller answers', async () => {
    get
      .mockRejectedValueOnce(new Error('timeout of 5000ms exceeded'))
      .mockRejectedValueOnce({ response: { status: 503 } })
      .mockResolvedValueOnce({ data: { username: 'boneio', role: 'admin' } });
    render(<AuthProvider><Role /></AuthProvider>);
    await act(async () => {});
    expect(screen.getByText('unknown')).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(screen.getByText('admin')).toBeTruthy();
    expect(get).toHaveBeenCalledTimes(3);
  });

  it('does not ask again after a 401', async () => {
    get.mockRejectedValue({ response: { status: 401 } });
    render(<AuthProvider><Role /></AuthProvider>);
    await act(async () => {});
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
    expect(get).toHaveBeenCalledTimes(1);
  });
});

it('forgets what an administrator was told when the session ends', async () => {
  get.mockResolvedValue({ data: { username: 'boneio', role: 'admin' } });
  let logout!: () => void;
  function Out() {
    logout = useAuth().logout;
    return null;
  }
  render(<AuthProvider><Out /></AuthProvider>);
  await act(async () => {});
  for (const end of [() => logout(), () => window.dispatchEvent(new CustomEvent('unauthorized'))]) {
    recordNotApplied(['output'], [{ section: 'output', error: 'whole reason' }]);
    act(() => { end(); });
    expect(notAppliedList()).toEqual([]);
  }
});

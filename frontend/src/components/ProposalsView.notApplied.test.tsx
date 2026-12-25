// @vitest-environment jsdom
/** An approved proposal that is stored but not applied says so. */
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

const net = vi.hoisted(() => ({ proposals: [] as unknown[], answer: {} as Record<string, unknown> }));
vi.mock('@/api/axios', () => ({
  default: {
    get: vi.fn(() => Promise.resolve({ data: { proposals: net.proposals } })),
    post: vi.fn(() => { net.proposals = []; return Promise.resolve({ data: net.answer }); }),
  },
}));
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key, language: 'en' }) }));
vi.mock('@/hooks/useAuth', () => ({ useAuth: () => ({ isAdmin: true }) }));

import { clearNotApplied } from '@/api/notApplied';
import NotAppliedNotice from './NotAppliedNotice';
import ProposalsView from './ProposalsView';

const proposal = { id: 'p1', section: 'output', rationale: '', author: 'pawel', created_at: '2026-01-01T00:00:00Z', diff: '', stale: false, restart_required: false };
const onRestartRequired = vi.fn();

async function approve(answer: Record<string, unknown>) {
  clearNotApplied();
  net.proposals = [proposal];
  net.answer = answer;
  render(<><NotAppliedNotice /><ProposalsView onRestartRequired={onRestartRequired} /></>);
  fireEvent.click(await screen.findByText('proposals.approve'));
  await waitFor(() => expect(screen.queryByText('proposals.approve')).toBeNull());
}
afterEach(() => { cleanup(); vi.clearAllMocks(); });

const failed = { applied: false, not_applied: [{ section: 'output', error: "output 'a': no expander" }] };

it('says why, without calling it done', async () => {
  await approve(failed);
  expect(screen.getByRole('alert').textContent).toContain("output 'a': no expander");
  expect(screen.queryByText('proposals.approved')).toBeNull();
});

it('leaves a restart to the restart notice', async () => {
  await approve({ ...failed, restart_required: true });
  expect(screen.queryByRole('alert')).toBeNull();
  expect(onRestartRequired).toHaveBeenCalled();
});

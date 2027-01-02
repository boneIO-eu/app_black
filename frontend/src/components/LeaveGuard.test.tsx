// @vitest-environment jsdom
/** Unsaved settings are not lost without a question: by a link, by Back, or by closing the tab. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { createMemoryRouter, RouterProvider, Routes, Route } from 'react-router-dom';
import { setUnsaved } from '@/utils/unsavedChanges';
import LeaveGuard from './LeaveGuard';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

let router: ReturnType<typeof createMemoryRouter>;
const at = () => router.state.location.pathname;
const go = (to: string | -1) => act(async () => { await router.navigate(to as string); });
const question = () => screen.queryByText('settings.leave_unsaved_title');
const closesTab = () => !window.dispatchEvent(new Event('beforeunload', { cancelable: true }));

beforeEach(() => {
  const Root = () => <><Routes><Route path="*" element={null} /></Routes><LeaveGuard /></>;
  router = createMemoryRouter([{ path: '*', Component: Root }], { initialEntries: ['/sensors', '/settings/mqtt'], initialIndex: 1 });
  render(<RouterProvider router={router} />);
});
afterEach(() => {
  cleanup();
  setUnsaved({ settings: false, page: false });
});

it('asks nothing while all is saved', async () => {
  expect(closesTab()).toBe(false);
  await go('/');
  expect(at()).toBe('/');
});

it.each([['/', '/'], [-1, '/sensors']] as const)('asks before unsaved settings are left by %s', async (to, where) => {
  setUnsaved({ settings: true, page: false });
  expect(closesTab()).toBe(true);
  await go(to as string);
  expect(question()).toBeTruthy();
  expect(at()).toBe('/settings/mqtt');
  await act(async () => { fireEvent.click(screen.getByText('common.cancel')); });
  expect(question()).toBeNull();
  expect(at()).toBe('/settings/mqtt');

  await go(to as string);
  await act(async () => { fireEvent.click(screen.getByText('settings.leave_unsaved_confirm')); });
  expect(at()).toBe(where);
});

it('lets go from section to section, which keep their edits, but not from a page that does not', async () => {
  setUnsaved({ settings: true, page: false });
  await go('/settings/web');
  expect(at()).toBe('/settings/web');
  setUnsaved({ settings: false, page: true });
  await go('/settings/mqtt');
  expect(question()).toBeTruthy();
  expect(at()).toBe('/settings/web');
});

// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import ErrorBoundary from './ErrorBoundary';
import Layout from './Layout';

vi.mock('./Navigation', () => ({
  default: () => <nav><Link to="/good">good</Link><Link to="/good/2">second</Link></nav>,
  BottomNav: () => null,
}));
vi.mock('./StartupBanner', () => ({ default: () => null }));
vi.mock('./ControllerAlarmBanner', () => ({ default: () => null }));
vi.mock('./MigrationBanner', () => ({ default: () => null }));
vi.mock('./AnonymousAccessBanner', () => ({ default: () => null }));
vi.mock('./NotAppliedNotice', () => ({ default: () => null }));

function Broken(): never {
  throw new TypeError('cannot read outputs');
}
function Good() {
  return <input aria-label="typed" />;
}

beforeEach(() => {
  // React prints what a boundary has caught.
  vi.spyOn(console, 'error').mockImplementation(() => {});
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  document.documentElement.lang = 'en';
});

const pages = () => render(
  <MemoryRouter initialEntries={['/broken']}>
    <Routes>
      <Route path="/broken" element={<Layout><Broken /></Layout>} />
      <Route path="/good/:n?" element={<Layout><Good /></Layout>} />
    </Routes>
  </MemoryRouter>,
);

it('says what broke in a page and leaves the navigation working', async () => {
  pages();
  const alert = screen.getByRole('alert');
  expect(alert.textContent).toContain('TypeError: cannot read outputs');
  expect(screen.getByRole('button', { name: 'Reload' })).toBeTruthy();
  await userEvent.click(screen.getByText('good'));
  expect(screen.queryByRole('alert')).toBeNull();
  // Another page of the same view keeps what was typed.
  await userEvent.type(screen.getByLabelText('typed'), 'kept');
  await userEvent.click(screen.getByText('second'));
  expect((screen.getByLabelText('typed') as HTMLInputElement).value).toBe('kept');
});

it('catches the whole app, without translations, in Polish too', () => {
  document.documentElement.lang = 'pl';
  render(<ErrorBoundary><Broken /></ErrorBoundary>);
  expect(screen.getByRole('alert').textContent).toContain('Panel zatrzymał błąd');
  expect(screen.getByRole('button', { name: 'Odśwież' })).toBeTruthy();
});

// @vitest-environment jsdom
/**
 * What the live lists show while the controller reloads its configuration. It
 * tells the start and the end of a reload; the states it sends then are what
 * decides which cards stay.
 */
import { act, cleanup, render, screen } from '@testing-library/react';
import { useContext, type ReactNode } from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { forgetConfig } from './api/configCache';
import App from './App';
import ErrorBoundary from './components/ErrorBoundary';
import { WebSocketContext } from './contexts/WebSocketContext';

const { socket, passThrough } = vi.hoisted(() => ({
  socket: { send: (_message: unknown) => {}, connected: (_yes: boolean) => {}, refetch: vi.fn(async () => {}) },
  passThrough: ({ children }: { children: ReactNode }) => children,
}));
vi.mock('./hooks/useWebSocket', async (importOriginal) => {
  const addMessageListener = (listener: (message: unknown) => void) => { socket.send = listener; return () => {}; };
  const addConnectionStateListener = (listener: (yes: boolean) => void) => { socket.connected = listener; return () => {}; };
  return {
    ...(await importOriginal<typeof import('./hooks/useWebSocket')>()),
    requestStateResync: vi.fn(),
    useWebSocket: () => ({ error: null, addMessageListener, addConnectionStateListener }),
  };
});
vi.mock('./api/configCache', () => ({ forgetConfig: vi.fn() }));
vi.mock('./hooks/useAuth', () => ({
  AuthProvider: passThrough,
  useAuth: () => ({ isAuthenticated: true, isAuthRequired: true, isLoading: false, role: 'admin', isAdmin: true }),
}));
vi.mock('./contexts/AppInitContext', () => ({
  AppInitProvider: passThrough,
  useAppInit: () => ({ isApiAvailable: true, panelState: 'ok', isLoading: false, needsOnboarding: false, refetch: socket.refetch }),
}));
vi.mock('./contexts/ConfigContext', () => ({ ConfigProvider: passThrough }));
vi.mock('./contexts/TranslationContext', () => ({ TranslationProvider: passThrough }));
vi.mock('./components/LeaveGuard', () => ({ default: () => null }));
vi.mock('./components/Layout', () => ({ default: passThrough }));
vi.mock('./components/SecurityUpdatePrompt', () => ({ default: () => null }));
vi.mock('./components/UpdateFailedNotice', () => ({ default: () => null }));
vi.mock('./components/ReauthDialog', () => ({ default: () => null }));
vi.mock('./components/OutputsView', () => ({
  default: () => useContext(WebSocketContext)?.outputs.some((o) => o.entity_id === 'broken') ? fail() : (
    <>
      <p data-testid="shown">{useContext(WebSocketContext)?.outputs.map((o) => o.entity_id).join(' ')}</p>
      <p data-testid="alarms">{useContext(WebSocketContext)?.alarms.map((a) => a.id).join(' ')}</p>
    </>
  ),
}));
// The other pages are only fetched ahead of time.
window.requestIdleCallback = (() => 0) as unknown as typeof window.requestIdleCallback;
window.cancelIdleCallback = () => {};

function fail(): never {
  throw new Error('a page that cannot be drawn');
}

const send = (...messages: object[]) => act(() => { for (const message of messages) socket.send(message); });
const output = (id: string) => ({ event_type: 'output', entity_id: id, state: { id, state: 'ON' } });
const reload = (done: boolean) => ({ event_type: 'config_reload', sections: ['output'], done });
const sent = { event_type: 'states_sent' };
const shown = () => screen.getByTestId('shown').textContent;

beforeEach(async () => {
  render(<App />);
  await screen.findByTestId('shown');
  await send(output('hall'), output('attic'));
  expect(shown()).toBe('hall attic');
});
afterEach(cleanup);

it('drops what did not come back once the reload is done', async () => {
  await send(reload(false), output('attic'), reload(true));
  expect(shown()).toBe('hall attic');
  await send(output('hall'), sent);
  expect(shown()).toBe('hall');
});

it('keeps every card when all states are asked for in the middle of a reload', async () => {
  await send(reload(false), output('hall'), sent);
  expect(shown()).toBe('hall attic');
  await send(reload(true), output('hall'), output('attic'), sent);
  expect(shown()).toBe('hall attic');
});

it('leaves nothing of the old configuration for a settings page opened later', async () => {
  // Kept for five minutes after a visit; a form filled from it would save the old section back.
  vi.mocked(forgetConfig).mockClear();
  await send(output('hall'));
  expect(forgetConfig).not.toHaveBeenCalled();
  await send(reload(false));
  expect(forgetConfig).toHaveBeenCalledTimes(1);
});

it('asks whether the controller restarted when the connection comes back, not when it is first made', async () => {
  await act(() => socket.connected(true));
  expect(socket.refetch).not.toHaveBeenCalled();
  await act(() => { socket.connected(false); socket.connected(true); });
  expect(socket.refetch).toHaveBeenCalledTimes(1);
});

it('takes the alarms of the controller as they are sent, also that there are none', async () => {
  const alarms = (...ids: string[]) => ({ event_type: 'controller_alarms', alarms: ids.map((id) => ({ id })) });
  await send(alarms('supply_alert', 'overheat_alert'));
  expect(screen.getByTestId('alarms').textContent).toBe('supply_alert overheat_alert');
  await send(alarms());
  expect(screen.getByTestId('alarms').textContent).toBe('');
});

it('leads an address it does not know to the first page', async () => {
  cleanup();
  render(<App />);
  // The router lives as long as the page does: it hears of an address as of Back.
  window.history.pushState({}, '', '/outputs');
  act(() => { window.dispatchEvent(new PopStateEvent('popstate')); });
  expect(await screen.findByTestId('shown')).toBeTruthy();
  expect(window.location.pathname).toBe('/');
});

it("shows the panel's own error page when one cannot be drawn, not the router's", async () => {
  cleanup();
  const quiet = vi.spyOn(console, 'error').mockImplementation(() => {});
  render(<ErrorBoundary><App /></ErrorBoundary>);
  await screen.findByTestId('shown');
  await send(output('broken'));
  expect(document.querySelector('button.btn-primary')).toBeTruthy();
  expect(screen.queryByText(/Unexpected Application Error/)).toBeNull();
  quiet.mockRestore();
});

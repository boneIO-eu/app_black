import { createBrowserRouter, RouterProvider, Routes, Route, Navigate, useRouteError } from 'react-router-dom';
import { useEffect, useRef, useState, lazy, Suspense, type Dispatch, type SetStateAction } from 'react';
import { getRouterBasename } from './api/basePath';

// Lazy-load all route-level components for code splitting.
// Only Layout, auth, and context providers are eagerly loaded since they're
// needed on every page. Everything else loads on-demand when the route is visited.
const lazyImports = {
  DiagnosticsView: () => import('./components/DiagnosticsView'),
  OutputsView: () => import('./components/OutputsView'),
  InputsView: () => import('./components/InputsView'),
  SensorView: () => import('./components/SensorView'),
  ModbusView: () => import('./components/ModbusView'),
  HelpView: () => import('./components/HelpView'),
  UISettings: () => import('./components/UISettings/UISettings'),
  NodeRedView: () => import('./components/NodeRedView'),
  TemplatesView: () => import('./components/TemplatesView'),
} as const;

const DiagnosticsView = lazy(lazyImports.DiagnosticsView);
const OutputsView = lazy(lazyImports.OutputsView);
const InputsView = lazy(lazyImports.InputsView);
const SensorView = lazy(lazyImports.SensorView);
const ModbusView = lazy(lazyImports.ModbusView);
const HelpView = lazy(lazyImports.HelpView);
const UISettings = lazy(lazyImports.UISettings);
const NodeRedView = lazy(lazyImports.NodeRedView);
const TemplatesView = lazy(lazyImports.TemplatesView);

/**
 * Prefetch all lazy route chunks in the background after initial render.
 * Uses requestIdleCallback (with setTimeout fallback) to avoid blocking
 * the main thread. ConfigEditor/Monaco is excluded since it's 4MB and
 * only needed when user explicitly visits the YAML editor.
 */
function prefetchRouteChunks() {
  const schedule = window.requestIdleCallback || ((cb: () => void) => setTimeout(cb, 100));
  // Prefetch everything except ConfigEditor (Monaco is too large)
  const toPrefetch = [
    lazyImports.OutputsView,
    lazyImports.InputsView,
    lazyImports.SensorView,
    lazyImports.ModbusView,
    lazyImports.UISettings,
    lazyImports.DiagnosticsView,
    lazyImports.TemplatesView,
    lazyImports.HelpView,
    lazyImports.NodeRedView,
  ];
  // Stagger imports so they don't all fire at once
  toPrefetch.forEach((importFn, i) => {
    schedule(() => {
      importFn().catch(() => {/* ignore prefetch errors */});
    }, { timeout: 1000 + i * 200 });
  });
}

import LoginView from './components/LoginView';
import OnboardingWizard from './components/OnboardingWizard';
import SecurityUpdatePrompt from './components/SecurityUpdatePrompt';
import Layout from './components/Layout';
import { useWebSocket, requestStateResync, StateUpdate, InputEvent, OutputEvent, SensorEvent, CoverEvent, ModbusDeviceEvent, GroupEvent, ControllerAlarm, isOutputEvent, isGroupEvent, isConfigReloadEvent } from './hooks/useWebSocket';
import { AuthProvider, useAuth } from './hooks/useAuth';
import { useTranslation } from './hooks/useTranslation';
import { NoticeCallout, SettingsPage } from './components/UISettings/ui';
import { AppInitProvider, useAppInit } from './contexts/AppInitContext';
import NotAvailable from './components/NotAvailable';
import UpdateFailedNotice from './components/UpdateFailedNotice';
import ReauthDialog from './components/ReauthDialog';
import LeaveGuard from './components/LeaveGuard';
import { ConfigProvider } from './contexts/ConfigContext';
import { forgetConfig } from './api/configCache';
import { WebSocketContext } from './contexts/WebSocketContext';
import { TranslationProvider } from './contexts/TranslationContext';
import { appendModbusHistoryPointToStorage, clearModbusHistoryStorage } from './hooks/useModbusHistory';
import { recordFromStateUpdate } from './utils/entityHistory';
import { readProvisioningHint } from '@/utils/provisioning';
import { keepSeen, upsert, type Entry } from '@/utils/stateLists';

// Each live list, by the event type that fills it, and the config sections
// whose reload can change it.
const RELOADED: [string, string[]][] = [
  ['output', ['output', 'output_group']],
  ['group', ['output', 'output_group']],
  ['cover', ['cover', 'cover_group']],
  ['input', ['input', 'event', 'binary_sensor', 'remote_devices']],
  ['modbus_device', ['modbus_devices']],
  ['sensor', ['modbus_devices', 'sensor', 'virtual_energy_sensor']],
];

/**
 * Gate for an authenticated route, optionally an administrator-only one.
 *
 * `adminOnly` exists because hiding a navigation entry is not the same as
 * closing a route. The Settings entry has always been hidden from a viewer,
 * but the route stayed reachable — by a bookmark, by the /config and /system
 * redirects that land on a settings section, and by the "edit in settings"
 * shortcut behind a long press on an output, an input, a template, a Modbus
 * device or an irrigation controller. Six call sites, and a seventh whenever
 * somebody adds one; the durable place to decide is here.
 *
 * Every write behind Settings is refused by the auth middleware regardless, so
 * this is not what keeps a viewer from changing the configuration. It keeps
 * them from being handed a workspace whose every save fails.
 */
function ProtectedRoute({
  children,
  adminOnly = false,
}: {
  children: React.ReactNode;
  adminOnly?: boolean;
}) {
  const { isAuthenticated, isLoading: authLoading, isAuthRequired, isAdmin, role } = useAuth();
  const { isApiAvailable, isLoading: initLoading, needsOnboarding, panelState } = useAppInit();

  // Read once per mount: the value cannot change while this render tree lives,
  // and touching localStorage on every render would be pure waste.
  const [showShellWhileLoading] = useState(() =>
    readProvisioningHint(window.localStorage, window.__BONEIO_BASE_PATH__),
  );

  // API confirmed unavailable after retries, or a panel the service worker
  // kept from before an update: say so instead of rendering it.
  //
  // Not over the first-run wizard. Its PWA step recreates Caddy, which with
  // web.expose: proxy is the only way in, so the API is expected to vanish
  // for half a minute — and swapping the wizard out for this screen unmounted
  // it, so it came back at its welcome step with everything it knew gone.
  // The wizard waits that window out itself.
  if ((!isApiAvailable && !initLoading && !needsOnboarding) || panelState === 'stale_panel') {
    return <NotAvailable />
  }

  // Still loading init data or auth — show a spinner.
  //
  // Inside the layout shell only for a device this browser has seen
  // provisioned: the navigation is what the user is waiting for, so drawing it
  // straight away reads as speed. On a device that may still need onboarding
  // the same shell reads as the app flashing up and being snatched away, so
  // that case gets a bare spinner on the wizard's own background instead.
  if (initLoading || authLoading) {
    const spinner = <span className="loading loading-spinner loading-lg text-primary"></span>;

    if (!showShellWhileLoading) {
      return (
        <div className="min-h-screen flex items-center justify-center bg-base-100">{spinner}</div>
      );
    }

    return (
      <Layout>
        <div className="flex items-center justify-center h-full min-h-[60vh]">{spinner}</div>
      </Layout>
    );
  }
  
  // A device with no administrator yet gets the first-run wizard instead of a
  // login form — there is nothing to log in to, and leaving it unprovisioned
  // means POST /api/onboarding/admin stays open to whoever reaches it first.
  //
  // needsOnboarding is latched by AppInitProvider rather than read straight
  // off /api/init: the raw flag clears the moment the wizard creates the
  // account, which would unmount the wizard part-way through.
  if (needsOnboarding) {
    return <OnboardingWizard />
  }

  if (!isAuthenticated && isAuthRequired) {
    return <LoginView />
  }

  if (adminOnly && isAuthRequired) {
    // isLoading goes false as soon as the token is accepted, but the role
    // arrives one request later — AuthProvider fires /api/account/me without
    // awaiting it. So "not an admin" and "not known yet" look identical from
    // isAdmin alone, and an administrator would be told they are not one for
    // as long as that round trip takes. On a controller over the network that
    // is long enough to read.
    if (role === null) {
      return (
        <Layout>
          <div className="flex items-center justify-center h-full min-h-[60vh]">
            <span className="loading loading-spinner loading-lg text-primary"></span>
          </div>
        </Layout>
      );
    }
    if (!isAdmin) {
      return (
        <Layout>
          <AdminOnlyNotice />
        </Layout>
      );
    }
  }
  // When auth is not required at all the middleware enforces no roles either,
  // so there is nobody to refuse.

  return <>{children}</>;
}

/** Says why a page is empty, rather than drawing one that cannot work. */
function AdminOnlyNotice() {
  const { t } = useTranslation();
  return (
    <div className="settings-scope stg-canvas h-full overflow-y-auto p-4 sm:p-6 lg:p-8">
      <SettingsPage width="wide">
        <NoticeCallout variant="warning" message={t('settings.admin_only')} />
      </SettingsPage>
    </div>
  );
}

function AppContent() {
  const [outputs, setOutputs] = useState<OutputEvent[]>([]);
  const [inputs, setInputs] = useState<InputEvent[]>([]);
  const [sensors, setSensors] = useState<SensorEvent[]>([]);
  const [modbus_devices, setModbusDevices] = useState<ModbusDeviceEvent[]>([]);
  const [covers, setCovers] = useState<CoverEvent[]>([]);
  const [groups, setGroups] = useState<GroupEvent[]>([]);
  const [alarms, setAlarms] = useState<ControllerAlarm[]>([]);
  const { isAuthenticated, isAuthRequired } = useAuth();
  const { isApiAvailable, panelState, refetch } = useAppInit();
  const { error, addMessageListener, addConnectionStateListener } = useWebSocket();

  // Select all text in number inputs on focus for better mobile UX.
  // Without this, tapping a number input on mobile places the cursor at the end,
  // forcing users to manually delete the old value before typing a new one.
  useEffect(() => {
    const handler = (e: FocusEvent) => {
      const target = e.target;
      if (target instanceof HTMLInputElement && target.type === 'number') {
        // requestAnimationFrame ensures the selection happens after the browser
        // has finished its default focus handling (needed for iOS Safari)
        requestAnimationFrame(() => target.select());
      }
    };
    document.addEventListener('focusin', handler);
    return () => document.removeEventListener('focusin', handler);
  }, []);

  // Prefetch other route chunks in the background after initial render.
  // Uses requestIdleCallback so prefetching starts as soon as the browser
  // is idle (often < 1s), rather than waiting a fixed delay.
  // If the user navigates before prefetch completes, React.lazy still loads
  // the chunk on-demand with a Suspense spinner — prefetch just makes it instant.
  useEffect(() => {
    const idle = window.requestIdleCallback || ((cb: () => void) => setTimeout(cb, 1000));
    const handle = idle(() => prefetchRouteChunks(), { timeout: 5000 });
    return () => {
      if (window.cancelIdleCallback) {
        window.cancelIdleCallback(handle as number);
      }
    };
  }, []);

  // Ask for the full state every time the socket comes up.
  //
  // The backend does send it on connect, and this listener used to just log
  // that fact — which is why signing in left every view empty until a reload.
  // Entity state only ever arrives in that one burst: nothing polls, and the
  // views read it straight out of WebSocketContext. Miss the burst and the
  // app shows an empty controller with no way back except F5.
  //
  // There are several ways to miss it. Logging in is the reliable one: the
  // socket is deliberately not opened while unauthenticated, so it connects
  // on the transition, in the same commit that swaps the login screen for the
  // app — and anything that delays this component's handler past the server's
  // first messages loses them. A dropped Wi-Fi link and a service restart are
  // the same shape.
  //
  // Asking again on every connect costs one message and makes the question
  // moot: whatever the burst did or did not deliver, the client asks for the
  // truth once it is listening. `request_state` is exactly what the backend
  // offers for this (see send_initial_states in webui/app.py).
  useEffect(() => {
    if (!isAuthenticated && isAuthRequired) return;
    if (!isApiAvailable) return;

    let dropped = false;
    const unsubscribe = addConnectionStateListener((connected) => {
      if (connected) {
        requestStateResync();
        // It may have restarted meanwhile, faster than the next check finds out.
        if (dropped) void refetch();
      }
      dropped = !connected;
    });

    return unsubscribe;
  }, [addConnectionStateListener, isAuthenticated, isAuthRequired, isApiAvailable, refetch]);

  // Use a ref to hold the latest message handler so the listener subscription
  // never needs to be torn down and re-created. This eliminates the race window
  // where messages are lost during React's cleanup→setup transition.
  const messageHandlerRef = useRef<((message: StateUpdate) => void) | null>(null);

  // Between a config reload and the states the device sends after it: the
  // entities seen again, per event type of each list being reloaded.
  const reloadRef = useRef<{ seen: Map<string, Set<string>>; timer: number } | null>(null);

  // Determine whether we should process incoming messages
  const shouldProcess = (isAuthenticated || !isAuthRequired) && isApiAvailable;

  // Update the handler ref whenever dependencies change
  useEffect(() => {
    if (!shouldProcess) {
      // Clear states when not authenticated / API not available
      messageHandlerRef.current = null;
      setOutputs([]);
      setInputs([]);
      setSensors([]);
      setModbusDevices([]);
      setCovers([]);
      setGroups([]);
      setAlarms([]);
      return;
    }

    // Now that this component is listening again, ask for the whole picture.
    //
    // The socket may already have been open when this became true — signing
    // in is exactly that case — in which case the burst the server sends on
    // connect has been and gone while the handler was still null. Asking here
    // means "I am listening now, send me everything", independent of which
    // happened first, the connection or the sign-in.
    requestStateResync();

    // Set the handler that the stable listener will delegate to
    messageHandlerRef.current = (message: StateUpdate) => {
      // The long-press card's event list: the same stream, filtered by entity.
      recordFromStateUpdate(message);
      if ('entity_id' in message) reloadRef.current?.seen.get(message.event_type)?.add(message.entity_id);
      if (isOutputEvent(message)) {
        setOutputs(prev => upsert(prev, message));
      } else if (message.event_type === 'input') {
        setInputs(prev => upsert(prev, message));
      } else if (message.event_type === 'modbus_device') {
        appendModbusHistoryPointToStorage(message.state);
        setModbusDevices(prev => upsert(prev, message));
      } else if (message.event_type === 'sensor') {
        setSensors(prev => upsert(prev, message));
      } else if (message.event_type === 'cover') {
        setCovers(prev => upsert(prev, message));
      } else if (isGroupEvent(message)) {
        setGroups(prev => upsert(prev, message));
      } else if (message.event_type === 'controller_alarms') {
        setAlarms(message.alarms);
      } else if (isConfigReloadEvent(message)) {
        // What was read of the configuration is old from here on: a settings
        // page opened later would save it back.
        forgetConfig();
        // Config was reloaded. What is shown stays until the device has sent
        // every state again: each one replaces its card in place, and only
        // what did not come back is dropped then (states_sent below). Clearing
        // the lists here made a rename redraw the whole page, card by card.
        //
        // Only at the end of a reload: states sent before it, asked for by
        // this panel or another, leave out what is being replaced just then.
        if (message.done === false) return;
        // The device sends the states right after. Should they never come,
        // ask for them.
        const sections = message.sections;
        console.log('🔄 Config reload event received for sections:', sections);
        const pending = reloadRef.current ?? { seen: new Map<string, Set<string>>(), timer: 0 };
        for (const [type, from] of RELOADED) {
          if (sections.includes('all') || from.some(section => sections.includes(section))) pending.seen.set(type, new Set());
        }
        if (sections.includes('all') || sections.includes('modbus_devices')) {
          clearModbusHistoryStorage();
        }
        window.clearTimeout(pending.timer);
        pending.timer = window.setTimeout(() => requestStateResync(), 15000);
        reloadRef.current = pending;
      } else if (message.event_type === 'states_sent') {
        const pending = reloadRef.current;
        if (!pending) return;
        reloadRef.current = null;
        window.clearTimeout(pending.timer);
        const seen = (type: string) => pending.seen.get(type);
        const drop = <T extends Entry>(type: string, set: Dispatch<SetStateAction<T[]>>) => {
          const kept = seen(type);
          if (kept) set(prev => keepSeen(prev, kept));
        };
        drop('output', setOutputs);
        drop('group', setGroups);
        drop('cover', setCovers);
        drop('input', setInputs);
        drop('modbus_device', setModbusDevices);
        drop('sensor', setSensors);
      }
    };
  }, [isAuthenticated, isAuthRequired, isApiAvailable]);

  // Subscribe a single, stable listener on mount that delegates to the ref.
  // This listener is NEVER unsubscribed during the component's lifetime,
  // so there is no window where messages can be lost.
  useEffect(() => {
    const stableListener = (message: StateUpdate) => {
      messageHandlerRef.current?.(message);
    };
    const unsubscribe = addMessageListener(stableListener);
    return () => {
      unsubscribe();
    };
  }, [addMessageListener]);

  if (!isApiAvailable || panelState === 'stale_panel'){
    return <NotAvailable />
  }

  if (error && (isAuthenticated || !isAuthRequired)) {
    return <div>Error: {error}</div>;
  }

  return (
    <WebSocketContext.Provider value={{ outputs, inputs, sensors, modbus_devices, covers, groups, alarms }}>
      <Suspense fallback={
        <Layout>
          <div className="flex items-center justify-center h-full min-h-[60vh]">
            <span className="loading loading-spinner loading-lg text-primary"></span>
          </div>
        </Layout>
      }>
      <Routes>
        <Route path="/" element={
          <ProtectedRoute>
            <Layout>
              <OutputsView error={error} />
            </Layout>
          </ProtectedRoute>
        } />
        <Route path="/inputs" element={
          <ProtectedRoute>
            <Layout>
              <InputsView />
            </Layout>
          </ProtectedRoute>
        } />
        {/* The YAML editor is a settings section under Advanced. Kept as a redirect for bookmarks. */}
        <Route path="/config" element={<Navigate to="/settings/yaml_editor" replace />} />
        {/* ConfigEditor2 (UISettings) - Temporarily disabled due to JSON Schema issues */}
        {/* TODO: Re-enable when JSON Schema validation problems are resolved */}
        <Route path="/settings" element={
          <ProtectedRoute adminOnly>
            <Layout fullHeight>
              <UISettings />
            </Layout>
          </ProtectedRoute>
        } />
        <Route path="/settings/:section" element={
          <ProtectedRoute adminOnly>
            <Layout fullHeight>
              <UISettings />
            </Layout>
          </ProtectedRoute>
        } />
        {/* The section is in the path, as it is for settings, so a bus scan
            can be linked to and the back button steps through the rail. */}
        <Route path="/diagnostics" element={
          <ProtectedRoute>
            <Layout fullHeight>
              <DiagnosticsView />
            </Layout>
          </ProtectedRoute>
        } />
        <Route path="/diagnostics/:section" element={
          <ProtectedRoute>
            <Layout fullHeight>
              <DiagnosticsView />
            </Layout>
          </ProtectedRoute>
        } />
        {/* The page was /logs until the support bundle joined it. Kept so
            bookmarks and anything linking to it still land somewhere. */}
        <Route path="/logs" element={<Navigate to="/diagnostics" replace />} />
        <Route path="/sensors" element={
          <ProtectedRoute>
            <Layout>
              <SensorView />
            </Layout>
          </ProtectedRoute>
        } />
        <Route path="/modbus" element={
          <ProtectedRoute>
            <Layout>
              <ModbusView />
            </Layout>
          </ProtectedRoute>
        } />
        <Route path="/templates" element={
          <ProtectedRoute>
            <Layout>
              <TemplatesView />
            </Layout>
          </ProtectedRoute>
        } />
        {/* The Tools page was four bus scans and an export; the scans are on Diagnostics and the export is a settings section. Kept as a redirect for bookmarks. */}
        <Route path="/tools" element={<Navigate to="/diagnostics/i2c" replace />} />
        <Route path="/help" element={
          <ProtectedRoute>
            <Layout>
              <HelpView />
            </Layout>
          </ProtectedRoute>
        } />
        {/* The System page's blocks are Settings sections now. Kept as a
            redirect so bookmarks and older links still land somewhere. */}
        <Route path="/system" element={<Navigate to="/settings/update" replace />} />
        <Route path="/nodered" element={
          <ProtectedRoute>
            <Layout>
              <NodeRedView />
            </Layout>
          </ProtectedRoute>
        } />
        {/* An old bookmark or a typing mistake: anything else would be an empty page. */}
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
      </Suspense>
      {/* Renders nothing unless an admin is signed in and something is
          outstanding, so it stays inert on the login and wizard screens. */}
      <SecurityUpdatePrompt />
      <UpdateFailedNotice />
    </WebSocketContext.Provider>
  );
}

function Root() {
  return (
    <AppInitProvider>
      <AuthProvider>
        <ConfigProvider>
          <TranslationProvider>
            <AppContent />
            {/* Outside AppContent so it also answers during the first-run
                wizard, which AppContent renders instead of the app. */}
            <ReauthDialog />
            <LeaveGuard />
          </TranslationProvider>
        </ConfigProvider>
      </AuthProvider>
    </AppInitProvider>
  );
}

/** The panel's own error page (ErrorBoundary in main.tsx), not the router's. */
function PassOn(): never {
  throw useRouteError();
}

// One route for the whole panel, whose pages are the Routes above: only such a
// router can hold a navigation back, which LeaveGuard needs.
const router = createBrowserRouter([{ path: '*', Component: Root, ErrorBoundary: PassOn }], { basename: getRouterBasename() });

export default function App() {
  return <RouterProvider router={router} />;
}

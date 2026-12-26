import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { registerSW } from 'virtual:pwa-register'
import './index.css'
import 'uplot/dist/uPlot.min.css'

import App from './App.tsx'
import ErrorBoundary from './components/ErrorBoundary'

// Register service worker after initial load to avoid competing with
// critical /api/init and /api/config requests on BBB's single-threaded backend.
// The updateSW callback is stored globally so a UI toast can trigger the update
// when the user is ready, instead of force-reloading mid-session.
let _updateSW: ((reloadPage?: boolean) => Promise<void>) | null = null;

/** Trigger pending SW update. Call from a "New version available" toast. */
export function applySwUpdate() {
  _updateSW?.(true);
}

const sw = registerSW({
  onNeedRefresh() {
    // A new SW with fresh assets is available.
    // Instead of force-reloading, log and let the next natural navigation pick it up.
    // TODO: Replace with a toast/banner component calling applySwUpdate()
    console.info('[SW] New version available — will apply on next page load');
  },
  onRegisteredSW(_swUrl, r) {
    r && setInterval(async () => { await r.update() }, 60 * 60 * 1000)
  },
})
_updateSW = sw;

// The lazy-loaded views have the same problem as the entry script (see the
// handler in index.html): a chunk of a build the service worker has just
// replaced is gone. Drop the service worker and reload once, at most every
// 30 s, instead of failing.
window.addEventListener('vite:preloadError', (event) => {
  try {
    const last = Number(sessionStorage.getItem('boneio-asset-reload') || 0);
    if (Date.now() - last < 30_000) return;
    sessionStorage.setItem('boneio-asset-reload', String(Date.now()));
  } catch {
    return;
  }
  event.preventDefault();
  const reload = () => window.location.reload();
  if (!navigator.serviceWorker) {
    reload();
    return;
  }
  navigator.serviceWorker.getRegistration()
    .then(registration => registration?.unregister())
    .then(reload, reload);
});

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ErrorBoundary>
      <App />
    </ErrorBoundary>
  </StrictMode>,
)

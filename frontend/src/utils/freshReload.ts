/**
 * Drop this page's service worker and its precache, then reload.
 *
 * Only this scope's: behind a proxy several controllers can share the origin.
 * index.html is served no-store, so the reload gets the new shell straight
 * from the network instead of waiting for a new service worker to download
 * the whole build from a controller that is still starting up.
 */
export async function reloadWithoutServiceWorker(): Promise<void> {
  try {
    const registration = await navigator.serviceWorker?.getRegistration();
    if (registration) {
      const scope = registration.scope;
      await registration.unregister();
      const names = await window.caches?.keys() ?? [];
      await Promise.all(names.filter(n => n.includes(scope)).map(n => window.caches.delete(n)));
    }
  } catch {
    // Reload anyway: on plain http there is no service worker to begin with.
  }
  window.location.reload();
}

const SHOWN_KEY = 'boneio-failure-reload';

/**
 * Leave this panel for what the controller serves instead of it: the page
 * saying why it did not start, or recovery. A panel out of the browser's own
 * store hides both, for it opens without asking the controller.
 *
 * @param error - What asking the controller ended with.
 */
export function showFailureOf(error: unknown): void {
  const headers = (error as { response?: { headers?: Record<string, unknown> } } | null)?.response?.headers;
  if (!headers?.['x-boneio-failure']) return;
  try {
    // At most every 30 s, should this panel come back all the same.
    if (Date.now() - Number(sessionStorage.getItem(SHOWN_KEY) ?? 0) < 30_000) return;
    sessionStorage.setItem(SHOWN_KEY, String(Date.now()));
  } catch {
    return;
  }
  void reloadWithoutServiceWorker();
}

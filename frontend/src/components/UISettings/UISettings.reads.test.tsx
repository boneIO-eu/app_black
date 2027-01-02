// @vitest-environment jsdom
/**
 * How often the settings page reads the whole configuration after a change:
 * each read costs a BeagleBone more than a second. With the panel's own cache,
 * only the network replaced.
 */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';

const net = vi.hoisted(() => ({ config: {} as Record<string, unknown>, reads: 0, delays: [] as number[] }));
vi.mock('@/api/axios', () => ({
  default: {
    get: vi.fn((url: string) => {
      if (url !== '/api/config') return Promise.resolve({ data: {} });
      net.reads += 1;
      const data = JSON.parse(JSON.stringify({ config: net.config }));
      return new Promise((resolve) => setTimeout(() => resolve({ data }), net.delays.shift() ?? 30));
    }),
    post: vi.fn(() => Promise.resolve({ data: { repaired: false, id: 'cellar', name: 'Cellar', serial: 'blk_a', host: 'h', port: 8443 } })),
    put: vi.fn(),
  },
}));
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'en' } }) }));
vi.mock('@/contexts/ConfigContext', () => ({ useConfig: () => ({ refreshConfig: vi.fn() }) }));
vi.mock('@/hooks/useAuth', () => ({ useAuth: () => ({ isAdmin: true }) }));
vi.mock('./hooks/useOverlayCheck', () => ({
  useOverlayCheck: () => ({
    overlayDialog: { open: false, currentOverlay: null, expectedOverlay: null, newVersion: '', overlayAvailable: true },
    isChangingOverlay: false, overlayChangeResult: null, overlayChangeError: null,
    checkOverlayAfterVersionChange: vi.fn(), applyOverlayChange: vi.fn(), dismissDialog: vi.fn(),
  }),
}));
vi.mock('@/hooks/useSecurityPosture', () => ({ useSecurityPosture: () => ({ posture: null }) }));
vi.mock('@/hooks/usePendingProposals', () => ({ usePendingProposals: () => 0 }));
vi.mock('@/api/schemaCache', () => ({
  fetchSchema: vi.fn(async () => ({ type: 'object', properties: { remote_devices: { type: 'array', items: { type: 'object', properties: {} } } } })),
  prefetchSchema: vi.fn(),
}));
const listeners = vi.hoisted(() => new Set<(message: unknown) => void>());
vi.mock('@/hooks/useWebSocket', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/hooks/useWebSocket')>()),
  addGlobalMessageListener: (listener: (message: unknown) => void) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
}));
// Deleting asks first; the answer here is always yes.
vi.mock('./components/DeleteConfirmDialog', async () => {
  const { useEffect } = await import('react');
  return {
    default: ({ open, onConfirm }: { open: boolean; onConfirm: () => void }) => {
      useEffect(() => { if (open) onConfirm(); }, [open]);
      return null;
    },
  };
});
window.matchMedia = vi.fn((query: string) => ({
  matches: true, media: query, onchange: null, addEventListener: vi.fn(), removeEventListener: vi.fn(),
  addListener: vi.fn(), removeListener: vi.fn(), dispatchEvent: vi.fn(),
})) as unknown as typeof window.matchMedia;

import { forgetConfig } from '@/api/configCache';
import { pairController } from '@/api/controllers';
import UISettings from './UISettings';

const attic = { id: 'attic', name: 'Attic', protocol: 'mqtt', device_type: 'boneio_black' };
const cellar = {
  id: 'cellar', name: 'Cellar', protocol: 'boneio_api', device_type: 'boneio_black', boneio_api: { host: 'h', port: 8443, serial: 'blk_a' },
};
const tell = (done: boolean) => {
  for (const listener of listeners) listener({ event_type: 'config_reload', sections: ['remote_devices'], done });
};
const pause = (ms: number) => act(() => new Promise<void>((r) => { setTimeout(r, ms); }));

beforeEach(async () => {
  // What the test before this one read.
  forgetConfig();
  net.config = { boneio: { name: 't', version: '1.1', device_type: '32x10A' }, remote_devices: [attic] };
  render(
    <MemoryRouter initialEntries={['/settings/remote_devices']}>
      <Routes><Route path="/settings/:section?" element={<UISettings />} /></Routes>
    </MemoryRouter>,
  );
  await waitFor(() => expect(screen.getAllByText('Attic').length).toBeGreaterThan(0));
  await pause(100);
  net.reads = 0;
});
afterEach(() => cleanup());

it.each([
  ['takes longer than a read', 100],
  ['is over before the first read', 0],
])('reads it twice for a pairing whose reload %s: at the start and at the end', async (_, ms) => {
  net.config = { ...net.config, remote_devices: [attic, cellar] };
  tell(false);
  if (ms) await pause(ms);
  tell(true);
  await act(() => pairController({ serial: 'blk_a' }));
  await pause(250);
  expect(screen.getAllByText('Cellar').length).toBeGreaterThan(0);
  expect(net.reads).toBe(2);
});

it('does not read again for an answer that a later change has made useless', async () => {
  const names = ['First', 'Second', 'Third'];
  // The older ones come after the last.
  net.delays = [150, 90, 30];
  for (const name of names) {
    net.config = { ...net.config, remote_devices: [{ ...attic, name }] };
    tell(true);
    await pause(10);
  }
  await pause(400);
  expect(screen.getAllByText('Third').length).toBeGreaterThan(0);
  expect(net.reads).toBe(names.length);
});

it('reads it once for a save of its own', async () => {
  const { default: axios } = await import('@/api/axios');
  vi.mocked(axios.put).mockImplementation(async () => {
    net.config = { ...net.config, remote_devices: [] };
    return { status: 200, data: {} };
  });
  vi.mocked(axios.post).mockImplementationOnce(async () => {
    tell(false);
    tell(true);
    return { status: 200, data: {} };
  });
  fireEvent.click(screen.getAllByTitle('remote_devices.delete')[0]);
  await pause(400);
  expect(axios.post).toHaveBeenCalledWith('/api/config/reload', ['remote_devices'], expect.anything());
  expect(screen.queryAllByText('Attic')).toHaveLength(0);
  expect(net.reads).toBe(1);
});

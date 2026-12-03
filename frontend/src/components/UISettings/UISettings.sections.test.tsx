// @vitest-environment jsdom
/**
 * Settings shown the way a browser loads them: the page renders before the
 * configuration has arrived. The sections used to be built once, at that
 * moment, from the list the configuration filters - with no remote devices
 * known yet and board version 0, Remote inputs and CAN bus were left out for
 * good, and a link to them bounced to the first section.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import UISettings from './UISettings';

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'en' } }),
}));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn(() => Promise.resolve({ data: {} })), post: vi.fn(), put: vi.fn() } }));
vi.mock('@/contexts/ConfigContext', () => ({ useConfig: () => ({ refreshConfig: vi.fn() }) }));
vi.mock('@/hooks/useActionEditorData', () => ({ enrichRemoteDevicesWithWled: vi.fn(async () => {}), enrichRemoteDevicesWithCan: vi.fn(async () => {}) }));
vi.mock('./hooks/useOverlayCheck', () => ({
  useOverlayCheck: () => ({
    overlayDialog: { open: false, currentOverlay: null, expectedOverlay: null, newVersion: '', overlayAvailable: true },
    isChangingOverlay: false, overlayChangeResult: null, overlayChangeError: null,
    checkOverlayAfterVersionChange: vi.fn(), applyOverlayChange: vi.fn(), dismissDialog: vi.fn(),
  }),
}));
vi.mock('@/hooks/useSecurityPosture', () => ({ useSecurityPosture: () => ({ posture: null }) }));
vi.mock('@/hooks/usePendingProposals', () => ({ usePendingProposals: () => 0 }));
vi.mock('@/api/schemaCache', () => ({ fetchSchema: vi.fn(async () => ({ type: 'object', properties: {} })) }));

// jsdom has no matchMedia; a desktop-sized window.
window.matchMedia = vi.fn((query: string) => ({
  matches: true, media: query, onchange: null,
  addEventListener: vi.fn(), removeEventListener: vi.fn(), addListener: vi.fn(), removeListener: vi.fn(),
  dispatchEvent: vi.fn(),
})) as unknown as typeof window.matchMedia;

const config: Record<string, unknown> = {};
// Arrives after the first render, as the real request does.
vi.mock('@/api/configCache', () => ({
  fetchConfig: vi.fn(() => new Promise((resolve) => setTimeout(() => resolve({ config }), 30))),
}));

function Where() {
  return <div data-testid="where">{useLocation().pathname}</div>;
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/settings/:section?" element={<><UISettings /><Where /></>} />
      </Routes>
    </MemoryRouter>,
  );
}

async function settled() {
  // The config is in once the section header reads its title.
  await waitFor(() => expect(screen.getAllByText(/^sections\./).length).toBeGreaterThan(0));
  await new Promise((r) => setTimeout(r, 100));
}

describe('UISettings sections', () => {
  afterEach(() => {
    cleanup();
    for (const key of Object.keys(config)) delete config[key];
  });

  it('keeps Remote inputs and CAN bus when the config has them', async () => {
    Object.assign(config, {
      boneio: { name: 't', version: '1.1', device_type: '32x10A' },
      remote_devices: [{ id: 'ein4_hall', name: 'Hall', protocol: 'can', device_type: 'edge_input4', can: { serial: 'a83c6b64' } }],
      remote_inputs: [{ id: 'hall_1', remote_source: 'can', device_id: 'ein4_hall', input_id: '1', mode: 'event' }],
      can: { enabled: true, mode: 'master', node_id: 1 },
    });

    renderAt('/settings/remote_inputs');
    await settled();
    expect(screen.getByTestId('where').textContent).toBe('/settings/remote_inputs');
    cleanup();

    renderAt('/settings/can');
    await settled();
    expect(screen.getByTestId('where').textContent).toBe('/settings/can');
  });

  it('still leaves them out where the config has none', async () => {
    Object.assign(config, { boneio: { name: 't', version: '0.4', device_type: '32x10A' } });

    renderAt('/settings/remote_inputs');
    await settled();
    await waitFor(() => expect(screen.getByTestId('where').textContent).not.toBe('/settings/remote_inputs'));

    cleanup();
    renderAt('/settings/can');
    await settled();
    await waitFor(() => expect(screen.getByTestId('where').textContent).not.toBe('/settings/can'));
  });
});

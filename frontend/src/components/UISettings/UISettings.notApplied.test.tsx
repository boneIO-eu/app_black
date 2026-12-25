// @vitest-environment jsdom
/** A save that is stored but not applied says so, and why, until it is closed or saved well. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';

const net = vi.hoisted(() => ({ config: {} as Record<string, unknown>, reads: 0, reload: [] as (() => Promise<unknown>)[] }));
vi.mock('@/api/axios', () => ({
  default: {
    get: vi.fn((url: string) => {
      if (url !== '/api/config') return Promise.resolve({ data: {} });
      net.reads += 1;
      return Promise.resolve({ data: JSON.parse(JSON.stringify({ config: net.config })) });
    }),
    post: vi.fn(() => (net.reload.shift() ?? (() => Promise.resolve({ status: 200, data: {} })))()),
    put: vi.fn((url: string, body: unknown) => {
      net.config = { ...net.config, [url.split('/').pop()!]: body };
      return Promise.resolve({ status: 200, data: {} });
    }),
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
  fetchSchema: vi.fn(async () => ({
    type: 'object',
    properties: Object.fromEntries(['remote_devices', 'event', 'binary_sensor'].map(
      (name) => [name, { type: 'array', items: { type: 'object', properties: {} } }],
    )),
  })),
  prefetchSchema: vi.fn(),
}));
window.matchMedia = vi.fn((query: string) => ({
  matches: true, media: query, onchange: null, addEventListener: vi.fn(), removeEventListener: vi.fn(),
  addListener: vi.fn(), removeListener: vi.fn(), dispatchEvent: vi.fn(),
})) as unknown as typeof window.matchMedia;

import { forgetConfig } from '@/api/configCache';
import { clearNotApplied } from '@/api/notApplied';
import NotAppliedNotice from '@/components/NotAppliedNotice';
import UISettings from './UISettings';

const device = (id: string, name: string) => ({ id, name, protocol: 'mqtt', device_type: 'boneio_black' });
const pause = (ms: number) => act(() => new Promise<void>((r) => { setTimeout(r, ms); }));
const why = "remote_devices: device 'cellar': id taken";
const fails500 = () => Promise.reject({ response: { status: 500, data: { detail: `Reload: ${why}` } } });
const partial = () => Promise.resolve({
  status: 200, data: { status: 'partial', failed_sections: [{ section: 'remote_devices', error: "device 'cellar': id taken" }] },
});

async function open(section: string, shown: string) {
  render(
    <MemoryRouter initialEntries={[`/settings/${section}`]}>
      <NotAppliedNotice />
      <Routes><Route path="/settings/:section?" element={<UISettings />} /></Routes>
    </MemoryRouter>,
  );
  await waitFor(() => expect(screen.getAllByText(shown).length).toBeGreaterThan(0));
  await pause(100);
  net.reads = 0;
}
const saveButton = () => screen.getAllByRole('button', { name: 'settings.save' })[0] as HTMLButtonElement;
const deleteAndSave = async (title: string) => {
  fireEvent.click(screen.getAllByTitle(title)[0]);
  const confirm = screen.queryByRole('alertdialog');
  if (confirm) fireEvent.click(within(confirm).getAllByRole('button').slice(-1)[0]);
  fireEvent.click(saveButton());
  await pause(200);
};

beforeEach(() => {
  forgetConfig();
  clearNotApplied();
  net.reload = [];
  net.config = {
    boneio: { name: 't', version: '1.1', device_type: '32x10A' },
    remote_devices: [device('attic', 'Attic'), device('cellar', 'Cellar')],
    event: [{ id: 'in_01', name: 'Hall', boneio_input: 'in_01' }],
  };
});
afterEach(() => cleanup());

it.each([['a 500', fails500], ['a partial answer', partial]])('says why after %s, and holds the stored version', async (_, answer) => {
  await open('remote_devices', 'Attic');
  net.reload = [answer];
  await deleteAndSave('remote_devices.delete');
  const alert = screen.getByRole('alert');
  expect(alert.textContent).toContain('not_applied.title');
  expect(alert.textContent).toContain("device 'cellar': id taken");
  expect(saveButton().disabled).toBe(true);
  expect(screen.queryByText('Attic')).toBeNull();
  expect(net.reads).toBe(1);

  fireEvent.click(within(alert).getByRole('button', { name: 'common.close' }));
  expect(screen.queryByRole('alert')).toBeNull();
});

it('goes away with the next save that is applied, and shows nothing after a success', async () => {
  await open('remote_devices', 'Attic');
  net.reload = [fails500];
  await deleteAndSave('remote_devices.delete');
  expect(screen.getByRole('alert')).toBeTruthy();
  await deleteAndSave('remote_devices.delete');
  expect(screen.queryByRole('alert')).toBeNull();
});

it('says why for the local inputs, too', async () => {
  await open('local_inputs', 'Hall');
  net.reload = [() => Promise.reject({ response: { status: 500, data: { detail: "Reload: event: input 'in_01': restart needed" } } })];
  await deleteAndSave('array_table_widget.delete_item');
  expect(screen.getByRole('alert').textContent).toContain("input 'in_01': restart needed");
  expect(saveButton().disabled).toBe(true);
});

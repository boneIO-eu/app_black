// @vitest-environment jsdom
/** A save that is stored but not applied says so, and why, until it is closed or saved well. */
import type { ComponentProps } from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom';

const net = vi.hoisted(() => ({ config: {} as Record<string, unknown>, reads: 0, reload: [] as (() => Promise<unknown>)[], down: false, drafts: false }));
vi.mock('@/api/axios', () => ({
  default: {
    get: vi.fn((url: string) => {
      if (url !== '/api/config') return Promise.resolve({ data: {} });
      net.reads += 1;
      if (net.down) return Promise.reject(new Error('no answer'));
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
vi.mock('@/contexts/ConfigContext', () => ({ useConfig: () => ({ refreshConfig: vi.fn(), hasLocation: true }) }));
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
    properties: Object.fromEntries(['remote_devices', 'event', 'binary_sensor', 'output', 'virtual_switch', 'schedule', 'adc'].map(
      (name) => [name, { type: 'array', items: { type: 'object', properties: {} } }],
    )),
  })),
  prefetchSchema: vi.fn(),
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
// With `drafts` a change of a list stays in the form until Save, as in every other form.
vi.mock('./ArrayTableWidget', async (importOriginal) => {
  const { default: List } = await importOriginal<typeof import('./ArrayTableWidget')>();
  return { default: (props: ComponentProps<typeof List>) => <List {...props} onSaveSection={net.drafts ? undefined : props.onSaveSection} /> };
});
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

let goTo!: (path: string) => void;
function Navigator() {
  goTo = useNavigate();
  return null;
}

async function open(section: string, shown: string) {
  render(
    <MemoryRouter initialEntries={[`/settings/${section}`]}>
      <NotAppliedNotice />
      <Navigator />
      <Routes><Route path="/settings/:section?" element={<UISettings />} /></Routes>
    </MemoryRouter>,
  );
  await waitFor(() => expect(screen.getAllByText(shown).length).toBeGreaterThan(0));
  await pause(100);
  net.reads = 0;
}
const saveButton = () => screen.queryByRole('button', { name: 'settings.save' }) as HTMLButtonElement | null;
const deleteFirst = async (title: string) => {
  fireEvent.click(screen.getAllByTitle(title)[0]);
  await pause(200);
};

beforeEach(() => {
  forgetConfig();
  clearNotApplied();
  net.reload = [];
  net.down = false;
  net.drafts = false;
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
  await deleteFirst('remote_devices.delete');
  const alert = screen.getByRole('alert');
  expect(alert.textContent).toContain('not_applied.title');
  expect(alert.textContent).toContain("device 'cellar': id taken");
  expect(saveButton()).toBeNull();
  expect(screen.queryByText('Attic')).toBeNull();
  expect(net.reads).toBe(1);

  fireEvent.click(within(alert).getByRole('button', { name: 'common.close' }));
  expect(screen.queryByRole('alert')).toBeNull();
});

it('goes away with the next save that is applied, and shows nothing after a success', async () => {
  await open('remote_devices', 'Attic');
  net.reload = [fails500];
  await deleteFirst('remote_devices.delete');
  expect(screen.getByRole('alert')).toBeTruthy();
  await deleteFirst('remote_devices.delete');
  expect(screen.queryByRole('alert')).toBeNull();
});

it('says why for the local inputs, too', async () => {
  await open('local_inputs', 'Hall');
  net.reload = [() => Promise.reject({ response: { status: 500, data: { detail: "Reload: event: input 'in_01': restart needed" } } })];
  await deleteFirst('array_table_widget.delete_item');
  expect(screen.getByRole('alert').textContent).toContain("input 'in_01': restart needed");
  expect(saveButton()).toBeNull();
});

it('says nothing of other sections when the read after a failed reload gets no answer', async () => {
  net.drafts = true;
  await open('local_inputs', 'Hall');
  fireEvent.click(screen.getAllByTitle('array_table_widget.delete_item')[0]);
  net.drafts = false;
  act(() => goTo('/settings/remote_devices'));
  await pause(100);
  net.reload = [() => { net.down = true; return fails500(); }];
  await deleteFirst('remote_devices.delete');
  act(() => goTo('/settings/local_inputs'));
  await pause(100);
  expect(screen.getByRole('alert').textContent).toContain('not_applied.title');
  expect(screen.queryByText('settings.changed_elsewhere')).toBeNull();
});

it('keeps the reason and unsaved edits after the presence wizard', async () => {
  net.config = { ...net.config, output: [{ id: 'lamp', name: 'Lamp', boneio_output: 'out_01', output_type: 'light' }] };
  net.drafts = true;
  await open('local_inputs', 'Hall');
  fireEvent.click(screen.getAllByTitle('array_table_widget.delete_item')[0]);
  act(() => goTo('/settings/schedule'));
  await pause(100);
  fireEvent.click(screen.getAllByTitle('presence.button')[0]);
  fireEvent.click(within(screen.getByRole('dialog')).getByText('Lamp'));
  for (let i = 0; i < 3; i++) fireEvent.click(screen.getByRole('button', { name: /presence.next/ }));
  net.reload = [() => Promise.reject({ response: { status: 500, data: { detail: "Reload: schedule: schedule 'x': no location" } } })];
  fireEvent.click(screen.getByRole('button', { name: /presence.create/ }));
  await pause(400);
  expect(screen.getByRole('alert').textContent).toContain("schedule 'x': no location");
  expect(screen.getAllByText(/presence.name_prefix/).length).toBeGreaterThan(0);
  act(() => goTo('/settings/virtual_switch'));
  await pause(100);
  expect(screen.getAllByText('presence.flag_name').length).toBeGreaterThan(0);
  act(() => goTo('/settings/local_inputs'));
  await pause(100);
  expect(screen.queryByText('Hall')).toBeNull();
  expect(saveButton()!.disabled).toBe(false);
});

it('applies a save of the ADC sensors at once', async () => {
  const { default: axios } = await import('@/api/axios');
  net.config = { ...net.config, adc: [{ id: 'supply', pin: 'P9_33' }] };
  await open('adc', 'supply');
  await deleteFirst('array_table_widget.delete_item');
  expect(axios.post).toHaveBeenCalledWith('/api/config/reload', ['adc'], expect.anything());
});

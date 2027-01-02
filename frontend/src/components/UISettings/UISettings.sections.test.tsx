// @vitest-environment jsdom
/**
 * Settings shown the way a browser loads them: the page renders before the
 * configuration has arrived. The sections used to be built once, at that
 * moment, from the list the configuration filters - with no remote devices
 * known yet and board version 0, Remote inputs and CAN bus were left out for
 * good, and a link to them bounced to the first section.
 */
import type { ComponentProps } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import UISettings from './UISettings';
import { CONFIG_SAVED_ELSEWHERE, mayReloadConfig } from '@/components/canNodes';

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
vi.mock('@/hooks/useAuth', () => ({ useAuth: () => ({ isAdmin: true }) }));
vi.mock('@/hooks/useSecurityPosture', () => ({ useSecurityPosture: () => ({ posture: null }) }));
vi.mock('@/hooks/usePendingProposals', () => ({ usePendingProposals: () => 0 }));
vi.mock('@/api/schemaCache', () => {
  const list = (properties: object) => ({ type: 'array', items: { type: 'object', properties } });
  const input = (bounce: string) => list({
    id: { type: 'string' }, boneio_input: { type: 'string', enum: ['in_01', 'in_02', 'in_03'] },
    bounce_time: { type: 'string', default: bounce, 'x-timeperiod': true }, show_in_ha: { type: 'boolean', default: true },
  });
  const properties = {
    remote_devices: list({}), event: input('30ms'), binary_sensor: input('120ms'),
    lm75: list({ id: { type: 'string' }, update_interval: { type: 'string', default: '60s', 'x-timeperiod': true } }),
    logger: { type: 'object', properties: { default: { type: 'string', default: 'INFO' } } },
  };
  return { fetchSchema: vi.fn(async () => ({ type: 'object', properties })), prefetchSchema: vi.fn() };
});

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
// A list whose changes stay in the form until Save, as those of every other
// form do: the quickest way here to an unsaved edit.
vi.mock('./ArrayTableWidget', async (importOriginal) => {
  const { default: List } = await importOriginal<typeof import('./ArrayTableWidget')>();
  return { default: (props: ComponentProps<typeof List>) => <List {...props} onSaveSection={undefined} /> };
});

// The pages that can repair a configuration, which open without it.
vi.mock('../ConfigEditor', () => ({ default: () => <p>the file editor</p> }));
vi.mock('./SystemStateComponents/BackupSection', () => ({ default: () => <p>the backups</p> }));
vi.mock('./SystemStateComponents/FactoryResetSection', () => ({ default: () => <p>the factory reset</p> }));
vi.mock('./SystemStateComponents/DeviceControlSection', () => ({ default: () => <p>the restart</p> }));

// jsdom has no matchMedia; a desktop-sized window.
window.matchMedia = vi.fn((query: string) => ({
  matches: true, media: query, onchange: null,
  addEventListener: vi.fn(), removeEventListener: vi.fn(), addListener: vi.fn(), removeListener: vi.fn(),
  dispatchEvent: vi.fn(),
})) as unknown as typeof window.matchMedia;

const config: Record<string, unknown> = {};
// Arrives after the first render, as the real request does.
vi.mock('@/api/configCache', () => ({
  // A copy, as every answer of the controller is one.
  fetchConfig: vi.fn(() => new Promise((resolve) => setTimeout(() => resolve({ config: JSON.parse(JSON.stringify(config)) }), 30))),
  invalidateConfigCache: vi.fn(),
}));

// The editor's websocket listeners, to send them what the controller would.
const socketListeners = vi.hoisted(() => new Set<(message: unknown) => void>());
vi.mock('@/hooks/useWebSocket', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/hooks/useWebSocket')>()),
  addGlobalMessageListener: (listener: (message: unknown) => void) => {
    socketListeners.add(listener);
    return () => socketListeners.delete(listener);
  },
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

describe('UISettings and a save made elsewhere', () => {
  afterEach(() => {
    cleanup();
    for (const key of Object.keys(config)) delete config[key];
  });

  it('takes entries appended elsewhere into their section without reloading the rest', async () => {
    const { fetchConfig } = await import('@/api/configCache');
    Object.assign(config, {
      boneio: { name: 't', version: '1.1', device_type: '32x10A' },
      remote_devices: [{ id: 'zigbee', name: 'Zigbee', protocol: 'zigbee2mqtt', zigbee2mqtt: { base_topic: 'zigbee2mqtt' } }],
      remote_outputs: [{ id: 'gniazdko', name: 'Gniazdko', remote_source: 'zigbee2mqtt', device_id: 'zigbee', output_id: '0xa/state' }],
    });
    renderAt('/settings/remote_outputs');
    await settled();
    const loads = vi.mocked(fetchConfig).mock.calls.length;

    window.dispatchEvent(new CustomEvent(CONFIG_SAVED_ELSEWHERE, { detail: { section: 'remote_outputs', entries: [
      { id: 'lampa', name: 'Lampa w salonie', remote_source: 'zigbee2mqtt', device_id: 'zigbee', output_id: '0xb/state' },
    ] } }));

    expect((await screen.findAllByText('Lampa w salonie')).length).toBeGreaterThan(0);
    expect(screen.getAllByText('Gniazdko').length).toBeGreaterThan(0);
    await new Promise((r) => setTimeout(r, 100));
    expect(vi.mocked(fetchConfig).mock.calls.length).toBe(loads);
  });

  it('lets a save that reloads everything go ahead when nothing is unsaved', async () => {
    Object.assign(config, { boneio: { name: 't', version: '1.1', device_type: '32x10A' } });
    renderAt('/settings/boneio');
    await settled();
    const confirm = vi.spyOn(window, 'confirm');
    expect(await mayReloadConfig()).toBe(true);
    expect(confirm).not.toHaveBeenCalled();
    confirm.mockRestore();
  });
});

describe('UISettings and a change made outside the panel', () => {
  afterEach(() => {
    cleanup();
    for (const key of Object.keys(config)) delete config[key];
  });

  it('shows an area Home Assistant added without a page reload', async () => {
    Object.assign(config, {
      boneio: { name: 't', version: '1.1', device_type: '32x10A' },
      areas: [{ id: 'salon', name: 'Salon' }],
    });
    renderAt('/settings/areas');
    await settled();
    await waitFor(() => expect(screen.getAllByText('Salon').length).toBeGreaterThan(0));
    expect(screen.queryByText('Gabinet')).toBeNull();

    config.areas = [{ id: 'salon', name: 'Salon' }, { id: 'gabinet', name: 'Gabinet' }];
    for (const listener of socketListeners) listener({ event_type: 'config_reload', sections: ['output', 'areas'] });

    await waitFor(() => expect(screen.getAllByText('Gabinet').length).toBeGreaterThan(0));
    expect(screen.queryByText('settings.changed_elsewhere')).toBeNull();
  });
});

describe('UISettings and a controller paired with', () => {
  afterEach(() => {
    cleanup();
    for (const key of Object.keys(config)) delete config[key];
  });
  const cellar = { id: 'cellar', name: 'Cellar', protocol: 'boneio_api', device_type: 'boneio_black', boneio_api: { host: 'h', port: 8443, serial: 'blk_a' } };

  it('lists it at once, with nothing left to save', async () => {
    Object.assign(config, { boneio: { name: 't', version: '1.1', device_type: '32x10A' } });
    renderAt('/settings/remote_devices');
    await settled();
    window.dispatchEvent(new CustomEvent(CONFIG_SAVED_ELSEWHERE, { detail: { section: 'remote_devices', entries: [cellar] } }));
    expect((await screen.findAllByText('Cellar')).length).toBeGreaterThan(0);
    // With something unsaved it would ask first.
    expect(await Promise.race([mayReloadConfig(), new Promise((r) => setTimeout(() => r('asked'), 300))])).toBe(true);
  });

  it('keeps what the devices have for the pickers when the controller reloads', async () => {
    const { enrichRemoteDevicesWithCan, enrichRemoteDevicesWithWled } = await import('@/hooks/useActionEditorData');
    Object.assign(config, { boneio: { name: 't', version: '1.1', device_type: '32x10A' }, remote_devices: [cellar] });
    renderAt('/settings/remote_devices');
    await settled();
    vi.mocked(enrichRemoteDevicesWithCan).mockClear();
    vi.mocked(enrichRemoteDevicesWithWled).mockClear();
    config.remote_devices = [{ ...cellar, name: 'Basement' }];
    for (const listener of socketListeners) listener({ event_type: 'config_reload', sections: ['remote_devices'] });
    expect((await screen.findAllByText('Basement')).length).toBeGreaterThan(0);
    for (const enrich of [enrichRemoteDevicesWithCan, enrichRemoteDevicesWithWled]) {
      expect(enrich).toHaveBeenCalledWith([expect.objectContaining({ id: 'cellar', name: 'Basement' })]);
    }
  });
});

describe('UISettings, unsaved changes and a reload', () => {
  const device = (id: string, name: string) => ({ id, name, protocol: 'mqtt', device_type: 'boneio_black' });
  /** ``done`` false at the start of a reload, true at its end; left out for a change without one. */
  const reload = (done?: boolean) => {
    for (const listener of socketListeners) listener({ event_type: 'config_reload', sections: ['remote_devices'], done });
  };
  const notice = () => screen.queryByText('settings.changed_elsewhere');
  const start = async () => {
    Object.assign(config, {
      boneio: { name: 't', version: '1.1', device_type: '32x10A' },
      remote_devices: [device('attic', 'Attic'), device('barn', 'Barn')],
    });
    renderAt('/settings/remote_devices');
    await settled();
    await waitFor(() => expect(screen.getAllByText('Barn').length).toBeGreaterThan(0));
  };
  /** An unsaved edit: Barn taken off the list. */
  const removeBarn = () => {
    fireEvent.click(screen.getAllByTitle('remote_devices.delete')[1]);
    expect(screen.queryAllByText('Barn')).toHaveLength(0);
  };
  const later = () => new Promise((r) => setTimeout(r, 150));
  afterEach(() => {
    cleanup();
    for (const key of Object.keys(config)) delete config[key];
  });

  it('keeps an edit made while the section is being read, and says that it changed elsewhere', async () => {
    const { enrichRemoteDevicesWithCan } = await import('@/hooks/useActionEditorData');
    await start();
    let answer!: () => void;
    vi.mocked(enrichRemoteDevicesWithCan).mockImplementationOnce(() => new Promise<void>((resolve) => { answer = resolve; }));
    config.remote_devices = [device('attic', 'Loft'), device('barn', 'Barn')];
    reload();
    await waitFor(() => expect(answer).toBeTruthy());
    removeBarn();
    answer();
    await waitFor(() => expect(notice()).toBeTruthy());
    expect(screen.queryAllByText('Barn')).toHaveLength(0);
    expect(screen.queryAllByText('Loft')).toHaveLength(0);
    // Asked for, the stored one is taken over the edit.
    fireEvent.click(notice()!.parentElement!.querySelector('button')!);
    expect((await screen.findAllByText('Loft')).length).toBeGreaterThan(0);
    expect(screen.getAllByText('Barn').length).toBeGreaterThan(0);
  });

  /** The next read of the configuration answers only when told, with what was stored as it was asked for. */
  const holdRead = async () => {
    const { fetchConfig } = await import('@/api/configCache');
    const calls = vi.mocked(fetchConfig).mock.calls.length;
    let answer!: () => void;
    const then = JSON.parse(JSON.stringify(config));
    vi.mocked(fetchConfig).mockImplementationOnce(() => new Promise((resolve) => { answer = () => resolve({ config: then }); }));
    return { asked: () => vi.mocked(fetchConfig).mock.calls.length > calls, answer: () => answer() };
  };

  it('does not undo on the page a save made while the section is being read', async () => {
    const { default: axios } = await import('@/api/axios');
    vi.mocked(axios.put).mockImplementation(async () => {
      config.remote_devices = [device('attic', 'Attic')];
      return { status: 200, data: {} };
    });
    // A reload that fails: what is stored is read all the same.
    vi.mocked(axios.post).mockRejectedValue(new Error('no reload'));
    await start();
    const read = await holdRead();
    reload();
    await waitFor(() => expect(read.asked()).toBe(true));
    removeBarn();
    fireEvent.click(screen.getAllByRole('button', { name: 'settings.save' })[0]);
    await waitFor(() => expect(axios.put).toHaveBeenCalledWith('/api/config/remote_devices', expect.anything(), expect.anything()));
    // Asked before that, it would open the question about unsaved changes.
    await waitFor(() => expect(screen.queryByRole('button', { name: 'settings.save' })).toBeNull());
    expect(await mayReloadConfig()).toBe(true);
    read.answer();
    await later();
    expect(screen.queryAllByText('Barn')).toHaveLength(0);
    expect(screen.getAllByText('Attic').length).toBeGreaterThan(0);
    expect(notice()).toBeNull();
  });

  it('shows the later of two changes, also when it is answered first', async () => {
    await start();
    config.remote_devices = [device('attic', 'First')];
    const first = await holdRead();
    reload();
    await waitFor(() => expect(first.asked()).toBe(true));
    config.remote_devices = [device('attic', 'Second')];
    reload();
    expect((await screen.findAllByText('Second')).length).toBeGreaterThan(0);
    first.answer();
    await later();
    expect(screen.queryAllByText('First')).toHaveLength(0);
    expect(screen.getAllByText('Second').length).toBeGreaterThan(0);
  });

  it('keeps the warning when an older answer, which does not know of the change, comes last', async () => {
    await start();
    removeBarn();
    const first = await holdRead();
    reload();
    await waitFor(() => expect(first.asked()).toBe(true));
    config.remote_devices = [device('attic', 'Loft'), device('barn', 'Barn')];
    reload();
    await later();
    expect(notice()).toBeTruthy();
    first.answer();
    await later();
    expect(notice()).toBeTruthy();
  });

  it('warns at once when the section is edited already, and stops when only an entry was added', async () => {
    await start();
    removeBarn();
    config.remote_devices = [device('attic', 'Attic'), device('barn', 'Barn'), device('cellar', 'Cellar')];
    const read = await holdRead();
    reload();
    await waitFor(() => expect(read.asked()).toBe(true));
    expect(notice()).toBeTruthy();
    read.answer();
    expect((await screen.findAllByText('Cellar')).length).toBeGreaterThan(0);
    await waitFor(() => expect(notice()).toBeNull());
  });

  it('takes a device added elsewhere in beside the edits, without a warning that is not true', async () => {
    await start();
    removeBarn();
    config.remote_devices = [device('attic', 'Attic'), device('barn', 'Barn'), device('cellar', 'Cellar')];
    reload();
    expect((await screen.findAllByText('Cellar')).length).toBeGreaterThan(0);
    await later();
    expect(notice()).toBeNull();
    expect(screen.queryAllByText('Barn')).toHaveLength(0);
  });

  it('is as quiet when pairing had put the device there first', async () => {
    await start();
    removeBarn();
    const cellar = device('cellar', 'Cellar');
    window.dispatchEvent(new CustomEvent(CONFIG_SAVED_ELSEWHERE, { detail: { section: 'remote_devices', entries: [cellar] } }));
    config.remote_devices = [...(config.remote_devices as object[]), cellar];
    reload();
    await later();
    expect(notice()).toBeNull();
    expect(screen.queryAllByText('Barn')).toHaveLength(0);
    expect(screen.getAllByText('Cellar').length).toBeGreaterThan(0);
  });

  it('keeps an edit made between the start of a reload and its end, without a warning that is not true', async () => {
    await start();
    config.remote_devices = [device('attic', 'Loft'), device('barn', 'Barn')];
    reload(false);
    expect((await screen.findAllByText('Loft')).length).toBeGreaterThan(0);
    removeBarn();
    const read = await holdRead();
    reload(true);
    await waitFor(() => expect(read.asked()).toBe(true));
    expect(notice()).toBeNull();
    read.answer();
    await later();
    expect(notice()).toBeNull();
    expect(screen.queryAllByText('Barn')).toHaveLength(0);
    expect(screen.getAllByText('Loft').length).toBeGreaterThan(0);
  });

  it('does not warn again at the end of a reload of what was taken since its start', async () => {
    await start();
    removeBarn();
    config.remote_devices = [device('attic', 'Loft'), device('barn', 'Barn')];
    reload(false);
    await later();
    fireEvent.click(notice()!.parentElement!.querySelector('button')!);
    expect((await screen.findAllByText('Loft')).length).toBeGreaterThan(0);
    reload(true);
    await later();
    expect(notice()).toBeNull();
    expect(screen.getAllByText('Barn').length).toBeGreaterThan(0);
  });

  it('warns at once at the end of a reload when the start was not read yet', async () => {
    await start();
    config.remote_devices = [device('attic', 'Loft'), device('barn', 'Barn')];
    const first = await holdRead();
    reload(false);
    await waitFor(() => expect(first.asked()).toBe(true));
    removeBarn();
    const second = await holdRead();
    reload(true);
    await waitFor(() => expect(second.asked()).toBe(true));
    expect(notice()).toBeTruthy();
    first.answer();
    second.answer();
    await later();
    expect(notice()).toBeTruthy();
    expect(screen.queryAllByText('Barn')).toHaveLength(0);
  });

  it('still warns when an entry was changed beside the added one', async () => {
    await start();
    removeBarn();
    config.remote_devices = [device('attic', 'Loft'), device('barn', 'Barn'), device('cellar', 'Cellar')];
    reload();
    await waitFor(() => expect(notice()).toBeTruthy());
    expect(screen.queryAllByText('Cellar')).toHaveLength(0);
  });
});

/** Sections kept under one name on the page and several in the file, which is what the controller names. */
describe('UISettings, a section made of several and a change made elsewhere', () => {
  const tell = (sections: string[], done?: boolean) => {
    for (const listener of socketListeners) listener({ event_type: 'config_reload', sections, done });
  };
  const notice = () => screen.queryByText('settings.changed_elsewhere');
  const later = () => new Promise((r) => setTimeout(r, 150));
  const remove = (index: number) => fireEvent.click(screen.getAllByTitle(/delete/i)[index]);
  const inputs = {
    file: 'event', page: 'local_inputs',
    binary_sensor: [{ id: 'door', name: 'Door', boneio_input: 'in_01', bounce_time: '80ms' }],
    event: [{ id: 'bell', name: 'Bell', boneio_input: 'in_02' }],
    changed: { event: [{ id: 'bell', name: 'Gong', boneio_input: 'in_02' }] },
    shown: { kept: 'Door', before: 'Bell', after: 'Gong' },
  };
  const sensors = {
    file: 'lm75', page: 'board_sensors',
    lm75: [{ id: 'rack', address: 72 }], ina219: [{ id: 'supply', address: 64 }],
    changed: { lm75: [{ id: 'cabinet', address: 72 }] },
    shown: { kept: 'supply', before: 'rack', after: 'cabinet' },
  };
  const start = async ({ file: _file, page, changed: _changed, shown, ...stored }: typeof inputs | typeof sensors) => {
    Object.assign(config, { boneio: { name: 't', version: '1.1', device_type: '32x10A' }, ...stored });
    renderAt(`/settings/${page}`);
    await settled();
    await waitFor(() => expect(screen.getAllByText(shown.before).length).toBeGreaterThan(0));
  };
  afterEach(() => {
    cleanup();
    for (const key of Object.keys(config)) delete config[key];
  });

  it.each([['Inputs', inputs], ['Board sensors', sensors]])('%s shows it when nothing is unsaved', async (_, page) => {
    await start(page);
    Object.assign(config, page.changed);
    tell([page.file]);
    expect((await screen.findAllByText(page.shown.after)).length).toBeGreaterThan(0);
    expect(screen.queryAllByText(page.shown.before)).toHaveLength(0);
    expect(screen.getAllByText(page.shown.kept).length).toBeGreaterThan(0);
    expect(notice()).toBeNull();
  });

  it.each([['Inputs', inputs, 0], ['Board sensors', sensors, 1]])('%s keeps what is unsaved and says so, until asked for the stored one', async (_, page, kept) => {
    await start(page);
    remove(kept);
    expect(screen.queryAllByText(page.shown.kept)).toHaveLength(0);
    Object.assign(config, page.changed);
    tell([page.file]);
    await later();
    expect(notice()).toBeTruthy();
    expect(screen.queryAllByText(page.shown.kept)).toHaveLength(0);
    expect(screen.getAllByText(page.shown.before).length).toBeGreaterThan(0);
    fireEvent.click(notice()!.parentElement!.querySelector('button')!);
    expect((await screen.findAllByText(page.shown.after)).length).toBeGreaterThan(0);
    expect(screen.getAllByText(page.shown.kept).length).toBeGreaterThan(0);
  });

  it('does not warn of a reload that changed nothing in it', async () => {
    await start(inputs);
    remove(0);
    tell(['event', 'binary_sensor']);
    await later();
    expect(notice()).toBeNull();
    expect(screen.queryAllByText('Door')).toHaveLength(0);
  });

  // The controller answers with the defaults filled in after its start, and
  // with the bare file once a file has changed.
  it.each([
    ['a sensor', sensors, 1, { lm75: [{ id: 'rack', address: 72, update_interval: '60s' }] }, { lm75: [{ id: 'rack', address: 72 }] }, false],
    ['a binary sensor', inputs, 1, { binary_sensor: [{ id: 'door', name: 'Door', boneio_input: 'in_01', bounce_time: '120ms' }] },
      { binary_sensor: [{ id: 'door', name: 'Door', boneio_input: 'in_01' }] }, false],
    // Another input's default is a value like any other.
    ['a binary sensor set to the default of an event', inputs, 1, { binary_sensor: [{ id: 'door', name: 'Door', boneio_input: 'in_01' }] },
      { binary_sensor: [{ id: 'door', name: 'Door', boneio_input: 'in_01', bounce_time: '30ms' }] }, true],
  ])('knows a change of %s from a default left out', async (_, page, removed, loaded, stored, changed) => {
    await start({ ...page, ...loaded } as typeof inputs);
    remove(removed);
    Object.assign(config, stored);
    tell(Object.keys(stored));
    await later();
    expect(notice() !== null).toBe(changed);
  });

  it('does not take its own save for somebody else\'s, and keeps what is edited while the inputs reload', async () => {
    const { default: axios } = await import('@/api/axios');
    vi.mocked(axios.put).mockResolvedValue({ status: 200, data: {} });
    let reloaded!: () => void;
    vi.mocked(axios.post).mockImplementation(() => new Promise((resolve) => { reloaded = () => resolve({ status: 200, data: {} }); }));
    const seen: boolean[] = [];
    const watch = new MutationObserver(() => { seen.push(notice() !== null); });
    await start({ ...inputs, event: [...inputs.event, { id: 'gate', name: 'Gate', boneio_input: 'in_03' }] });
    watch.observe(document.body, { childList: true, subtree: true });
    remove(0);
    fireEvent.click(screen.getAllByRole('button', { name: 'settings.save' })[0]);
    config.binary_sensor = [];
    await waitFor(() => expect(reloaded).toBeTruthy());
    tell(['binary_sensor'], false);
    await later();
    // Bell, while the reload goes on.
    remove(0);
    tell(['binary_sensor'], true);
    reloaded();
    await later();
    watch.disconnect();
    expect(screen.queryAllByText('Bell')).toHaveLength(0);
    expect(screen.getAllByText('Gate').length).toBeGreaterThan(0);
    expect(seen).not.toContain(true);
    // Still to be saved.
    expect((screen.getAllByRole('button', { name: 'settings.save' })[0] as HTMLButtonElement).disabled).toBe(false);
  });

  it('saves a binary sensor with the value that is the default of an event', async () => {
    const { default: axios } = await import('@/api/axios');
    vi.mocked(axios.put).mockClear().mockResolvedValue({ status: 200, data: {} });
    vi.mocked(axios.post).mockResolvedValue({ status: 200, data: {} });
    const gate = { id: 'gate', name: 'Gate', boneio_input: 'in_03', bounce_time: '30ms' };
    await start({ ...inputs, binary_sensor: [...inputs.binary_sensor, gate] });
    remove(0);
    fireEvent.click(screen.getAllByRole('button', { name: 'settings.save' })[0]);
    await waitFor(() => expect(axios.put).toHaveBeenCalledWith('/api/config/binary_sensor', [gate], expect.anything()));
    await later();
  });

  it('does not take the notice of a save that no reload follows for somebody else\'s', async () => {
    const { default: axios } = await import('@/api/axios');
    vi.mocked(axios.put).mockImplementation(async () => {
      config.ina219 = [];
      // Told before the save is answered.
      tell(['ina219'], false);
      await later();
      return { status: 200, data: {} };
    });
    const seen: boolean[] = [];
    const watch = new MutationObserver(() => { seen.push(notice() !== null); });
    await start(sensors);
    watch.observe(document.body, { childList: true, subtree: true });
    remove(1);
    fireEvent.click(screen.getAllByRole('button', { name: 'settings.save' })[0]);
    await later();
    await later();
    watch.disconnect();
    expect(seen).not.toContain(true);
    expect(screen.queryAllByText('supply')).toHaveLength(0);
    expect(screen.getAllByText('rack').length).toBeGreaterThan(0);
  });

  it('keeps what is edited while the save is on its way', async () => {
    const { default: axios } = await import('@/api/axios');
    let answered!: () => void;
    vi.mocked(axios.put).mockImplementation(() => new Promise((resolve) => { answered = () => resolve({ status: 200, data: {} }); }));
    await start({ ...sensors, lm75: [...sensors.lm75, { id: 'shelf', address: 73 }] });
    remove(2);
    fireEvent.click(screen.getAllByRole('button', { name: 'settings.save' })[0]);
    await waitFor(() => expect(answered).toBeTruthy());
    config.ina219 = [];
    tell(['ina219'], false);
    remove(1);
    expect(screen.queryAllByText('shelf')).toHaveLength(0);
    answered();
    await later();
    await later();
    expect(screen.queryAllByText('shelf')).toHaveLength(0);
    expect(screen.getAllByText('rack').length).toBeGreaterThan(0);
    expect(notice()).toBeNull();
    expect((screen.getAllByRole('button', { name: 'settings.save' })[0] as HTMLButtonElement).disabled).toBe(false);
  });
});

/** After its save the controller reloads the section, which may have changed others that depend on it. */
describe('UISettings and what is unsaved when a section is saved', () => {
  const device = (id: string, name: string) => ({ id, name, protocol: 'mqtt', device_type: 'boneio_black' });
  const later = () => new Promise((r) => setTimeout(r, 200));
  const notice = () => screen.queryByText('settings.changed_elsewhere');
  const saveButton = () => screen.getAllByRole('button', { name: 'settings.save' })[0] as HTMLButtonElement;
  const remove = (index: number) => fireEvent.click(screen.getAllByTitle(/delete/i)[index]);
  const open = async (section: string, shown: string) => {
    fireEvent.click(screen.getByRole('button', { name: `to ${section}` }));
    await waitFor(() => expect(screen.getAllByText(shown).length).toBeGreaterThan(0));
  };
  function Links() {
    const navigate = useNavigate();
    return <>{['remote_devices', 'areas'].map(s => <button key={s} onClick={() => navigate(`/settings/${s}`)}>{`to ${s}`}</button>)}</>;
  }
  /** Remote devices with Barn taken off and not saved, then the areas, where Hall is taken off. */
  const start = async () => {
    const { default: axios } = await import('@/api/axios');
    vi.mocked(axios.put).mockReset().mockImplementation(async (url: string, data: unknown) => {
      config[String(url).split('/').pop()!] = JSON.parse(JSON.stringify(data));
      return { status: 200, data: {} };
    });
    vi.mocked(axios.post).mockReset().mockResolvedValue({ status: 200, data: {} });
    Object.assign(config, {
      boneio: { name: 't', version: '1.1', device_type: '32x10A' },
      remote_devices: [device('attic', 'Attic'), device('barn', 'Barn')],
      areas: [{ id: 'salon', name: 'Salon' }, { id: 'hall', name: 'Hall' }, { id: 'study', name: 'Study' }],
    });
    render(
      <MemoryRouter initialEntries={['/settings/remote_devices']}>
        <Routes><Route path="/settings/:section?" element={<><UISettings /><Links /></>} /></Routes>
      </MemoryRouter>,
    );
    await settled();
    await waitFor(() => expect(screen.getAllByText('Barn').length).toBeGreaterThan(0));
    remove(1);
    expect(screen.queryAllByText('Barn')).toHaveLength(0);
    await open('areas', 'Hall');
    remove(1);
    expect(screen.queryAllByText('Hall')).toHaveLength(0);
    return axios;
  };
  afterEach(() => {
    cleanup();
    for (const key of Object.keys(config)) delete config[key];
  });

  it('keeps the edits of another section, still to be saved', async () => {
    const axios = await start();
    fireEvent.click(saveButton());
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/config/reload', ['areas'], expect.anything()));
    await later();
    expect(screen.queryByRole('button', { name: 'settings.save' })).toBeNull();
    expect(screen.queryAllByText('Hall')).toHaveLength(0);
    await open('remote_devices', 'Attic');
    expect(screen.queryAllByText('Barn')).toHaveLength(0);
    expect(saveButton().disabled).toBe(false);
    expect(notice()).toBeNull();
  });

  it.each([['written', 'put'], ['reloaded', 'post']] as const)('keeps what is edited in the section itself while it is being %s', async (_, step) => {
    const axios = await start();
    const done = vi.mocked(axios[step]).getMockImplementation()!;
    let go!: () => void;
    vi.mocked(axios[step]).mockImplementation((...args) => new Promise((resolve) => { go = () => resolve(done(...args)); }));
    fireEvent.click(saveButton());
    await waitFor(() => expect(go).toBeTruthy());
    remove(1);
    expect(screen.queryAllByText('Study')).toHaveLength(0);
    go();
    await later();
    expect(axios.post).toHaveBeenCalled();
    expect(config.areas).toEqual([expect.objectContaining({ id: 'salon' }), expect.objectContaining({ id: 'study' })]);
    expect(screen.queryAllByText('Study')).toHaveLength(0);
    expect(screen.getAllByText('Salon').length).toBeGreaterThan(0);
    expect(saveButton().disabled).toBe(false);
    expect(notice()).toBeNull();
  });

  it('does not take a second save for somebody else\'s while the first one still reloads', async () => {
    const axios = await start();
    const tell = (done: boolean) => {
      for (const listener of socketListeners) listener({ event_type: 'config_reload', sections: ['areas'], done });
    };
    const reloads: (() => void)[] = [];
    vi.mocked(axios.post).mockImplementation(() => new Promise((resolve) => { reloads.push(() => resolve({ status: 200, data: {} })); }));
    const seen: boolean[] = [];
    const watch = new MutationObserver(() => { seen.push(notice() !== null); });
    watch.observe(document.body, { childList: true, subtree: true });
    fireEvent.click(saveButton());
    await waitFor(() => expect(reloads).toHaveLength(1));
    // Study, saved while the first reload goes on.
    remove(1);
    await waitFor(() => expect(saveButton().disabled).toBe(false));
    fireEvent.click(saveButton());
    await waitFor(() => expect(reloads).toHaveLength(2));
    reloads[0]();
    await later();
    // Salon, not saved; then the second save is told of.
    remove(0);
    tell(false);
    tell(true);
    reloads[1]();
    await later();
    watch.disconnect();
    expect(seen).not.toContain(true);
    expect(screen.queryAllByText('Salon')).toHaveLength(0);
    expect(saveButton().disabled).toBe(false);
  });

  it('does not take what a WLED device answers now for a change of its entry', async () => {
    const { enrichRemoteDevicesWithWled } = await import('@/hooks/useActionEditorData');
    let effects = ['Solid'];
    vi.mocked(enrichRemoteDevicesWithWled).mockImplementation(async (devices: unknown) => {
      for (const d of (devices ?? []) as Record<string, unknown>[]) if (d.id === 'attic') d.wled = { effects, palettes: [], segments: [] };
    });
    await start();
    effects = ['Solid', 'Rainbow'];
    fireEvent.click(saveButton());
    await later();
    await open('remote_devices', 'Attic');
    vi.mocked(enrichRemoteDevicesWithWled).mockImplementation(async () => {});
    expect(screen.queryAllByText('Barn')).toHaveLength(0);
    expect(notice()).toBeNull();
  });

  it('has what is put back during the save still to be saved', async () => {
    const axios = await start();
    const done = vi.mocked(axios.put).getMockImplementation()!;
    let go!: () => void;
    vi.mocked(axios.put).mockImplementation((...args) => new Promise((resolve) => { go = () => resolve(done(...args)); }));
    fireEvent.click(saveButton());
    await waitFor(() => expect(go).toBeTruthy());
    fireEvent.click(screen.getAllByRole('button', { name: 'settings.restore' })[0]);
    expect(screen.getAllByText('Hall').length).toBeGreaterThan(0);
    go();
    await later();
    // Without it on the controller.
    expect(config.areas).toHaveLength(2);
    expect(screen.getAllByText('Hall').length).toBeGreaterThan(0);
    expect(saveButton().disabled).toBe(false);
  });

  it('says so when the reload changed the other section too', async () => {
    const axios = await start();
    vi.mocked(axios.post).mockImplementation(async () => {
      config.remote_devices = [device('attic', 'Loft'), device('barn', 'Barn')];
      return { status: 200, data: {} };
    });
    fireEvent.click(saveButton());
    await later();
    await open('remote_devices', 'Attic');
    expect(notice()).toBeTruthy();
    expect(screen.queryAllByText('Barn')).toHaveLength(0);
    fireEvent.click(notice()!.parentElement!.querySelector('button')!);
    expect((await screen.findAllByText('Loft')).length).toBeGreaterThan(0);
  });
});

/** A restored backup, a file saved in the editor, a configuration pushed over CAN: any section may be new. */
describe('UISettings and files replaced as a whole', () => {
  const replaced = () => {
    for (const listener of socketListeners) listener({ event_type: 'config_reload', sections: ['all'], done: false });
  };
  const notice = () => screen.queryByText('settings.changed_elsewhere');
  const later = () => new Promise((r) => setTimeout(r, 150));
  const board = { name: 't', version: '1.1', device_type: '32x10A' };
  const attic = { id: 'attic', name: 'Attic', protocol: 'mqtt', device_type: 'boneio_black' };
  const barn = { ...attic, id: 'barn', name: 'Barn' };
  const start = async (page: string, stored: Record<string, unknown>) => {
    Object.assign(config, { boneio: board, ...stored });
    renderAt(`/settings/${page}`);
    await settled();
  };
  afterEach(() => {
    cleanup();
    for (const key of Object.keys(config)) delete config[key];
  });

  it('shows a section the page did not know', async () => {
    await start('remote_devices', {});
    config.remote_devices = [attic];
    replaced();
    expect((await screen.findAllByText('Attic')).length).toBeGreaterThan(0);
    expect(notice()).toBeNull();
  });

  it.each([
    ['remote_devices', { remote_devices: [attic] }, 'Attic'],
    ['local_inputs', { event: [{ id: 'bell', name: 'Bell', boneio_input: 'in_02' }] }, 'Bell'],
  ])('shows none of %s once the files have it no more', async (page, stored, name) => {
    await start(page, stored);
    await waitFor(() => expect(screen.getAllByText(name).length).toBeGreaterThan(0));
    for (const key of Object.keys(stored)) delete config[key];
    replaced();
    await waitFor(() => expect(screen.queryAllByText(name)).toHaveLength(0));
    expect(notice()).toBeNull();
  });

  it('keeps what is unsaved and says so when the files have the section no more', async () => {
    await start('remote_devices', { remote_devices: [attic, barn] });
    await waitFor(() => expect(screen.getAllByText('Barn').length).toBeGreaterThan(0));
    fireEvent.click(screen.getAllByTitle('remote_devices.delete')[1]);
    delete config.remote_devices;
    replaced();
    await later();
    expect(notice()).toBeTruthy();
    expect(screen.getAllByText('Attic').length).toBeGreaterThan(0);
    fireEvent.click(notice()!.parentElement!.querySelector('button')!);
    await waitFor(() => expect(screen.queryAllByText('Attic')).toHaveLength(0));
  });

  it('does not warn on a page whose section is as it was', async () => {
    await start('remote_devices', { remote_devices: [attic, barn] });
    await waitFor(() => expect(screen.getAllByText('Barn').length).toBeGreaterThan(0));
    fireEvent.click(screen.getAllByTitle('remote_devices.delete')[1]);
    config.logger = { default: 'DEBUG' };
    replaced();
    await later();
    expect(notice()).toBeNull();
    expect(screen.queryAllByText('Barn')).toHaveLength(0);
  });

  it('does not warn of settings, not a list, that are as they were', async () => {
    await start('lox_udp', { lox_udp: { enabled: true, host: '10.0.0.1' } });
    const host = () => screen.getByPlaceholderText('192.168.1.100') as HTMLInputElement;
    await waitFor(() => expect(host().value).toBe('10.0.0.1'));
    fireEvent.change(host(), { target: { value: '10.0.0.3' } });
    config.areas = [{ id: 'hall', name: 'Hall' }];
    replaced();
    await later();
    expect(notice()).toBeNull();
    config.lox_udp = { enabled: true, host: '10.0.0.2' };
    replaced();
    await later();
    expect(notice()).toBeTruthy();
    expect(host().value).toBe('10.0.0.3');
  });
});

describe('UISettings and a configuration that does not load', () => {
  const reason = 'Error loading configuration: event.yaml, line 3, column 1: expected a bracket';
  const broken = async () => {
    const { fetchConfig } = await import('@/api/configCache');
    vi.mocked(fetchConfig).mockImplementation(() => Promise.reject({ response: { status: 500, data: { detail: reason } } }));
  };
  const repaired = async () => {
    const { fetchConfig } = await import('@/api/configCache');
    vi.mocked(fetchConfig).mockImplementation(() => new Promise((resolve) => setTimeout(() => resolve({ config: JSON.parse(JSON.stringify(config)) }), 30)));
  };
  afterEach(async () => {
    cleanup();
    await repaired();
    for (const key of Object.keys(config)) delete config[key];
  });

  it.each([
    ['yaml_editor', 'the file editor'], ['backup', 'the backups'], ['factory_reset', 'the factory reset'], ['power', 'the restart'],
  ])('opens %s, which can repair it, all the same', async (section, page) => {
    await broken();
    renderAt(`/settings/${section}`);
    expect(await screen.findByText(page)).toBeTruthy();
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.getByText(page)).toBeTruthy();
    expect(screen.queryByText(reason)).toBeNull();
  });

  it.each(['output', 'binding_matrix'])('says in %s why it does not, and leads to the file editor', async (section) => {
    await broken();
    renderAt(`/settings/${section}`);
    expect(await screen.findByText(reason)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'settings.open_file_editor' }));
    expect(await screen.findByText('the file editor')).toBeTruthy();
    expect(screen.getByTestId('where').textContent).toBe('/settings/yaml_editor');
  });

  it('has the section once the file was repaired, without a page reload', async () => {
    await broken();
    Object.assign(config, { boneio: { name: 't', version: '1.1', device_type: '32x10A' }, areas: [{ id: 'salon', name: 'Salon' }] });
    renderAt('/settings/areas');
    expect(await screen.findByText(reason)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'settings.open_file_editor' }));
    await screen.findByText('the file editor');
    await repaired();
    fireEvent.click(screen.getByText('settings.group_device'));
    fireEvent.click(await screen.findByText('sections.areas'));
    expect((await screen.findAllByText('Salon')).length).toBeGreaterThan(0);
    expect(screen.queryByText(reason)).toBeNull();
  });

  it('has the section once a reload tells that it is repaired', async () => {
    await broken();
    Object.assign(config, { boneio: { name: 't', version: '1.1', device_type: '32x10A' }, areas: [{ id: 'salon', name: 'Salon' }] });
    renderAt('/settings/areas');
    await screen.findByText(reason);
    await repaired();
    for (const listener of socketListeners) listener({ event_type: 'config_reload', sections: ['all'] });
    expect((await screen.findAllByText('Salon')).length).toBeGreaterThan(0);
  });
});

describe('UISettings schema request', () => {
  afterEach(cleanup);

  it('asks for the schema before the configuration has arrived', async () => {
    const { prefetchSchema } = await import('@/api/schemaCache');
    const { fetchConfig } = await import('@/api/configCache');
    vi.mocked(prefetchSchema).mockClear();
    let configArrived = false;
    vi.mocked(fetchConfig).mockImplementationOnce(
      () => new Promise((resolve) => setTimeout(() => { configArrived = true; resolve({ config }); }, 30)),
    );
    renderAt('/settings/output');
    await waitFor(() => expect(prefetchSchema).toHaveBeenCalled());
    expect(configArrived).toBe(false);
    await settled();
  });
});

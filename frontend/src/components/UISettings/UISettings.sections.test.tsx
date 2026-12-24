// @vitest-environment jsdom
/**
 * Settings shown the way a browser loads them: the page renders before the
 * configuration has arrived. The sections used to be built once, at that
 * moment, from the list the configuration filters - with no remote devices
 * known yet and board version 0, Remote inputs and CAN bus were left out for
 * good, and a link to them bounced to the first section.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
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
vi.mock('@/api/schemaCache', () => ({ fetchSchema: vi.fn(async () => ({ type: 'object', properties: { remote_devices: { type: 'array', items: { type: 'object', properties: {} } } } })), prefetchSchema: vi.fn() }));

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
  fetchConfig: vi.fn(() => new Promise((resolve) => setTimeout(() => resolve({ config }), 30))),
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
    vi.mocked(axios.put).mockResolvedValue({ status: 200, data: {} });
    // As for a section that does not reload after a save: nothing else would put the page right.
    vi.mocked(axios.post).mockRejectedValue(new Error('no reload'));
    await start();
    const read = await holdRead();
    reload();
    await waitFor(() => expect(read.asked()).toBe(true));
    removeBarn();
    fireEvent.click(screen.getAllByRole('button', { name: 'settings.save' })[0]);
    await waitFor(() => expect(axios.put).toHaveBeenCalledWith('/api/config/remote_devices', expect.anything(), expect.anything()));
    config.remote_devices = [device('attic', 'Attic')];
    await waitFor(async () => expect(await mayReloadConfig()).toBe(true));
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

describe('UISettings and a configuration that does not load', () => {
  const reason = 'Error loading configuration: event.yaml, line 3, column 1: expected a bracket';
  const broken = async () => {
    const { fetchConfig } = await import('@/api/configCache');
    vi.mocked(fetchConfig).mockImplementation(() => Promise.reject({ response: { status: 500, data: { detail: reason } } }));
  };
  const repaired = async () => {
    const { fetchConfig } = await import('@/api/configCache');
    vi.mocked(fetchConfig).mockImplementation(() => new Promise((resolve) => setTimeout(() => resolve({ config }), 30)));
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

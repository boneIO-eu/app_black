// @vitest-environment jsdom
/**
 * Settings → Home Assistant: the native API, pairing, the paired clients, and
 * MQTT discovery — and the order in which turning discovery off does things.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import en from '@/locales/en/common.json';
import pl from '@/locales/pl/common.json';
import { ALL_SECTIONS } from './UISettings/constants/sectionDefinitions';
import { STANDALONE_SECTIONS } from './UISettings/constants/standaloneSections';
import HomeAssistantView from './HomeAssistantView';

const get = vi.fn();
const post = vi.fn();
const put = vi.fn();
const del = vi.fn();

vi.mock('@/api/axios', () => ({
  default: {
    get: (...args: unknown[]) => get(...args),
    post: (...args: unknown[]) => post(...args),
    put: (...args: unknown[]) => put(...args),
    delete: (...args: unknown[]) => del(...args),
  },
}));

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

// As GET /api/config gives it: the password masked, the rest as stored.
const MASK = '__boneio_masked_secret__';
const MQTT = {
  host: 'broker.lan',
  port: 1883,
  username: 'boneio',
  password: MASK,
  ha_discovery: { enabled: true, topic_prefix: 'ha' },
};
const CODE = 'ABCD-EFGH-IJKL-MNOP';

interface Served {
  config?: Record<string, unknown>;
  pairing?: { status: number; data: unknown };
  keys?: Record<string, unknown>[];
  clients?: Record<string, unknown>[];
}

function reject(status: number, data: Record<string, unknown>) {
  return Promise.reject({ response: { status, data } });
}

function serve({
  config = { native_api: { enabled: true }, mqtt: MQTT },
  pairing = { status: 200, data: { trust: 'pinned', ca: '-----BEGIN CERTIFICATE-----', code: CODE } },
  keys = [],
  clients = [],
}: Served = {}) {
  get.mockImplementation((url: string) => {
    switch (url) {
      case '/api/config':
        return Promise.resolve({ data: { config } });
      case '/api/native/pairing':
        return pairing.status === 200
          ? Promise.resolve({ data: pairing.data })
          : reject(pairing.status, pairing.data as Record<string, unknown>);
      case '/api/security/certificate':
        return Promise.resolve({ data: { reached_by: ['boneio', 'boneio.local', '192.168.1.50'] } });
      case '/api/api-keys':
        return Promise.resolve({ data: { keys } });
      case '/api/native/clients':
        return Promise.resolve({ data: { clients } });
      default:
        return Promise.reject(new Error(url));
    }
  });
}

function show(onSectionSaved?: (section: string) => void) {
  return render(
    <MemoryRouter>
      <HomeAssistantView onSectionSaved={onSectionSaved} />
    </MemoryRouter>,
  );
}

/** Answer the panel's question with its button named `label`. */
const answer = async (label: string) =>
  userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: label }));

const discoverySwitch = async () =>
  (await screen.findByText('home_assistant.discovery_toggle')).closest('label')!.querySelector('input') as HTMLInputElement;

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  put.mockReset();
  del.mockReset();
  post.mockResolvedValue({ data: { status: 'success' } });
  put.mockResolvedValue({ data: { status: 'success', restart_required: true } });
  del.mockResolvedValue({ data: {} });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('HomeAssistantView', () => {
  it('is a Connections entry named in both languages', () => {
    expect(ALL_SECTIONS.find((s) => s.name === 'home_assistant')).toMatchObject({ group: 'connections' });
    expect(STANDALONE_SECTIONS.home_assistant).toBeTruthy();
    for (const locale of [en, pl]) {
      expect(locale.sections.home_assistant).toBe('Home Assistant');
      expect(locale.sections.descriptions.home_assistant).toBeTruthy();
    }
  });

  it('turns discovery off by removing it, saving, then restarting — in that order', async () => {
    serve();
    show();
    await userEvent.click(await discoverySwitch());
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('home_assistant.discovery_off_confirm')).toBeTruthy();
    expect(post).not.toHaveBeenCalled();
    await userEvent.click(within(dialog).getByRole('button', { name: 'templates.turn_off' }));
    await waitFor(() => expect(post).toHaveBeenCalledWith('/api/restart'));
    const order = [...post.mock.invocationCallOrder, ...put.mock.invocationCallOrder].sort((a, b) => a - b);
    expect(post.mock.calls.map((c) => c[0])).toEqual(['/api/config/remove_ha_discovery', '/api/restart']);
    expect(put.mock.calls.map((c) => c[0])).toEqual(['/api/config/mqtt']);
    expect(order).toEqual([
      post.mock.invocationCallOrder[0],
      put.mock.invocationCallOrder[0],
      post.mock.invocationCallOrder[1],
    ]);
    expect(await screen.findByText('home_assistant.restarting')).toBeTruthy();
  });

  it('tells the editor which sections it saved, so its form does not write the old values back', async () => {
    serve();
    const saved = vi.fn();
    show(saved);
    await userEvent.click(await discoverySwitch());
    await answer('templates.turn_off');
    await waitFor(() => expect(saved).toHaveBeenCalledWith('mqtt'));

    cleanup();
    serve();
    const savedNative = vi.fn();
    show(savedNative);
    const native = (await screen.findByText('home_assistant.native_toggle')).closest('label')!.querySelector('input')!;
    await userEvent.click(native);
    await waitFor(() => expect(savedNative).toHaveBeenCalledWith('native_api'));
  });

  it('tells the editor nothing when saving fails', async () => {
    serve();
    put.mockRejectedValue(new Error('down'));
    const saved = vi.fn();
    show(saved);
    await userEvent.click(await discoverySwitch());
    await answer('templates.turn_off');
    await screen.findByText(/home_assistant.failed_save/);
    expect(saved).not.toHaveBeenCalled();
  });

  it('shows the switches while the pairing answer is still being read', async () => {
    serve();
    const served = get.getMockImplementation()!;
    get.mockImplementation((url: string, ...rest: unknown[]) =>
      url === '/api/native/pairing' ? new Promise(() => {}) : served(url, ...rest),
    );
    show();
    expect(await discoverySwitch()).toBeTruthy();
    expect(screen.getByText('home_assistant.native_toggle')).toBeTruthy();
  });

  it('asks nothing more and does nothing when the question is declined', async () => {
    serve();
    show();
    await userEvent.click(await discoverySwitch());
    await answer('common.cancel');
    expect(post).not.toHaveBeenCalled();
    expect(put).not.toHaveBeenCalled();
  });

  it('stops when removing fails and saves nothing', async () => {
    serve();
    post.mockImplementation((url: string) =>
      url === '/api/config/remove_ha_discovery'
        ? reject(500, { detail: 'broker gone' })
        : Promise.resolve({ data: {} }),
    );
    show();
    await userEvent.click(await discoverySwitch());
    await answer('templates.turn_off');

    expect(await screen.findByText('home_assistant.failed_remove')).toBeTruthy();
    expect(put).not.toHaveBeenCalled();
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('stops when saving fails and does not restart', async () => {
    serve();
    put.mockImplementation(() => reject(422, { detail: 'Invalid mqtt configuration' }));
    show();
    await userEvent.click(await discoverySwitch());
    await answer('templates.turn_off');

    expect(await screen.findByText('home_assistant.failed_save_after_remove')).toBeTruthy();
    expect(post.mock.calls.map((c) => c[0])).toEqual(['/api/config/remove_ha_discovery']);
  });

  it('says so when the app could not restart', async () => {
    serve();
    post.mockImplementation((url: string) =>
      Promise.resolve({ data: { status: url === '/api/restart' ? 'not available' : 'success' } }),
    );
    show();
    await userEvent.click(await discoverySwitch());
    await answer('templates.turn_off');

    expect(await screen.findByText('home_assistant.failed_restart')).toBeTruthy();
    expect(screen.queryByText('home_assistant.restarting')).toBeNull();
  });

  it('keeps the rest of the mqtt section when saving', async () => {
    serve();
    show();
    await userEvent.click(await discoverySwitch());
    await answer('templates.turn_off');
    await waitFor(() => expect(put).toHaveBeenCalled());

    // The masked password goes back as it came: the controller puts the stored
    // one (or its !secret reference) back, as for any save from the panel.
    expect(put).toHaveBeenCalledWith(
      '/api/config/mqtt',
      { ...MQTT, ha_discovery: { enabled: false, topic_prefix: 'ha' } },
      expect.anything(),
    );
  });

  it('turns discovery on by saving and restarting, without removing anything', async () => {
    serve({ config: { mqtt: { ...MQTT, ha_discovery: { enabled: false } } } });
    show();
    await userEvent.click(await discoverySwitch());
    await answer('templates.turn_on');

    await waitFor(() => expect(post).toHaveBeenCalledWith('/api/restart'));
    expect(post.mock.calls.map((c) => c[0])).toEqual(['/api/restart']);
    expect(put).toHaveBeenCalledWith('/api/config/mqtt', { ...MQTT, ha_discovery: { enabled: true } }, expect.anything());
  });

  it('shows discovery off, and why it cannot be turned on, while the controller sends nothing of its own', async () => {
    serve({ config: { native_api: { enabled: true }, mqtt: { ...MQTT, publish_own: false } } });
    show();
    const toggle = await discoverySwitch();
    expect(toggle.checked).toBe(false);
    expect(toggle.disabled).toBe(true);
    expect(screen.getByText('home_assistant.discovery_unpublished')).toBeTruthy();
    expect(screen.getByText('home_assistant.discovery_unpublished_link').getAttribute('href')).toBe('/settings/mqtt');
    expect(screen.queryByText('home_assistant.duplicates')).toBeNull();
  });

  it('warns about duplicates when both are on', async () => {
    serve();
    show();
    expect(await screen.findByText('home_assistant.duplicates')).toBeTruthy();
    cleanup();
    serve({ config: { native_api: { enabled: true }, mqtt: { ...MQTT, ha_discovery: { enabled: false } } } });
    show();
    await screen.findByText('home_assistant.discovery_toggle');
    expect(screen.queryByText('home_assistant.duplicates')).toBeNull();
  });

  it('does not warn about duplicates while MQTT itself is off', async () => {
    serve({ config: { native_api: { enabled: true }, mqtt: { ...MQTT, enabled: false } } });
    show();
    await screen.findByText('home_assistant.discovery_toggle');
    expect(screen.queryByText('home_assistant.duplicates')).toBeNull();
  });

  it('has no discovery switch without an mqtt section', async () => {
    serve({ config: { native_api: { enabled: true } } });
    show();
    await screen.findByText('home_assistant.native_toggle');
    expect(screen.queryByText('home_assistant.discovery_toggle')).toBeNull();
  });

  it('saves the native API switch and asks for a restart', async () => {
    serve({ config: { mqtt: MQTT } });
    const onRestartRequired = vi.fn();
    render(
      <MemoryRouter>
        <HomeAssistantView onRestartRequired={onRestartRequired} />
      </MemoryRouter>,
    );
    const toggle = (await screen.findByText('home_assistant.native_toggle')).closest('label')!.querySelector('input')!;
    await userEvent.click(toggle);

    await waitFor(() => expect(onRestartRequired).toHaveBeenCalled());
    expect(put).toHaveBeenCalledWith('/api/config/native_api', { enabled: true }, expect.anything());
    expect(post).not.toHaveBeenCalled();
  });

  it('lists paired clients with their live connection and sends their keys to API access', async () => {
    serve({
      keys: [
        { id: 'k1', name: 'Home Assistant', scope: 'integration', last_used: '2026-12-10T10:00:00+00:00' },
        { id: 'k2', name: 'Old HA', scope: 'integration', last_used: '' },
        { id: 'k3', name: 'agent', scope: 'read', last_used: '' },
        { id: 'k4', name: 'Garage', scope: 'controller', last_used: '' },
      ],
      clients: [{ key_id: 'k1', address: '192.168.1.20', since: '2026-12-11T10:00:00+00:00' }],
    });
    show();

    expect(await screen.findByText('Home Assistant')).toBeTruthy();
    expect(screen.getByText('Old HA')).toBeTruthy();
    expect(screen.queryByText('agent')).toBeNull();
    expect(screen.queryByText('Garage')).toBeNull();
    expect(screen.getByText('home_assistant.connected')).toBeTruthy();
    expect(screen.getByText(/home_assistant\.not_connected · api_keys\.never_used/)).toBeTruthy();
    // Permissions and revoking live with every other key, under API access.
    expect(screen.getByRole('link', { name: 'home_assistant.manage_keys' }).getAttribute('href')).toBe('/settings/api_access');
    expect(screen.queryByRole('button', { name: 'api_keys.revoke' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'key_permissions.button' })).toBeNull();
  });

  it('shows the comparison code, or says the API is off, needs HTTPS or waits for the certificate', async () => {
    serve();
    show();
    // As the controller sends it: grouped, never rebuilt here.
    expect((await screen.findByText(CODE)).textContent).toBe(CODE);
    expect(screen.getByText('home_assistant.code_help')).toBeTruthy();
    expect(screen.getByText('192.168.1.50')).toBeTruthy();
    expect(screen.getByText('boneio.local')).toBeTruthy();
    expect(screen.queryByText('boneio')).toBeNull();
    expect(screen.getByText('home_assistant.no_cloud_name')).toBeTruthy();

    for (const [status, data, says] of [
      [404, { detail: 'Not Found' }, 'home_assistant.pairing_off'],
      [403, { code: 'https_required', detail: 'HTTPS only' }, 'home_assistant.pairing_https'],
      [503, { code: 'ca_not_ready', detail: 'later' }, 'home_assistant.pairing_not_ready'],
    ] as const) {
      cleanup();
      serve({ pairing: { status, data } });
      show();
      expect(await screen.findByText(says)).toBeTruthy();
      expect(screen.queryByText(CODE)).toBeNull();
    }
  });

  it('reads an answer that is not pairing details as an error, never as a trust to compare', async () => {
    for (const data of ['<!doctype html><html></html>', { trust: 'something else', code: CODE }, {}, null]) {
      cleanup();
      serve({ pairing: { status: 200, data } });
      show();
      expect(await screen.findByText('home_assistant.pairing_unreadable')).toBeTruthy();
      expect(screen.queryByText('home_assistant.trust_pinned')).toBeNull();
      expect(screen.queryByText('home_assistant.code_help')).toBeNull();
      expect(screen.queryByText(CODE)).toBeNull();
    }
  });

  it('says there is no code to compare when the controller serves its own certificate', async () => {
    serve({ pairing: { status: 200, data: { trust: 'hostname', ca: null, code: null } } });
    show();
    expect(await screen.findByText('home_assistant.trust_hostname')).toBeTruthy();
    expect(screen.queryByText('home_assistant.code_help')).toBeNull();
  });

  describe('pairing code', () => {
    const issued = (seconds = 600) => ({
      data: { code: 'HA-04106-1050r-3gg28a', expires_at: new Date(Date.now() + seconds * 1000).toISOString() },
    });

    it('asks for a code only when the button is pressed, then shows it large with a countdown', async () => {
      serve();
      post.mockResolvedValue(issued());
      show();
      const button = await screen.findByRole('button', { name: 'home_assistant.pair_button' });
      expect(post).not.toHaveBeenCalled();
      await userEvent.click(button);
      expect((await screen.findByText('HA-04106-1050r-3gg28a')).textContent).toBe('HA-04106-1050r-3gg28a');
      expect(post).toHaveBeenCalledWith('/api/native/pairing-code');
      expect(screen.getByText('home_assistant.pair_expires')).toBeTruthy();
      expect(screen.getByRole('button', { name: 'home_assistant.pair_new' })).toBeTruthy();
      // The comparison code stays, below, for clients that ask for a pasted key.
      expect(screen.getByText(CODE)).toBeTruthy();
      expect(screen.getByText('home_assistant.other_clients')).toBeTruthy();
    });

    it('copies the code and gives a new one on request', async () => {
      serve();
      post.mockResolvedValueOnce(issued()).mockResolvedValueOnce({
        data: { code: 'HA-22222-33333-444444', expires_at: new Date(Date.now() + 600000).toISOString() },
      });
      const writeText = vi.fn().mockResolvedValue(undefined);
      Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
      Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true });
      show();
      await userEvent.click(await screen.findByRole('button', { name: 'home_assistant.pair_button' }));
      await userEvent.click(await screen.findByRole('button', { name: 'api_keys.copy' }));
      expect(writeText).toHaveBeenCalledWith('HA-04106-1050r-3gg28a');
      await userEvent.click(screen.getByRole('button', { name: 'home_assistant.pair_new' }));
      expect(await screen.findByText('HA-22222-33333-444444')).toBeTruthy();
      expect(screen.queryByText('HA-04106-1050r-3gg28a')).toBeNull();
    });

    it('says the code expired once its time is up', async () => {
      serve();
      post.mockResolvedValue(issued(2));
      show();
      await userEvent.click(await screen.findByRole('button', { name: 'home_assistant.pair_button' }));
      await screen.findByText('HA-04106-1050r-3gg28a');
      expect(await screen.findByText('home_assistant.pair_expired', undefined, { timeout: 4000 })).toBeTruthy();
      expect(screen.queryByText('HA-04106-1050r-3gg28a')).toBeNull();
    });

    it('shows a refusal instead of a code', async () => {
      serve();
      post.mockImplementation(() => reject(403, { detail: 'Administrator only' }));
      show();
      await userEvent.click(await screen.findByRole('button', { name: 'home_assistant.pair_button' }));
      await waitFor(() => expect(document.body.textContent).toContain('Administrator only'));
      expect(screen.queryByText(/^HA-/)).toBeNull();
    });

    it('offers no button while the native API is off, and works with a certificate of the owner', async () => {
      serve({ pairing: { status: 404, data: { detail: 'Not Found' } } });
      show();
      await screen.findByText('home_assistant.pairing_off');
      expect(screen.queryByRole('button', { name: 'home_assistant.pair_button' })).toBeNull();

      cleanup();
      serve({ pairing: { status: 200, data: { trust: 'hostname', ca: null, code: null } } });
      show();
      expect(await screen.findByRole('button', { name: 'home_assistant.pair_button' })).toBeTruthy();
      expect(screen.queryByText('home_assistant.other_clients')).toBeNull();
    });

    it('polls for the key the code makes, then hides the code and says who paired', async () => {
      vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'], shouldAdvanceTime: true });
      try {
        serve();
        post.mockResolvedValue(issued());
        show();
        await userEvent.click(await screen.findByRole('button', { name: 'home_assistant.pair_button' }));
        await screen.findByText('HA-04106-1050r-3gg28a');
        const listCalls = () => get.mock.calls.filter(([url]) => url === '/api/api-keys').length;
        const before = listCalls();
        // Not yet: an older key does not count.
        get.mockImplementation((url: string) =>
          url === '/api/api-keys'
            ? Promise.resolve({ data: { keys: [{ id: 'k0', name: 'Old', scope: 'integration', created_at: '2020-01-01T00:00:00+00:00', last_used: '' }] } })
            : Promise.resolve({ data: { clients: [], config: {} } }),
        );
        await vi.advanceTimersByTimeAsync(3100);
        expect(listCalls()).toBeGreaterThan(before);
        expect(screen.getByText('HA-04106-1050r-3gg28a')).toBeTruthy();

        const created = new Date(Date.now() + 1000).toISOString();
        get.mockImplementation((url: string) =>
          url === '/api/api-keys'
            ? Promise.resolve({ data: { keys: [{ id: 'k9', name: 'HA salon', scope: 'integration', created_at: created, last_used: '' }] } })
            : Promise.resolve({ data: { clients: [], config: {} } }),
        );
        await vi.advanceTimersByTimeAsync(3100);
        await waitFor(() => expect(screen.queryByText('HA-04106-1050r-3gg28a')).toBeNull());
        expect(screen.getByText('home_assistant.paired')).toBeTruthy();
        // Polling has stopped with the code.
        const stopped = listCalls();
        await vi.advanceTimersByTimeAsync(10000);
        const after = listCalls();
        expect(after).toBeGreaterThanOrEqual(stopped);
        await vi.advanceTimersByTimeAsync(10000);
        expect(listCalls()).toBe(after);
      } finally {
        vi.useRealTimers();
      }
    });

    it('stops polling when the view goes away', async () => {
      vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'], shouldAdvanceTime: true });
      try {
        serve();
        post.mockResolvedValue(issued());
        const view = show();
        await userEvent.click(await screen.findByRole('button', { name: 'home_assistant.pair_button' }));
        await screen.findByText('HA-04106-1050r-3gg28a');
        view.unmount();
        const calls = get.mock.calls.length;
        await vi.advanceTimersByTimeAsync(10000);
        expect(get.mock.calls.length).toBe(calls);
      } finally {
        vi.useRealTimers();
      }
    });
  });
});

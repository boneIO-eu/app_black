// @vitest-environment jsdom
/**
 * Settings → API access: the controllers paired with this one, apart from the
 * agents and Home Assistant, and the code that pairs another.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import en from '@/locales/en/common.json';
import pl from '@/locales/pl/common.json';
import ApiKeysCard from './ApiKeysCard';

const get = vi.fn();
const post = vi.fn();
const del = vi.fn();
vi.mock('@/api/axios', () => ({
  default: {
    get: (...args: unknown[]) => get(...args),
    post: (...args: unknown[]) => post(...args),
    delete: (...args: unknown[]) => del(...args),
  },
}));
// One function for all renders, as the real one: the card loads again when it changes.
const t = (key: string) => key;
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t }) }));

const key = (id: string, name: string, scope: string, permissions = {}) => ({
  id, name, scope, owner: 'pawel', created_at: '2026-12-20T10:00:00+00:00', expires_at: '2027-12-20T10:00:00+00:00', last_used: '', permissions,
});
const garage = key('c1', 'Garage', 'controller', { control: true });
const attic = key('c2', 'Attic', 'controller', { control: false });
const CODE = 'BB-04106-1050r-3gg28a';

function serve(keys: unknown[], clients: unknown[] | null = []) {
  get.mockImplementation((url: string) => {
    if (url === '/api/api-keys') return Promise.resolve({ data: { keys } });
    if (url === '/api/native/clients' && clients) return Promise.resolve({ data: { clients } });
    return Promise.reject({ response: { status: 404, data: { detail: 'Not Found' } } });
  });
}
const card = async () => (await screen.findByText('paired_controllers.title')).closest('.stg-card') as HTMLElement;

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  del.mockReset().mockResolvedValue({ data: {} });
});
afterEach(() => cleanup());

describe('paired controllers', () => {
  it('lists them apart from agents and integrations, each with its connection', async () => {
    serve([garage, attic, key('r1', 'Agent', 'read'), key('i1', 'HA', 'integration')],
      [{ key_id: 'c1', address: '192.168.1.60', since: '2026-12-24T10:00:00+00:00' }]);
    render(<ApiKeysCard />);
    await screen.findByText('Garage');
    const own = await card();
    expect(within(own).getByText('Garage').closest('li')!.textContent).toContain('home_assistant.connected');
    expect(within(own).getByText('Attic').closest('li')!.textContent).toContain('home_assistant.not_connected');
    expect(own.textContent).toContain('paired_controllers.paired_since');
    expect(own.textContent).not.toContain('Agent');
    for (const group of ['agents', 'integrations']) {
      const section = screen.getByText(`api_keys.group_${group}`).closest('section')!;
      expect(section.textContent).not.toMatch(/Garage|Attic/);
    }
    expect(screen.getAllByText('Garage')).toHaveLength(1);
  });

  it('says there are no other keys when only controllers have one', async () => {
    serve([garage]);
    render(<ApiKeysCard />);
    await screen.findByText('Garage');
    expect(screen.getByText('api_keys.empty')).toBeTruthy();
  });

  it('revokes one after asking, and says so in this card', async () => {
    serve([garage]);
    render(<ApiKeysCard />);
    await screen.findByText('Garage');
    await userEvent.click(within(await card()).getByRole('button', { name: 'api_keys.revoke' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText('paired_controllers.revoke_detail')).toBeTruthy();
    await userEvent.click(within(dialog).getByRole('button', { name: 'api_keys.revoke' }));
    expect(del).toHaveBeenCalledWith('/api/api-keys/c1');
    await waitFor(async () => expect((await card()).textContent).toContain('api_keys.revoked'));
  });

  it('asks for a code for a controller, and lists the one that used it', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'], shouldAdvanceTime: true });
    try {
      serve([]);
      post.mockResolvedValue({ data: { code: CODE, expires_at: new Date(Date.now() + 600_000).toISOString() } });
      render(<ApiKeysCard />);
      await userEvent.click(await screen.findByRole('button', { name: 'paired_controllers.show_code' }));
      expect(await screen.findByText(CODE)).toBeTruthy();
      expect(post).toHaveBeenCalledWith('/api/native/pairing-code', { scope: 'controller' });
      expect(screen.getByText('home_assistant.pair_expires')).toBeTruthy();

      // A Home Assistant that pairs meanwhile is not who this code is for.
      const now = new Date(Date.now() + 1000).toISOString();
      serve([{ ...key('i9', 'HA', 'integration'), created_at: now }]);
      await vi.advanceTimersByTimeAsync(3100);
      expect(screen.getByText(CODE)).toBeTruthy();

      serve([{ ...garage, created_at: now }]);
      await vi.advanceTimersByTimeAsync(3100);
      await waitFor(() => expect(screen.queryByText(CODE)).toBeNull());
      expect(await screen.findByText('Garage')).toBeTruthy();
      expect((await card()).textContent).toContain('home_assistant.paired');
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows the connection of a controller just paired, which comes only later, and then stops asking', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'setTimeout', 'clearTimeout', 'Date'], shouldAdvanceTime: true });
    try {
      // The key it had before is still connected: that is not the new one.
      const before = { ...garage, id: 'c0' };
      const old = { key_id: 'c0', address: '192.168.1.60', since: '2026-12-24T10:00:00+00:00' };
      serve([before], [old]);
      post.mockResolvedValue({ data: { code: CODE, expires_at: new Date(Date.now() + 600_000).toISOString() } });
      render(<ApiKeysCard />);
      await userEvent.click(await screen.findByRole('button', { name: 'paired_controllers.show_code' }));
      await screen.findByText(CODE);
      const made = { ...garage, created_at: new Date(Date.now() + 1000).toISOString() };
      serve([before, made], [old]);
      await vi.advanceTimersByTimeAsync(3100);
      await waitFor(async () => expect(within(await card()).getAllByText('Garage')).toHaveLength(2));
      expect(screen.getAllByText('home_assistant.connected')).toHaveLength(1);

      serve([before, made], [old, { ...old, key_id: 'c1' }]);
      await vi.advanceTimersByTimeAsync(5100);
      await waitFor(() => expect(screen.getAllByText('home_assistant.connected')).toHaveLength(2));
      const asked = get.mock.calls.length;
      await vi.advanceTimersByTimeAsync(20_000);
      expect(get.mock.calls.length).toBe(asked);
    } finally {
      vi.useRealTimers();
    }
  });

  it('offers no code while the native API is off, and says why', async () => {
    serve([garage], null);
    render(<ApiKeysCard />);
    expect(await screen.findByText('home_assistant.pairing_off')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'paired_controllers.show_code' })).toBeNull();
    // The keys stay, so one can still be revoked.
    expect(screen.getByText('Garage')).toBeTruthy();
  });

  it('sets the one permission such a key has', async () => {
    serve([attic]);
    render(<ApiKeysCard />);
    await screen.findByText('Attic');
    await userEvent.click(within(await card()).getByRole('button', { name: 'key_permissions.button' }));
    const boxes = within(screen.getByRole('dialog')).getAllByRole('checkbox') as HTMLInputElement[];
    expect(boxes.map((b) => b.checked)).toEqual([false]);
    expect(screen.getByText('key_permissions.hints.control_controller')).toBeTruthy();
  });

  it('has its words in both languages, and an integration key is no longer for a controller', () => {
    for (const locale of [en, pl]) {
      expect(locale.api_keys.scope_controller).toBeTruthy();
      expect(locale.api_keys.scope_controller_hint).toBeTruthy();
      expect(locale.api_keys.scope_integration_hint).not.toContain('boneIO Black');
      expect(locale.api_keys.new.kind_integration_hint).not.toContain('boneIO Black');
      expect(Object.keys(locale.paired_controllers)).toEqual(Object.keys(en.paired_controllers));
    }
  });
});

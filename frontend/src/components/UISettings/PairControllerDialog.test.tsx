// @vitest-environment jsdom
/** Adding another controller over its API: finding it, its code, and what follows each refusal. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { PAIR_ERRORS } from '@/api/controllers';
import { CONFIG_SAVED_ELSEWHERE } from '@/components/canNodes';

const get = vi.fn();
const post = vi.fn();
vi.mock('@/api/axios', () => ({ default: { get: (...a: unknown[]) => get(...a), post: (...a: unknown[]) => post(...a) } }));
const t = (key: string, options?: Record<string, unknown>) => (options?.id || options?.address || options?.old ? `${key} ${options.id || options.address || options.old}` : key);
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t }) }));

import PairControllerDialog, { type PairTarget } from './PairControllerDialog';

const CODE = 'BB-04106-1050r-3gg28a';
const PAIR = '/api/remote-devices/pair-boneio';
const cellar = {
  serial: 'blk_abc123', name: 'Cellar', host: '192.168.1.50', port: 8443, api: true, https: true,
  configured: false, over_mqtt: null, paired: false,
};
const PAIRED = { saved: true, repaired: false, id: 'blk_abc123', name: 'Cellar', serial: 'blk_abc123', host: '192.168.1.50', port: 8443 };

function found(...devices: object[]) {
  get.mockImplementation((url: string) =>
    url === '/api/remote-devices/scan-boneio' ? Promise.resolve({ data: { devices } }) : Promise.reject(new Error(url)));
}
const refuse = (status: number, data: object) => post.mockRejectedValueOnce({ response: { status, data } });

const Where = () => <output data-testid="where">{useLocation().pathname + useLocation().search}</output>;
const onClose = vi.fn();
const onPaired = vi.fn();
const show = (target: PairTarget = {}) =>
  render(<MemoryRouter><Where /><PairControllerDialog open target={target} onClose={onClose} onPaired={onPaired} /></MemoryRouter>);

const field = (name: string) => screen.getByLabelText(`pair_controller.${name}`) as HTMLInputElement;
const button = (name: string) => screen.getByRole('button', { name }) as HTMLButtonElement;
const submit = async (code = CODE) => {
  await userEvent.clear(field('code'));
  await userEvent.type(field('code'), code);
  await userEvent.click(button('pair_controller.pair'));
};

beforeEach(() => {
  for (const mock of [get, post, onClose, onPaired]) mock.mockReset();
  found();
});
afterEach(() => cleanup());

describe('PairControllerDialog', () => {
  it('pairs with a controller found on the network, from the list to its first output', async () => {
    found(cellar);
    post.mockResolvedValue({ data: PAIRED });
    const saved = vi.fn();
    window.addEventListener(CONFIG_SAVED_ELSEWHERE, saved);
    show();
    await userEvent.click(await screen.findByRole('button', { name: 'pair_controller.pick: Cellar' }));
    expect(field('host').value).toBe('192.168.1.50');
    expect(document.activeElement).toBe(field('code'));
    await userEvent.type(field('code'), '  bb 04106 1050r 3gg28a ');
    await userEvent.type(field('name'), 'Piwnica');
    await userEvent.click(button('pair_controller.pair'));

    expect(post).toHaveBeenCalledWith(PAIR, { host: '192.168.1.50', port: 8443, code: 'bb 04106 1050r 3gg28a', name: 'Piwnica' }, expect.anything());
    // Longer than the controller may take, and than the panel's usual 5 s.
    expect(post.mock.calls[0][2].timeout).toBeGreaterThan(60_000);
    expect(await screen.findByText('pair_controller.added')).toBeTruthy();
    expect(onPaired).toHaveBeenCalledWith(PAIRED);
    // Only this entry, so the settings page keeps its unsaved edits and has none of its own.
    window.removeEventListener(CONFIG_SAVED_ELSEWHERE, saved);
    expect((saved.mock.calls[0][0] as CustomEvent).detail).toEqual({
      section: 'remote_devices',
      entries: [{
        id: 'blk_abc123', name: 'Cellar', protocol: 'boneio_api', device_type: 'boneio_black',
        boneio_api: { host: '192.168.1.50', port: 8443, serial: 'blk_abc123' },
      }],
    });

    await userEvent.click(button('remote_screen.add_output'));
    expect(screen.getByTestId('where').textContent).toBe('/settings/remote_outputs?add=blk_abc123');
    expect(onClose).toHaveBeenCalled();
  });

  it('takes an address typed by hand', async () => {
    post.mockResolvedValue({ data: PAIRED });
    show();
    await screen.findByText('pair_controller.none_found');
    await userEvent.type(field('host'), ' cellar.lan ');
    // At once: the field selects its text a frame after it gets the focus.
    fireEvent.change(field('port'), { target: { value: '443' } });
    await submit();
    expect(post).toHaveBeenCalledWith(PAIR, { host: 'cellar.lan', port: 443, code: CODE }, expect.anything());
  });

  it('sends nothing for a Home Assistant code and says which one it wants', async () => {
    show({ host: '192.168.1.50' });
    await submit('HA-04106-1050r-3gg28a');
    expect(await screen.findByText('pair_controller.errors.ha_code')).toBeTruthy();
    expect(post).not.toHaveBeenCalled();
    // Typing on takes the refusal away.
    await userEvent.type(field('code'), 'x');
    expect(screen.queryByText('pair_controller.errors.ha_code')).toBeNull();
  });

  it('says honestly that none was found, or that the search failed, and searches again', async () => {
    show();
    expect(screen.getByText('pair_controller.searching')).toBeTruthy();
    expect(await screen.findByText('pair_controller.none_found')).toBeTruthy();
    get.mockImplementation(() => Promise.reject(new Error('down')));
    await userEvent.click(button('pair_controller.search_again'));
    expect(await screen.findByText('pair_controller.search_failed')).toBeTruthy();
    found(cellar);
    await userEvent.click(button('pair_controller.search_again'));
    expect(await screen.findByText('Cellar')).toBeTruthy();
    expect(screen.queryByText('pair_controller.search_failed')).toBeNull();
  });

  it('says why a found one cannot be picked', async () => {
    const rows: [string, object, string][] = [
      ['a', { configured: true }, 'pair_controller.found_configured'],
      ['b', { over_mqtt: 'attic', paired: true }, 'pair_controller.found_over_mqtt attic'],
      ['c', { api: false }, 'pair_controller.found_api_off'],
      ['d', { https: false }, 'pair_controller.found_no_https'],
    ];
    found(...rows.map(([serial, more]) => ({ ...cellar, serial, name: `Name ${serial}`, ...more })));
    show();
    for (const [serial, , why] of rows) {
      const row = (await screen.findByText(`Name ${serial}`)).closest('li')!;
      expect(within(row).getByText(why)).toBeTruthy();
      expect(within(row).queryByRole('button')).toBeNull();
    }
  });

  it('adds one that is paired already without a code', async () => {
    found({ ...cellar, paired: true });
    post.mockResolvedValue({ data: PAIRED });
    show();
    await userEvent.click(await screen.findByRole('button', { name: 'pair_controller.add: Cellar' }));
    expect(post).toHaveBeenCalledWith(PAIR, { serial: 'blk_abc123' }, expect.anything());
    expect(await screen.findByText('pair_controller.added')).toBeTruthy();
  });

  it.each([...PAIR_ERRORS])('shows its own text for %s, and the English of the controller only where that adds the reason', async (code) => {
    show({ host: '192.168.1.50' });
    refuse(409, { code, detail: 'English' });
    await submit();
    expect(await screen.findByText(`pair_controller.errors.${code}`)).toBeTruthy();
    expect(!!screen.queryByText('English')).toBe(['not_saved', 'not_applied'].includes(code));
  });

  it('shows the words of the controller for a refusal it does not know', async () => {
    show({ host: '192.168.1.50' });
    refuse(500, { code: 'something_new', detail: 'The moon is full.' });
    await submit();
    expect(await screen.findByText('The moon is full.')).toBeTruthy();
  });

  it('tries again with the same code while its key is kept', async () => {
    show({ host: '192.168.1.50' });
    refuse(502, { code: 'unreachable', detail: '', key_kept: true });
    await submit();
    expect(await screen.findByText('pair_controller.key_kept')).toBeTruthy();
    post.mockResolvedValue({ data: PAIRED });
    await userEvent.click(button('pair_controller.retry'));
    expect(post.mock.calls[1]).toEqual(post.mock.calls[0]);
    expect(await screen.findByText('pair_controller.added')).toBeTruthy();
  });

  it('goes back to the only address a kept key is good at', async () => {
    show({ host: '192.168.1.99' });
    refuse(409, { code: 'other_address', detail: '', key_kept: true, host: 'cellar.example.com', port: 443 });
    await submit();
    expect(await screen.findByText('pair_controller.errors.other_address cellar.example.com:443')).toBeTruthy();
    expect([field('host').value, field('port').value]).toEqual(['cellar.example.com', '443']);
  });

  it('finishes with the serial once the key is stored', async () => {
    show({ host: '192.168.1.50' });
    refuse(500, { code: 'not_saved', detail: 'disk full', serial: 'blk_abc123' });
    await submit();
    post.mockResolvedValue({ data: PAIRED });
    const finish = await screen.findByRole('button', { name: 'pair_controller.finish' });
    expect(screen.getByText('disk full')).toBeTruthy();
    // The code is spent and the key stored: nothing there to change any more.
    expect([field('host').disabled, field('code').disabled]).toEqual([true, true]);
    expect(document.activeElement).toBe(finish);
    await userEvent.click(finish);
    expect(post).toHaveBeenLastCalledWith(PAIR, { serial: 'blk_abc123' }, expect.anything());
  });

  it.each([
    ['another pairing is under way', { response: { data: { code: 'busy', detail: 'Busy there.' } } }],
    ['nothing answers', new Error('timeout')],
  ])('still finishes with the serial after %s: the code is spent', async (_, second) => {
    show({ host: '192.168.1.50' });
    refuse(500, { code: 'not_applied', detail: '', serial: 'blk_abc123' });
    await submit();
    post.mockRejectedValueOnce(second);
    // Its own words are said already: not again in English.
    await userEvent.click(await screen.findByRole('button', { name: 'pair_controller.finish' }));
    post.mockResolvedValue({ data: PAIRED });
    await waitFor(() => expect(button('pair_controller.finish').disabled).toBe(false));
    expect(screen.queryByText('Busy there.')).toBeNull();
    await userEvent.click(button('pair_controller.finish'));
    expect(post).toHaveBeenCalledTimes(3);
    expect(post).toHaveBeenLastCalledWith(PAIR, { serial: 'blk_abc123' }, expect.anything());
  });

  it('wants a code again once the key is gone', async () => {
    found({ ...cellar, paired: true });
    show();
    refuse(404, { code: 'not_paired', detail: '' });
    await userEvent.click(await screen.findByRole('button', { name: 'pair_controller.add: Cellar' }));
    expect(await screen.findByText('pair_controller.errors.not_paired')).toBeTruthy();
    expect(field('code').disabled).toBe(false);
    expect(button('pair_controller.pair')).toBeTruthy();
  });

  it('takes in the device that was written before the reload failed', async () => {
    const entry = { id: 'cellar', protocol: 'boneio_api', boneio_api: { host: 'h', serial: 'blk_abc123' } };
    const saved = vi.fn();
    window.addEventListener(CONFIG_SAVED_ELSEWHERE, saved);
    get.mockResolvedValue({ data: { config: { remote_devices: [{ id: 'x' }, entry] } } });
    show({ host: '192.168.1.50' });
    refuse(500, { code: 'not_applied', detail: 'why', serial: 'blk_abc123' });
    await submit();
    await waitFor(() => expect(saved).toHaveBeenCalled());
    window.removeEventListener(CONFIG_SAVED_ELSEWHERE, saved);
    expect((saved.mock.calls[0][0] as CustomEvent).detail).toEqual({ section: 'remote_devices', entries: [entry] });
  });

  it('names the MQTT entry in the way, and does not offer to send the same again', async () => {
    show({ host: '192.168.1.50' });
    refuse(409, { code: 'configured_over_mqtt', detail: '', id: 'attic', serial: 'blk_abc123' });
    await submit();
    expect(await screen.findByText('pair_controller.errors.configured_over_mqtt attic')).toBeTruthy();
    expect(button('pair_controller.pair').disabled).toBe(true);
  });

  it('has a text of its own for no answer at all', async () => {
    show({ host: '192.168.1.50' });
    post.mockRejectedValueOnce(new Error('timeout of 90000ms exceeded'));
    await submit();
    expect(await screen.findByText('pair_controller.errors.no_answer')).toBeTruthy();
    expect(field('code').value).toBe(CODE);
  });

  it('pairs again at the address it is given', async () => {
    const saved = vi.fn();
    window.addEventListener(CONFIG_SAVED_ELSEWHERE, saved);
    post.mockResolvedValue({ data: { ...PAIRED, repaired: true } });
    show({ host: '10.0.0.4', port: 444, again: { serial: 'BLKabc123', name: 'Cellar' } });
    await waitFor(() => expect(document.activeElement).toBe(field('code')));
    await submit();
    expect(post).toHaveBeenCalledWith(PAIR, { host: '10.0.0.4', port: 444, code: CODE }, expect.anything());
    expect(await screen.findByText('pair_controller.repaired')).toBeTruthy();
    // It is on the page, maybe under an ID changed there and not saved: not a second time.
    window.removeEventListener(CONFIG_SAVED_ELSEWHERE, saved);
    expect(saved).not.toHaveBeenCalled();
    // The key it had stays valid there: a person revokes it.
    expect(screen.getByText('pair_controller.old_key')).toBeTruthy();
    expect(screen.queryByText(/pair_controller\.replaced/)).toBeNull();
  });

  describe('pairing again with a controller that has moved', () => {
    const again = { serial: 'BLKabc123', name: 'Cellar' };
    /** The search answers when told. */
    const searching = (...devices: object[]) => {
      let answer!: () => void;
      get.mockImplementation(() => new Promise((resolve) => { answer = () => resolve({ data: { devices } }); }));
      return () => act(async () => answer());
    };
    const moved = (address: string) => screen.queryByText(`pair_controller.moved ${address}`);
    const use = () => screen.queryByRole('button', { name: 'pair_controller.use_address' });

    it('puts in where it is now, found while the dialog can be used already', async () => {
      const answer = searching({ ...cellar, serial: 'other', host: '10.0.0.9' }, { ...cellar, host: '10.0.0.7', port: 444 });
      show({ host: '10.0.0.4', port: 8443, again });
      expect(button('pair_controller.pair').disabled).toBe(false);
      await answer();
      expect([field('host').value, field('port').value]).toEqual(['10.0.0.7', '444']);
      expect(moved('10.0.0.7:444')).toBeTruthy();
      expect(use()).toBeNull();
    });

    it('only offers it once the person has typed an address', async () => {
      const answer = searching({ ...cellar, host: '10.0.0.7' });
      show({ host: '10.0.0.4', port: 8443, again });
      await userEvent.type(field('host'), '2');
      await answer();
      expect(field('host').value).toBe('10.0.0.42');
      expect(moved('10.0.0.7:8443')).toBeTruthy();
      await userEvent.click(use()!);
      expect(field('host').value).toBe('10.0.0.7');
      expect(use()).toBeNull();
      expect(document.activeElement).toBe(field('code'));
    });

    it('only offers it in place of a name, which may be what its certificate is for', async () => {
      const answer = searching({ ...cellar, host: '10.0.0.7' });
      show({ host: 'cellar.example.com', port: 443, again });
      await answer();
      expect(field('host').value).toBe('cellar.example.com');
      expect(use()).toBeTruthy();
    });

    it.each([
      ['it is where the form says', { addresses: [{ host: '10.0.0.7', port: 8443 }, { host: '10.0.0.4', port: 8443 }] }],
      ['it announces no HTTPS', { https: false }],
      ['another one was found', { serial: 'blk_other' }],
    ])('says nothing when %s', async (_, more) => {
      const answer = searching({ ...cellar, host: '10.0.0.7', ...more });
      show({ host: '10.0.0.4', port: 8443, again });
      await answer();
      expect(field('host').value).toBe('10.0.0.4');
      expect(screen.queryByText(/pair_controller\.moved/)).toBeNull();
    });

    it('leaves the address alone while pairing is under way', async () => {
      const answer = searching({ ...cellar, host: '10.0.0.7' });
      show({ host: '10.0.0.4', port: 8443, again });
      post.mockImplementationOnce(() => new Promise(() => {}));
      await submit();
      await answer();
      expect(field('host').value).toBe('10.0.0.4');
    });
  });

  it.each([
    ['at once', false],
    // Written the first time, so finishing finds the entry that is there: still not the old device.
    ['after finishing', true],
  ])('says what to do when another controller answers in place of the one paired again, %s', async (_, finished) => {
    show({ host: '10.0.0.4', again: { serial: 'blk_old', name: 'Old cellar' } });
    if (finished) refuse(500, { code: 'not_applied', detail: '', serial: 'blk_abc123' });
    else post.mockResolvedValueOnce({ data: PAIRED });
    await submit();
    if (finished) {
      post.mockResolvedValueOnce({ data: { ...PAIRED, repaired: true } });
      await userEvent.click(await screen.findByRole('button', { name: 'pair_controller.finish' }));
    }
    expect(await screen.findByText('pair_controller.replaced Old cellar')).toBeTruthy();
    expect(screen.queryByText('pair_controller.repaired')).toBeNull();
    expect(screen.queryByText('pair_controller.old_key')).toBeNull();
  });

  it('calls a device added, not paired again, when the first try had written it', async () => {
    show({ host: '192.168.1.50' });
    refuse(500, { code: 'not_applied', detail: '', serial: 'blk_abc123' });
    await submit();
    post.mockResolvedValueOnce({ data: { ...PAIRED, repaired: true } });
    await userEvent.click(await screen.findByRole('button', { name: 'pair_controller.finish' }));
    expect(await screen.findByText('pair_controller.added')).toBeTruthy();
    expect(screen.queryByText('pair_controller.old_key')).toBeNull();
  });

  it('stays open while pairing, and leaves the code nowhere', async () => {
    const said = (['log', 'warn', 'error', 'debug', 'info'] as const).map((m) => vi.spyOn(console, m).mockImplementation(() => {}));
    show({ host: '192.168.1.50' });
    let fail!: (e: unknown) => void;
    post.mockImplementationOnce((_url, body) => new Promise((_, reject) => { fail = () => reject({ config: { data: body }, response: { data: { code: 'wrong_code' } } }); }));
    await submit();
    await userEvent.keyboard('{Escape}');
    expect(onClose).not.toHaveBeenCalled();
    fail(null);
    await screen.findByText('pair_controller.errors.wrong_code');
    expect(JSON.stringify(said.map((s) => s.mock.calls))).not.toContain('04106');
    expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain('04106');
    expect(screen.getByTestId('where').textContent + window.location.href).not.toContain('04106');
    said.forEach((s) => s.mockRestore());
    await userEvent.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalled();
  });
});

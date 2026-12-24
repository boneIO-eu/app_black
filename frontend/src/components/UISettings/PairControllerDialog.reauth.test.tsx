// @vitest-environment jsdom
/**
 * Pairing wants the password typed recently: the prompt opens over the dialog,
 * and the code typed before it goes out once the password is confirmed. With
 * the panel's own axios and prompt, only the network replaced.
 */
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AxiosError, type InternalAxiosRequestConfig } from 'axios';
import { MemoryRouter } from 'react-router-dom';
import axios from '@/api/axios';
import ReauthDialog from '../ReauthDialog';
import PairControllerDialog from './PairControllerDialog';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('../../hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('../../hooks/useAuth', () => ({ useAuth: () => ({ username: 'pawel' }) }));

const CODE = 'BB-04106-1050r-3gg28a';
const PAIRED = { repaired: false, id: 'cellar', name: 'Cellar', serial: 'blk_a', host: '192.168.1.50', port: 8443 };

afterEach(() => cleanup());

/** The network: pairing is refused until the password was confirmed. */
function network() {
  const pairings: unknown[] = [];
  let confirmed = false;
  axios.defaults.adapter = async (config: InternalAxiosRequestConfig) => {
    const answer = (status: number, data: unknown) => {
      const response = { status, data, statusText: '', headers: {}, config };
      if (status < 400) return response;
      throw new AxiosError('refused', undefined, config, null, response);
    };
    if (config.url === '/api/auth/confirm') {
      confirmed = true;
      return answer(200, { token: 'fresh' });
    }
    if (config.url === '/api/remote-devices/pair-boneio') {
      if (!confirmed) return answer(403, { code: 'reauth_required', detail: 'Type the password.' });
      pairings.push(JSON.parse(config.data as string));
      return answer(200, PAIRED);
    }
    return answer(404, {});
  };
  return pairings;
}

const show = (onClose = vi.fn()) => {
  render(<MemoryRouter><ReauthDialog /><PairControllerDialog open target={{ host: '192.168.1.50' }} onClose={onClose} onPaired={vi.fn()} /></MemoryRouter>);
  return onClose;
};
const askToPair = async () => {
  await userEvent.type(screen.getByLabelText('pair_controller.code'), CODE);
  await userEvent.click(screen.getByRole('button', { name: 'pair_controller.pair' }));
  return screen.findByLabelText('reauth.password_for');
};

it('keeps the code across the password prompt and pairs with it', async () => {
  const pairings = network();
  const onClose = show();
  await userEvent.type(await askToPair(), 'secret');
  await userEvent.click(screen.getByRole('button', { name: 'reauth.confirm' }));
  expect(await screen.findByText('pair_controller.added')).toBeTruthy();
  expect(pairings).toEqual([{ host: '192.168.1.50', port: 8443, code: CODE }]);
  expect(onClose).not.toHaveBeenCalled();
});

it('still has the code when the prompt is dismissed, and says why nothing happened', async () => {
  const pairings = network();
  const onClose = show();
  await askToPair();
  await userEvent.keyboard('{Escape}');
  expect(await screen.findByText('reauth.cancelled')).toBeTruthy();
  await waitFor(() => expect((screen.getByLabelText('pair_controller.code') as HTMLInputElement).value).toBe(CODE));
  expect(onClose).not.toHaveBeenCalled();
  expect(pairings).toEqual([]);
});

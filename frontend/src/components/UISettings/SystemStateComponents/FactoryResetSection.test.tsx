// @vitest-environment jsdom
/** A restored backup is taken on at the restart, so the panel asks for one. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import FactoryResetSection from './FactoryResetSection';

const post = vi.fn();
const get = vi.fn();

vi.mock('@/api/axios', () => ({
  default: { get: (...args: unknown[]) => get(...args), post: (...args: unknown[]) => post(...args) },
}));
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

const backups = [{ path: '/backups/1', timestamp: '20260101_000000', file_count: 1 }];

beforeEach(() => {
  post.mockReset();
  get.mockImplementation((url: string) =>
    Promise.resolve({ data: url.endsWith('config_backups') ? { backups } : {} }),
  );
});
afterEach(cleanup);

async function restore(answer: object) {
  post.mockResolvedValue({ data: answer });
  const onRestartRequired = vi.fn();
  render(<FactoryResetSection onRestartRequired={onRestartRequired} />);
  await userEvent.click(screen.getByText('device_management.config_backups'));
  await userEvent.click(await screen.findByRole('button', { name: 'device_management.restore' }));
  return onRestartRequired;
}

describe('FactoryResetSection', () => {
  it('asks for a restart after a backup is restored', async () => {
    const onRestartRequired = await restore({ status: 'success', restart_required: true });
    await waitFor(() => expect(onRestartRequired).toHaveBeenCalled());
    expect(screen.queryByText('device_management.states_not_restored')).toBeNull();
  });

  it('says when the states were not restored', async () => {
    await restore({ status: 'success', restart_required: true, states_restored: false });
    expect(await screen.findByText('device_management.states_not_restored')).toBeTruthy();
  });

  it('asks for nothing when the restore fails', async () => {
    const onRestartRequired = await restore({ status: 'error', message: 'No YAML files found in backup' });
    expect(await screen.findByText('No YAML files found in backup')).toBeTruthy();
    expect(onRestartRequired).not.toHaveBeenCalled();
  });
});

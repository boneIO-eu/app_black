// @vitest-environment jsdom
/**
 * SystemState draws one of three Settings sections. Each asks the controller
 * only for what it shows: the update check (a GitHub fetch on the controller)
 * and the version list belong to "update", the hardware errors to their own
 * section, and the tools section needs neither.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import axios from '@/api/axios';
import SystemState, { type SystemSection } from '../SystemState';

vi.mock('@/api/axios', () => ({
  default: { get: vi.fn(async () => ({ data: {} })), post: vi.fn(async () => ({ data: {} })) },
}));
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (k: string) => k, language: 'en' }) }));
vi.mock('../SystemStateComponents/OsUpdateCard', () => ({ OsUpdateCard: () => null }));
vi.mock('../SystemStateComponents/CaddyUpdateCard', () => ({ CaddyUpdateCard: () => null }));
vi.mock('../SystemStateComponents/ProxySwitchCard', () => ({ ProxySwitchCard: () => null }));
vi.mock('../SelfTest', () => ({ default: () => null }));

const WATCHED = ['/api/check_update', '/api/update/available_versions', '/api/hardware/errors'];

async function fetchedBy(section: SystemSection): Promise<string[]> {
  vi.mocked(axios.get).mockClear();
  render(
    <MemoryRouter>
      <SystemState section={section} />
    </MemoryRouter>,
  );
  // Let the mount effects run and their requests start.
  await waitFor(() => new Promise((r) => setTimeout(r, 20)));
  return vi.mocked(axios.get).mock.calls.map(([url]) => url as string).filter((url) => WATCHED.includes(url)).sort();
}

describe('SystemState requests per section', () => {
  afterEach(cleanup);

  it('update asks for the update check and the versions', async () => {
    expect(await fetchedBy('update')).toEqual(['/api/check_update', '/api/update/available_versions']);
  });

  it('hardware errors asks for the errors only', async () => {
    expect(await fetchedBy('hardware_errors')).toEqual(['/api/hardware/errors']);
  });

  it('tools asks for none of them', async () => {
    expect(await fetchedBy('tools')).toEqual([]);
  });
});

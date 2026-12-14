// @vitest-environment jsdom
/**
 * The API keys card: making an integration key for the controller's own API,
 * which lasts a year unless the person picks otherwise and has no use for the
 * MCP connection snippet.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import ApiKeysCard from './ApiKeysCard';

const get = vi.fn();
const post = vi.fn();

vi.mock('@/api/axios', () => ({
  default: {
    get: (...args: unknown[]) => get(...args),
    post: (...args: unknown[]) => post(...args),
    delete: vi.fn(),
  },
}));

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

const integrationKey = {
  id: 'a1b2c3d4',
  name: 'Home Assistant',
  owner: 'pawel',
  scope: 'integration',
  created_at: '2026-12-11T10:00:00+00:00',
  expires_at: '2027-12-11T10:00:00+00:00',
  last_used: '',
  permissions: { control: true, system: true, areas: true, area_names: true, names: false },
};

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  get.mockResolvedValue({ data: { keys: [] } });
  post.mockResolvedValue({ data: { secret: 'boneio_pat_secret', key: integrationKey } });
});
afterEach(() => {
  cleanup();
});

const scopeSelect = () => screen.getAllByRole('combobox')[0] as HTMLSelectElement;
const daysSelect = () => screen.getAllByRole('combobox')[1] as HTMLSelectElement;

async function make(name: string) {
  await userEvent.type(screen.getByPlaceholderText('api_keys.name_placeholder'), name);
  await userEvent.click(screen.getByText('api_keys.create_button'));
  await screen.findByText('boneio_pat_secret');
}

describe('ApiKeysCard', () => {
  it('makes an integration key for a year', async () => {
    render(<ApiKeysCard />);
    await screen.findByText('api_keys.empty');
    await userEvent.selectOptions(scopeSelect(), 'integration');
    expect(daysSelect().value).toBe('365');
    expect(screen.getByText('api_keys.scope_integration_hint')).toBeTruthy();
    await make('Home Assistant');
    expect(post).toHaveBeenCalledWith('/api/api-keys', { name: 'Home Assistant', scope: 'integration', days: 365 });
  });

  it('keeps the lifetime the person picks for an integration key', async () => {
    render(<ApiKeysCard />);
    await screen.findByText('api_keys.empty');
    await userEvent.selectOptions(scopeSelect(), 'integration');
    await userEvent.selectOptions(daysSelect(), '90');
    await make('Home Assistant');
    expect(post).toHaveBeenCalledWith('/api/api-keys', { name: 'Home Assistant', scope: 'integration', days: 90 });
  });

  it('offers no MCP snippet for an integration key, as it cannot reach MCP', async () => {
    render(<ApiKeysCard />);
    await screen.findByText('api_keys.empty');
    await userEvent.selectOptions(scopeSelect(), 'integration');
    await make('Home Assistant');
    expect(screen.queryByText('api_keys.mcp_title')).toBeNull();
  });

  it('still offers the MCP snippet for a read key', async () => {
    render(<ApiKeysCard />);
    await screen.findByText('api_keys.empty');
    await make('Claude');
    expect(post).toHaveBeenCalledWith('/api/api-keys', { name: 'Claude', scope: 'read', days: 30 });
    expect(screen.getByText('api_keys.mcp_title')).toBeTruthy();
  });

  it('names the kind of an integration key in the list', async () => {
    get.mockResolvedValue({ data: { keys: [integrationKey] } });
    render(<ApiKeysCard />);
    await waitFor(() => expect(screen.getByText('Home Assistant')).toBeTruthy());
    expect(screen.getAllByText('api_keys.scope_integration').length).toBeGreaterThan(0);
  });

  it('shows what a key may not do and a Permissions button for it, but none for a read key', async () => {
    get.mockResolvedValue({
      data: { keys: [integrationKey, { ...integrationKey, id: 'r1', name: 'Reader', scope: 'read', permissions: {} }] },
    });
    render(<ApiKeysCard />);
    await screen.findByText('Home Assistant');
    expect(screen.getByText('key_permissions.fields.names: key_permissions.off')).toBeTruthy();
    expect(screen.getAllByText('key_permissions.button')).toHaveLength(1);
  });
});

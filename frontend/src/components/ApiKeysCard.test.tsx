// @vitest-environment jsdom
/**
 * The API keys card: making an integration key for the controller's own API,
 * which lasts a year unless the person picks otherwise and has no use for the
 * MCP connection snippet.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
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
    expect(post).toHaveBeenCalledWith('/api/api-keys', {
      name: 'Home Assistant',
      scope: 'integration',
      days: 365,
      permissions: { control: true, alarm: true, system: true, areas: true, area_names: true, names: false },
    });
  });

  it('sets a write key\'s permissions in the same form, all on at first', async () => {
    render(<ApiKeysCard />);
    await screen.findByText('api_keys.empty');
    expect(screen.queryByText('key_permissions.fields.names')).toBeNull();
    await userEvent.selectOptions(scopeSelect(), 'write');
    const names = screen.getByText('key_permissions.fields.names').closest('label')!.querySelector('input')!;
    expect(names.checked).toBe(true);
    await userEvent.click(names);
    await make('Agent');
    expect(post).toHaveBeenCalledWith('/api/api-keys', {
      name: 'Agent', scope: 'write', days: 30, permissions: { control: true, areas: true, names: false },
    });
  });

  it('keeps the lifetime the person picks for an integration key', async () => {
    render(<ApiKeysCard />);
    await screen.findByText('api_keys.empty');
    await userEvent.selectOptions(scopeSelect(), 'integration');
    await userEvent.selectOptions(daysSelect(), '90');
    await make('Home Assistant');
    expect(post).toHaveBeenCalledWith('/api/api-keys', expect.objectContaining({ scope: 'integration', days: 90 }));
  });

  it('offers the scopes grouped as agents and integrations', async () => {
    render(<ApiKeysCard />);
    await screen.findByText('api_keys.empty');
    const groups = [...scopeSelect().querySelectorAll('optgroup')].map((g) => [
      g.label, [...g.querySelectorAll('option')].map((o) => o.value),
    ]);
    expect(groups).toEqual([
      ['api_keys.group_agents', ['read', 'propose', 'write']],
      ['api_keys.group_integrations', ['integration']],
    ]);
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
    // Every permission in view as a chip, the one turned off marked so.
    expect(screen.getByLabelText('key_permissions.fields.names: key_permissions.off')).toBeTruthy();
    expect(screen.getByLabelText('key_permissions.fields.control: key_permissions.on')).toBeTruthy();
    expect(screen.getAllByText('key_permissions.button')).toHaveLength(1);
  });

  it('groups agents apart from integrations, shows who is connected and says when MCP is off', async () => {
    get.mockImplementation((url: string) =>
      Promise.resolve(
        url === '/api/native/clients'
          ? { data: { clients: [{ key_id: integrationKey.id, address: '192.168.1.20' }] } }
          : { data: { keys: [integrationKey, { ...integrationKey, id: 'w1', name: 'Agent', scope: 'write', permissions: {} }] } },
      ),
    );
    const onEnableMcp = vi.fn();
    render(<ApiKeysCard mcpEnabled={false} onEnableMcp={onEnableMcp} />);
    await screen.findByText('Agent');
    const agents = screen.getByText('api_keys.group_agents').closest('section')!;
    const integrations = screen.getByText('api_keys.group_integrations').closest('section')!;
    expect(agents.textContent).toContain('Agent');
    expect(integrations.textContent).toContain('Home Assistant');
    expect(integrations.textContent).toContain('api_keys.connected_from');
    expect(integrations.textContent).not.toContain('api_keys.mcp_off_notice');
    await userEvent.click(within(agents as HTMLElement).getByRole('button', { name: 'api_keys.mcp_turn_on' }));
    expect(onEnableMcp).toHaveBeenCalled();
  });
});

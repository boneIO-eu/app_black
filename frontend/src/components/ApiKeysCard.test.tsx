// @vitest-environment jsdom
/**
 * The API keys card and its dialog for a new key: who it is for, what it may
 * do, then a name and lifetime already filled in; the secret shown once.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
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
  del.mockReset();
  del.mockResolvedValue({ data: {} });
  get.mockResolvedValue({ data: { keys: [] } });
  post.mockResolvedValue({ data: { secret: 'boneio_pat_secret', key: integrationKey } });
});
afterEach(() => {
  cleanup();
});

const pick = (text: string) => userEvent.click(screen.getByText(text));
const daysSelect = () => screen.getByRole('combobox') as HTMLSelectElement;
const nameField = () => screen.getByPlaceholderText('api_keys.name_placeholder') as HTMLInputElement;

async function open() {
  render(<ApiKeysCard />);
  await screen.findByText('api_keys.empty');
  await userEvent.click(screen.getByRole('button', { name: 'api_keys.add_title' }));
}

async function make() {
  await userEvent.click(screen.getByText('api_keys.create_button'));
  await screen.findByText('boneio_pat_secret');
}

describe('ApiKeysCard', () => {
  it('asks who the key is for before what it may do, and only then its name', async () => {
    await open();
    expect(screen.queryByText('api_keys.new.what')).toBeNull();
    expect(screen.queryByPlaceholderText('api_keys.name_placeholder')).toBeNull();
    await pick('api_keys.new.kind_agent');
    expect(screen.getByText('api_keys.new.scope_write')).toBeTruthy();
    expect(screen.queryByText('api_keys.new.controller_note')).toBeNull();
    // Not before it is known what the key may do.
    expect(screen.queryByPlaceholderText('api_keys.name_placeholder')).toBeNull();
    expect((screen.getByText('api_keys.create_button') as HTMLButtonElement).disabled).toBe(true);
  });

  it('makes a Home Assistant key for a year, named already', async () => {
    await open();
    await pick('api_keys.new.kind_integration');
    // Another controller gets its key by pairing, never from here.
    expect(screen.getByText('api_keys.new.controller_note')).toBeTruthy();
    expect(daysSelect().value).toBe('365');
    expect(nameField().value).toBe('api_keys.new.default_home_assistant');
    await make();
    expect(post).toHaveBeenCalledWith('/api/api-keys', {
      name: 'api_keys.new.default_home_assistant',
      scope: 'integration',
      days: 365,
      permissions: { control: true, alarm: true, system: true, areas: true, area_names: true, names: true },
    });
    // An integration key cannot reach MCP: no snippet for it.
    expect(screen.queryByText('api_keys.mcp_title')).toBeNull();
  });

  it('sets a write key\'s permissions in the same dialog, all on at first', async () => {
    await open();
    await pick('api_keys.new.kind_agent');
    await pick('api_keys.new.scope_write');
    const names = screen.getByText('key_permissions.fields.names').closest('label')!.querySelector('input')!;
    expect(names.checked).toBe(true);
    await userEvent.click(names);
    await make();
    expect(post).toHaveBeenCalledWith('/api/api-keys', {
      name: 'api_keys.new.default_agent', scope: 'write', days: 30, permissions: { control: true, areas: true, names: false },
    });
  });

  it('keeps a name and a lifetime the person picks', async () => {
    await open();
    await pick('api_keys.new.kind_agent');
    await pick('api_keys.new.scope_read');
    await userEvent.clear(nameField());
    await userEvent.type(nameField(), 'Garaż');
    await pick('api_keys.new.kind_integration');
    expect(nameField().value).toBe('Garaż');
    await userEvent.selectOptions(daysSelect(), '90');
    await make();
    expect(post).toHaveBeenCalledWith('/api/api-keys', expect.objectContaining({ name: 'Garaż', scope: 'integration', days: 90 }));
  });

  it('gives a read key the MCP snippet and no permissions', async () => {
    await open();
    await pick('api_keys.new.kind_agent');
    await pick('api_keys.new.scope_read');
    expect(screen.queryByText('key_permissions.fields.names')).toBeNull();
    await make();
    expect(post).toHaveBeenCalledWith('/api/api-keys', { name: 'api_keys.new.default_agent', scope: 'read', days: 30 });
    expect(screen.getByText('api_keys.mcp_title')).toBeTruthy();
    // Closing forgets the secret.
    await pick('api_keys.new.done');
    await waitFor(() => expect(screen.queryByText('boneio_pat_secret')).toBeNull());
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

  it('revokes a key only after its dialog is confirmed', async () => {
    get.mockResolvedValue({ data: { keys: [integrationKey] } });
    render(<ApiKeysCard />);
    await screen.findByText('Home Assistant');
    await userEvent.click(screen.getByRole('button', { name: 'api_keys.revoke' }));
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'common.cancel' }));
    expect(del).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: 'api_keys.revoke' }));
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'api_keys.revoke' }));
    expect(del).toHaveBeenCalledWith('/api/api-keys/a1b2c3d4');
  });
});

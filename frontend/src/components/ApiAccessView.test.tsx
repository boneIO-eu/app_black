// @vitest-environment jsdom
/** API access: the channel switches, the keys under them, and the CAN table saved from the same page. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import ApiAccessView from './ApiAccessView';

const get = vi.fn();
const put = vi.fn();

vi.mock('@/api/axios', () => ({
  default: {
    get: (...args: unknown[]) => get(...args),
    put: (...args: unknown[]) => put(...args),
    post: vi.fn(),
    delete: vi.fn(),
  },
}));
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

let config: Record<string, unknown>;

beforeEach(() => {
  config = { native_api: { enabled: true }, mcp: { enabled: false }, client_permissions: {} };
  get.mockReset();
  put.mockReset();
  get.mockImplementation((url: string) => {
    if (url === '/api/config') return Promise.resolve({ data: { config } });
    if (url === '/api/api-keys') {
      return Promise.resolve({ data: { keys: [{ id: 'w1', name: 'Agent', owner: 'pawel', scope: 'write', created_at: '', expires_at: '2027-01-01', last_used: '', permissions: {} }] } });
    }
    return Promise.reject({ response: { status: 404 } });
  });
  put.mockResolvedValue({ data: {} });
});
afterEach(() => cleanup());

const show = (props = {}) =>
  render(
    <MemoryRouter>
      <ApiAccessView {...props} />
    </MemoryRouter>,
  );

const toggle = (label: string) =>
  screen.getByText(label).closest('label')!.querySelector('input') as HTMLInputElement;

describe('ApiAccessView', () => {
  it('shows each channel as stored and the panel as always on', async () => {
    show();
    await waitFor(() => expect(toggle('api_access.native_label').checked).toBe(true));
    expect(toggle('api_access.mcp_label').checked).toBe(false);
    expect(screen.getByText('api_access.panel_help')).toBeTruthy();
    // The CAN card points to the help page about it.
    expect(screen.getByRole('link', { name: 'api_access.can_help' }).getAttribute('href')).toBe('api_access.can_help_url');
    // Agent keys say they do nothing while the server is off.
    expect(await screen.findByText('api_keys.mcp_off_notice')).toBeTruthy();
  });

  it('turns the MCP server on without a restart and tells the editor', async () => {
    const onSectionSaved = vi.fn();
    const onRestartRequired = vi.fn();
    show({ onSectionSaved, onRestartRequired });
    await waitFor(() => expect(toggle('api_access.mcp_label').disabled).toBe(false));
    await userEvent.click(toggle('api_access.mcp_label'));
    await waitFor(() => expect(put).toHaveBeenCalledWith('/api/config/mcp', { enabled: true }, expect.anything()));
    expect(onSectionSaved).toHaveBeenCalledWith('mcp');
    expect(onRestartRequired).not.toHaveBeenCalled();
    expect(await screen.findByText('api_access.mcp_on_saved')).toBeTruthy();
  });

  it('asks for a restart when the native API changes, and takes it back when put back', async () => {
    const onRestartRequired = vi.fn();
    show({ onRestartRequired });
    await waitFor(() => expect(toggle('api_access.native_label').checked).toBe(true));
    put.mockResolvedValueOnce({ data: { restart_required: true, restart_pending: true } });
    await userEvent.click(toggle('api_access.native_label'));
    await waitFor(() => expect(onRestartRequired).toHaveBeenLastCalledWith(true));
    expect(await screen.findByText('api_access.native_saved')).toBeTruthy();
    put.mockResolvedValueOnce({ data: { restart_pending: false } });
    await userEvent.click(toggle('api_access.native_label'));
    await waitFor(() => expect(onRestartRequired).toHaveBeenLastCalledWith(false));
    expect(await screen.findByText('api_access.native_back')).toBeTruthy();
  });

  it('saves the CAN table from its card only once something changed', async () => {
    show();
    const save = await screen.findByRole('button', { name: 'common.save' });
    expect((save as HTMLButtonElement).disabled).toBe(true);
    await userEvent.click(screen.getByLabelText('client_permissions.fields.control'));
    await userEvent.click(save);
    await waitFor(() =>
      expect(put).toHaveBeenCalledWith(
        '/api/config/client_permissions',
        { boneio_black: { control: false, names: false, areas: false } },
        expect.anything(),
      ),
    );
  });
});

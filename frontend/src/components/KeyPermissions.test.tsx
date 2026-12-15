// @vitest-environment jsdom
/** The permissions dialog of an API key: its fields by scope, what it sends, and what it shows when refused. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import KeyPermissionsButton, { permissionSummary } from './KeyPermissions';

const put = vi.fn();

vi.mock('@/api/axios', () => ({ default: { put: (...args: unknown[]) => put(...args) } }));
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

const HA = { control: true, alarm: true, system: true, areas: true, area_names: true, names: false };

beforeEach(() => {
  put.mockReset();
  put.mockResolvedValue({ data: {} });
});
afterEach(() => cleanup());

const box = (field: string) =>
  screen.getByText(`key_permissions.fields.${field}`).closest('label')!.querySelector('input') as HTMLInputElement;

describe('KeyPermissionsButton', () => {
  it('shows the fields of an integration key as they are', async () => {
    render(<KeyPermissionsButton keyId="k1" keyName="HA" scope="integration" permissions={HA} onSaved={vi.fn()} />);
    await userEvent.click(screen.getByText('key_permissions.button'));
    expect(box('control').checked).toBe(true);
    expect(box('names').checked).toBe(false);
    expect(screen.queryByText('key_permissions.fields.config')).toBeNull();
    // Grouped by kind of action: control and system together, the rest under organising.
    const control = screen.getByText('key_permissions.groups.control').closest('section')!;
    expect(control.textContent).toContain('key_permissions.fields.system');
    const organise = screen.getByText('key_permissions.groups.organise').closest('section')!;
    expect(organise.textContent).toContain('key_permissions.fields.names');
    expect(organise.textContent).not.toContain('key_permissions.fields.control');
  });

  it('shows the fields of a write key', async () => {
    render(<KeyPermissionsButton keyId="k2" keyName="Agent" scope="write" permissions={{ control: true, areas: true, names: true }} onSaved={vi.fn()} />);
    await userEvent.click(screen.getByText('key_permissions.button'));
    expect(box('names').checked).toBe(true);
    // Whether it saves is its scope's to say: no field for that.
    expect(screen.queryByText('key_permissions.fields.config')).toBeNull();
    expect(screen.queryByText('key_permissions.fields.system')).toBeNull();
  });

  it('has no button for a key that only reads or proposes', () => {
    render(<KeyPermissionsButton keyId="k3" keyName="R" scope="read" permissions={{}} onSaved={vi.fn()} />);
    expect(screen.queryByText('key_permissions.button')).toBeNull();
  });

  it('saves the whole set for this key and tells the list to load again', async () => {
    const onSaved = vi.fn();
    render(<KeyPermissionsButton keyId="k1" keyName="HA" scope="integration" permissions={HA} onSaved={onSaved} />);
    await userEvent.click(screen.getByText('key_permissions.button'));
    await userEvent.click(box('names'));
    await userEvent.click(box('control'));
    await userEvent.click(screen.getByText('common.save'));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(put).toHaveBeenCalledWith('/api/api-keys/k1/permissions', {
      permissions: { control: false, alarm: true, system: true, areas: true, area_names: true, names: true },
    });
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('keeps the dialog open and says why when the controller refuses', async () => {
    put.mockRejectedValue({ response: { data: { detail: 'nope' } } });
    const onSaved = vi.fn();
    render(<KeyPermissionsButton keyId="k1" keyName="HA" scope="integration" permissions={HA} onSaved={onSaved} />);
    await userEvent.click(screen.getByText('key_permissions.button'));
    await userEvent.click(box('names'));
    await userEvent.click(screen.getByText('common.save'));
    await screen.findByText('nope');
    expect(onSaved).not.toHaveBeenCalled();
    expect(screen.getByRole('dialog')).toBeTruthy();
  });

  it('offers Save only once something changed, and closes with the X', async () => {
    render(<KeyPermissionsButton keyId="k1" keyName="HA" scope="integration" permissions={HA} onSaved={vi.fn()} />);
    await userEvent.click(screen.getByText('key_permissions.button'));
    const save = screen.getByText('common.save').closest('button')!;
    expect(save.disabled).toBe(true);
    await userEvent.click(box('names'));
    expect(save.disabled).toBe(false);
    // Back to how it was stored: nothing to save again.
    await userEvent.click(box('names'));
    expect(save.disabled).toBe(true);
    await userEvent.click(screen.getByRole('button', { name: 'Close' }));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('shows the alarm as a field of its own under control', async () => {
    render(<KeyPermissionsButton keyId="k1" keyName="HA" scope="integration" permissions={{ ...HA, alarm: false }} onSaved={vi.fn()} />);
    await userEvent.click(screen.getByText('key_permissions.button'));
    expect(box('alarm').checked).toBe(false);
    expect(box('control').checked).toBe(true);
    const control = screen.getByText('key_permissions.groups.control').closest('section')!;
    expect(control.textContent).toContain('key_permissions.fields.alarm');
  });

  it('summarises what is off, or that nothing is', () => {
    const t = (key: string) => key;
    expect(permissionSummary(t, 'integration', HA)).toBe('key_permissions.fields.names: key_permissions.off');
    expect(permissionSummary(t, 'write', { control: true, areas: true, names: true })).toBe('key_permissions.summary_all');
    expect(permissionSummary(t, 'read', {})).toBeNull();
  });
});

// @vitest-environment jsdom
/** The table of what each kind of client may change: defaults, disabled cells, and what a click writes. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import ClientPermissionsForm from './ClientPermissionsForm';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

const cell = (row: string, client: string) =>
  screen.getByLabelText(`client_permissions.rows.${row}: client_permissions.clients.${client}`) as HTMLInputElement;

describe('ClientPermissionsForm', () => {
  afterEach(() => cleanup());

  it('shows the controller defaults when the section is not configured', () => {
    render(<ClientPermissionsForm data={undefined} onChange={vi.fn()} />);
    expect(cell('control', 'home_assistant').checked).toBe(true);
    expect(cell('system', 'home_assistant').checked).toBe(true);
    expect(cell('names', 'home_assistant').checked).toBe(false);
    expect(cell('names', 'mcp').checked).toBe(true);
    expect(cell('control', 'boneio_black').checked).toBe(true);
  });

  it('disables a cell the client has no field for, and the ones that wait for a signed CAN configuration', () => {
    render(<ClientPermissionsForm data={undefined} onChange={vi.fn()} />);
    expect(cell('system', 'mcp').disabled).toBe(true);
    expect(cell('config', 'home_assistant').disabled).toBe(true);
    expect(cell('area_names', 'mcp').disabled).toBe(true);
    expect(cell('names', 'boneio_black').disabled).toBe(true);
    expect(cell('areas', 'boneio_black').disabled).toBe(true);
    expect(cell('names', 'home_assistant').disabled).toBe(false);
    expect(screen.getAllByText('client_permissions.unavailable').length).toBeGreaterThan(0);
    expect(screen.getAllByText('client_permissions.needs_signing')).toHaveLength(2);
  });

  it('writes the whole table with the one change', () => {
    const onChange = vi.fn();
    render(<ClientPermissionsForm data={{ mcp: { names: false } }} onChange={onChange} />);
    fireEvent.click(cell('names', 'home_assistant'));
    expect(onChange).toHaveBeenLastCalledWith({
      home_assistant: { control: true, system: true, areas: true, area_names: true, names: true },
      mcp: { control: true, config: true, areas: true, names: false },
      boneio_black: { control: true, names: false, areas: false },
    });
  });

  it('greys the agent fields that need configuration while it is off', () => {
    render(<ClientPermissionsForm data={{ mcp: { config: false } }} onChange={vi.fn()} />);
    expect(cell('names', 'mcp').disabled).toBe(true);
    expect(cell('areas', 'mcp').disabled).toBe(true);
    expect(cell('control', 'mcp').disabled).toBe(false);
    expect(screen.getAllByText('client_permissions.needs_config')).toHaveLength(2);
  });

  it('says that MQTT is not covered and that a CAN sender can be forged', () => {
    render(<ClientPermissionsForm data={undefined} onChange={vi.fn()} />);
    expect(screen.getByText('client_permissions.scope_note')).toBeTruthy();
    expect(screen.getByText('client_permissions.can_note')).toBeTruthy();
  });
});

// @vitest-environment jsdom
/** The card for another boneIO Black over CAN: defaults, the fields that wait for signing, and what a click writes. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import ClientPermissionsForm from './ClientPermissionsForm';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

const field = (name: string) => screen.getByLabelText(`client_permissions.fields.${name}`) as HTMLInputElement;

describe('ClientPermissionsForm', () => {
  afterEach(() => cleanup());

  it('shows the defaults when the section is not configured', () => {
    render(<ClientPermissionsForm data={undefined} onChange={vi.fn()} />);
    expect(field('control').checked).toBe(true);
    expect(field('names').checked).toBe(false);
  });

  it('disables names and areas until a configuration sent over CAN is signed', () => {
    render(<ClientPermissionsForm data={undefined} onChange={vi.fn()} />);
    expect(field('names').disabled).toBe(true);
    expect(field('areas').disabled).toBe(true);
    expect(field('control').disabled).toBe(false);
    expect(screen.getAllByText('client_permissions.needs_signing')).toHaveLength(2);
  });

  it('writes the whole column with the one change', () => {
    const onChange = vi.fn();
    render(<ClientPermissionsForm data={undefined} onChange={onChange} />);
    fireEvent.click(field('control'));
    expect(onChange).toHaveBeenLastCalledWith({ boneio_black: { control: false, names: false, areas: false } });
  });

  it('says that MQTT is not covered and that a CAN sender can be forged', () => {
    render(<ClientPermissionsForm data={undefined} onChange={vi.fn()} />);
    expect(screen.getByText('client_permissions.scope_note')).toBeTruthy();
    expect(screen.getByText('client_permissions.can_note')).toBeTruthy();
  });
});

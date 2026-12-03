// @vitest-environment jsdom
/** A remote device on CAN is an Edge Input 4, named by its serial. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import RemoteDeviceForm from './RemoteDeviceForm';

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));

describe('RemoteDeviceForm - CAN', () => {
  afterEach(() => cleanup());

  it('asks for the serial and whether it is a module or a slave Black', async () => {
    const onChange = vi.fn();
    render(
      <RemoteDeviceForm
        data={{ id: 'ein4_hall', name: 'Hall', protocol: 'can', device_type: 'edge_input4', can: { serial: '' } }}
        onChange={onChange}
      />,
    );
    expect(screen.getByText('remote_devices.device_type')).toBeTruthy();
    expect(screen.getByText('remote_devices.can_black_hint')).toBeTruthy();
    const serial = screen.getByLabelText(/remote_devices\.can_serial/);
    await userEvent.type(serial, 'a');
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ can: { serial: 'a' } }));
  });
});

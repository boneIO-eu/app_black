// @vitest-environment jsdom
/** The device list of a remote output or cover action. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import RemoteDeviceSelect from './RemoteDeviceSelect';

vi.mock('@/components/ui/select', () => ({
  Select: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  SelectTrigger: () => null,
  SelectValue: () => null,
  SelectContent: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  SelectItem: ({ children }: { children: React.ReactNode }) => <div role="option">{children}</div>,
}));

describe('RemoteDeviceSelect', () => {
  afterEach(() => cleanup());

  it('offers a slave Black on CAN as CAN and leaves out an input module', () => {
    render(
      <RemoteDeviceSelect
        value=""
        onChange={vi.fn()}
        allRemoteDevices={[
          { id: 'ein4_hall', name: 'Hall', protocol: 'can', device_type: 'edge_input4' },
          { id: 'black_22fda742', name: 'Floor', protocol: 'can', device_type: 'boneio_black' },
          { id: 'salon', name: 'Salon', protocol: 'mqtt' },
          { id: 'cellar', name: 'Cellar', protocol: 'boneio_api' },
        ]}
      />,
    );
    const options = screen.getAllByRole('option').map((o) => o.textContent);
    expect(options).toEqual(['FloorCAN', 'SalonMQTT', 'CellarboneIO API']);
  });
});

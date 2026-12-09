// @vitest-environment jsdom
/** A found ESPHome device asks for its key first, and a pasted key reads it at once. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react';
import axios from '@/api/axios';
import RemoteDeviceForm from './RemoteDeviceForm';

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));
vi.mock('@/components/ui/select', () => ({
  Select: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  SelectTrigger: () => null,
  SelectValue: () => null,
  SelectContent: () => null,
  SelectItem: () => null,
}));

const found = {
  id: 'dimmer', name: 'Dimmer', protocol: 'esphome_api', device_type: 'esphome',
  esphome_api: { host: '10.0.0.5', port: 6053 },
};

describe('RemoteDeviceForm - ESPHome key', () => {
  afterEach(() => {
    cleanup();
    vi.mocked(axios.post).mockReset();
  });

  it('puts the cursor in the key field of a device not read yet', () => {
    const { container } = render(<RemoteDeviceForm data={found} onChange={vi.fn()} />);
    const fields = container.querySelectorAll('input[type="password"]');
    expect(document.activeElement).toBe(fields[fields.length - 1]);
  });

  it('reads the device as soon as the key is pasted, and keeps the key', async () => {
    vi.mocked(axios.post).mockResolvedValue({ data: { lights: [{ id: 'l1', name: 'L1', key: 1 }] } });
    const onChange = vi.fn();
    const { container } = render(<RemoteDeviceForm data={found} onChange={onChange} />);
    const fields = container.querySelectorAll('input[type="password"]');
    fireEvent.paste(fields[fields.length - 1], { clipboardData: { getData: () => ' a2V5 ' } });
    await waitFor(() => expect(onChange).toHaveBeenCalledTimes(2));
    expect(axios.post).toHaveBeenCalledWith('/api/remote-devices/discover-esphome',
      expect.objectContaining({ host: '10.0.0.5', encryption_key: 'a2V5' }));
    expect(onChange.mock.calls[0][0].esphome_api.encryption_key).toBe('a2V5');
    expect(onChange.mock.calls[1][0].esphome_api).toMatchObject({ encryption_key: 'a2V5', lights: [{ id: 'l1' }] });
  });
});

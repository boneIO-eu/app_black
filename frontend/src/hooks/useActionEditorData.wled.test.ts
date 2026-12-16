// @vitest-environment jsdom
/** WLED effects and palettes come from the controller's cache, asked for only when a WLED device is configured. */
import { describe, expect, it, vi } from 'vitest';
import axios from '@/api/axios';
import { enrichRemoteDevicesWithWled } from './useActionEditorData';

vi.mock('@/api/axios', () => ({ default: { get: vi.fn() } }));

describe('enrichRemoteDevicesWithWled', () => {
  it('adds the cached effects to a WLED device, by protocol or by its wled block', async () => {
    vi.mocked(axios.get).mockResolvedValue({
      data: { strip: { effects: ['Solid'], palettes: ['Default'] }, legacy: { segments: [{ id: 0 }] } },
    });
    const devices: Array<Record<string, unknown>> = [
      { id: 'strip', protocol: 'wled' },
      { id: 'legacy', wled: { host: '10.0.0.2' } },
    ];
    await enrichRemoteDevicesWithWled(devices);
    expect(devices[0].wled).toEqual({ effects: ['Solid'], palettes: ['Default'] });
    expect(devices[1].wled).toEqual({ host: '10.0.0.2', segments: [{ id: 0 }] });
  });

  it('asks nothing when no device is WLED', async () => {
    vi.mocked(axios.get).mockClear();
    const devices = [{ id: 'other', protocol: 'mqtt' }];
    await enrichRemoteDevicesWithWled(devices);
    expect(axios.get).not.toHaveBeenCalled();
    expect(devices).toEqual([{ id: 'other', protocol: 'mqtt' }]);
  });
});

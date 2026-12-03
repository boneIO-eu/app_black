// @vitest-environment jsdom
/** A slave Black on CAN: its outputs and covers come from the running master, not the config. */
import { describe, expect, it, vi } from 'vitest';
import axios from '@/api/axios';
import { enrichRemoteDevicesWithCan } from './useActionEditorData';
import { getDeviceCovers, getDeviceEntities } from '@/components/UISettings/ActionFields/helpers';

vi.mock('@/api/axios', () => ({ default: { get: vi.fn() } }));

describe('enrichRemoteDevicesWithCan', () => {
  it("offers a slave's outputs and covers in remote actions", async () => {
    vi.mocked(axios.get).mockResolvedValueOnce({
      data: {
        devices: [
          { id: 'salon', outputs: [{ id: 'hall', name: 'Światło hol', type: 'light' }],
            covers: [{ id: 'blind', name: 'Roleta', tilt: true }] },
          { id: 'can_11', outputs: [] },
        ],
      },
    });
    const devices = [
      { id: 'salon', protocol: 'can', device_type: 'boneio_black', can: { serial: 'cc123456' } },
      { id: 'other', protocol: 'mqtt', mqtt: { outputs: [{ id: 'x' }] } },
    ];
    await enrichRemoteDevicesWithCan(devices);
    expect(getDeviceEntities(devices[0] as never).map((o) => o.id)).toEqual(['hall']);
    expect(getDeviceCovers(devices[0] as never)).toEqual([{ id: 'blind', name: 'Roleta', supports_tilt: true }]);
    expect(getDeviceEntities(devices[1] as never).map((o) => o.id)).toEqual(['x']);
  });

  it('asks nothing when no device is on CAN', async () => {
    vi.mocked(axios.get).mockClear();
    await enrichRemoteDevicesWithCan([{ id: 'other', protocol: 'mqtt' }]);
    expect(axios.get).not.toHaveBeenCalled();
  });
});

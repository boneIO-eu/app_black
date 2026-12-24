// @vitest-environment jsdom
/** What a controller over its API has, kept up to date for every picker. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, renderHook, waitFor } from '@testing-library/react';
import type { RemoteDevice } from '@/components/UISettings/ActionFields/types';

const get = vi.fn();
vi.mock('@/api/axios', () => ({ default: { get: (...a: unknown[]) => get(...a) } }));

import { forgetLiveRemoteDevices } from '@/api/zigbee';
import { deviceOutputCandidates, draftDeviceOutput } from '@/components/UISettings/helpers/deviceEntries';
import { getDeviceCovers, remoteDeviceHasInputs, remoteDeviceHasOutputs } from '@/components/UISettings/ActionFields/helpers';
import { useWithLiveLists } from './useLiveLists';

const cellar = { id: 'cellar', name: 'Cellar', protocol: 'boneio_api' } as RemoteDevice;
const report = (more = {}) => ({
  id: 'cellar', protocol: 'boneio_api', link: 'connected',
  outputs: [{ id: 'water', name: 'Water', type: 'valve' }],
  covers: [{ id: 'gate', name: 'Gate', supports_tilt: false, supports_position: false }],
  inputs: [{ id: 'stairs', mode: 'event' }], ...more,
});

beforeEach(() => {
  forgetLiveRemoteDevices();
  get.mockReset().mockResolvedValue({ data: { devices: [report()] } });
});
afterEach(() => cleanup());

describe('useWithLiveLists', () => {
  it('gives a device added a moment ago what it has, once it is told', async () => {
    const devices = [cellar, { id: 'm', protocol: 'mqtt' } as RemoteDevice];
    const { result } = renderHook(() => useWithLiveLists(devices));
    await waitFor(() => expect(result.current[0]._link).toBe('connected'));
    expect(result.current[0]._inputs).toEqual([{ id: 'stairs', mode: 'event' }]);
    expect(result.current[1]).toBe(devices[1]);
    // The configuration itself stays as it is: a save must not see a change.
    expect(cellar).not.toHaveProperty('_link');
  });

  it('is the same array while nothing changed, though it is read again', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      const devices = [cellar];
      const { result } = renderHook(() => useWithLiveLists(devices));
      await vi.waitFor(() => expect(result.current[0]._link).toBe('connected'));
      const before = result.current;
      const asked = get.mock.calls.length;
      await vi.advanceTimersByTimeAsync(5000);
      expect(get.mock.calls.length).toBe(asked + 1);
      expect(result.current).toBe(before);
    } finally {
      vi.useRealTimers();
    }
  });

  it('asks nothing without such a controller', () => {
    const devices = [{ id: 'm', protocol: 'mqtt' } as RemoteDevice];
    const { result } = renderHook(() => useWithLiveLists(devices));
    expect(result.current).toBe(devices);
    expect(get).not.toHaveBeenCalled();
  });

  it('serves the pickers: a valve stays a valve, a cover without positions says so', async () => {
    const devices = [cellar];
    const { result } = renderHook(() => useWithLiveLists(devices));
    await waitFor(() => expect(result.current[0]._link).toBe('connected'));
    const [water] = deviceOutputCandidates(result.current, ['switch'], []);
    expect(draftDeviceOutput(water, [])).toMatchObject({ remote_source: 'boneio_api', output_id: 'water', output_type: 'valve' });
    expect(getDeviceCovers(result.current[0])).toEqual([{ id: 'gate', name: 'Gate', supports_tilt: false, supports_position: false }]);
  });
});

it.each([
  ['can', { _can_outputs: [{ id: 'water', type: 'valve' }] }],
  ['mqtt', { mqtt: { outputs: [{ id: 'water', type: 'valve' }] } }],
])('makes a valve entry for a valve picked in an action (%s)', (protocol, lists) => {
  const device = { id: 'd', protocol, ...lists } as unknown as RemoteDevice;
  const [water] = deviceOutputCandidates([device], ['switch'], []);
  expect(draftDeviceOutput(water, [])).toMatchObject({ remote_source: protocol, output_type: 'valve' });
});

it('may have outputs and inputs before anything was read from it', () => {
  expect(remoteDeviceHasOutputs(cellar)).toBe(true);
  expect(remoteDeviceHasInputs(cellar)).toBe(true);
});

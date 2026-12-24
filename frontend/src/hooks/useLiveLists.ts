import { useMemo } from 'react';
import { useLiveRemoteDevices } from '@/api/zigbee';
import type { RemoteDevice } from '@/components/UISettings/ActionFields/types';

/** What `/api/remote-devices/all` tells of a device whose configuration only says how to reach it. */
export interface ReportedLists {
  id: string;
  outputs?: unknown[];
  covers?: unknown[];
  inputs?: unknown[];
  link?: string;
}

/** Keep what a device reports on it, under keys a save strips. */
export function takeLists(device: RemoteDevice, reported: ReportedLists): RemoteDevice {
  const list = (value: unknown) => (Array.isArray(value) ? value : []);
  device._can_outputs = list(reported.outputs);
  device._can_covers = list(reported.covers);
  if (device.protocol === 'boneio_api') {
    device._inputs = list(reported.inputs);
    device._link = reported.link;
  }
  return device;
}

/**
 * The devices with what each controller used over its API has now.
 *
 * One just paired has nothing to pick from until it connects, and one that
 * answers again no longer has its lists from the store: they are read again
 * while the page is shown. The same array until something changes, and as
 * given without such a controller, or while not `enabled`, which then costs no
 * request.
 */
export function useWithLiveLists<T extends RemoteDevice>(devices: T[], enabled = true): T[] {
  // A section written by hand may be no list at all; every section's page is under this hook.
  const any = enabled && Array.isArray(devices) && devices.some((d) => d?.protocol === 'boneio_api');
  const { devices: live } = useLiveRemoteDevices(any ? 5000 : null);
  const reported = JSON.stringify(
    live
      .filter((d) => d.protocol === 'boneio_api')
      .map(({ id, outputs, covers, inputs, link }) => ({ id, outputs, covers, inputs, link })),
  );
  return useMemo(() => {
    const byId = new Map((JSON.parse(reported) as ReportedLists[]).map((d) => [d.id, d]));
    if (!any || byId.size === 0) return devices;
    return devices.map((d) => {
      const found = d?.protocol === 'boneio_api' ? byId.get(d.id) : undefined;
      return found ? (takeLists({ ...d }, found) as T) : d;
    });
  }, [devices, any, reported]);
}

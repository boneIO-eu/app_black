/**
 * Other boneIO Black controllers used over their native API: finding them,
 * pairing with one, and how each is reached
 * (`boneio/webui/routes/remote_pair.py`).
 *
 * The pairing code goes in the body of one request and nowhere else. A failed
 * request holds it too, so none is logged or shown: only `readPairFailure`
 * looks at one.
 */
import { useEffect, useState } from 'react';
import axios from '@/api/axios';
import { apiErrorMessage } from '@/api/errorMessage';
import { fetchConfig, forgetConfig, invalidateConfigCache } from '@/api/configCache';
import { forgetLiveRemoteDevices } from '@/api/zigbee';
import { CONFIG_SAVED_ELSEWHERE, type SavedEntries } from '@/components/canNodes';

/** Where the connection to a controller stands: `LinkState` of the server. */
export const LINK_STATES = [
  'connecting', 'connected', 'offline', 'not_paired', 'pair_again', 'certificate_changed', 'api_off', 'full', 'version',
] as const;
export type LinkState = (typeof LINK_STATES)[number];

/** The states only a new pairing ends. */
export const NEEDS_PAIRING: readonly string[] = ['not_paired', 'pair_again', 'certificate_changed'];

/** Every reason the controller refuses a pairing with, each with its text under `pair_controller.errors`. */
export const PAIR_ERRORS = [
  'invalid_request', 'not_a_controller_code', 'invalid_address', 'busy', 'not_paired', 'this_controller', 'wrong_code',
  'no_pairing_code', 'rate_limited', 'api_off', 'unreachable', 'certificate', 'full', 'version', 'not_ready',
  'key_refused', 'not_stored', 'other_address', 'invalid_serial', 'configured_over_mqtt', 'not_saved', 'not_applied',
] as const;

export const DEFAULT_PORT = 8443;

/** A controller announcing itself on the network. */
export interface FoundController {
  serial: string;
  name: string;
  host: string;
  port: number;
  api: boolean;
  https: boolean;
  /** It has an entry over its API here. */
  configured: boolean;
  /** The id of its entry over MQTT. */
  over_mqtt: string | null;
  /** Its key is stored, so it is added without a code. */
  paired: boolean;
  addresses?: { host: string; port: number }[];
}

export interface ControllerLink {
  id: string;
  serial?: string;
  link: string;
  since?: string;
  /** Where it is connected, when that is not the configured address. */
  address?: { host: string; port: number } | null;
}

/** What to pair with: an address and a code, or the serial of one whose key is stored. */
export type PairRequest = { host: string; port: number; code: string; name?: string } | { serial: string; name?: string };

export interface PairedController {
  repaired: boolean;
  id: string;
  name: string;
  serial: string;
  host: string;
  port: number;
}

export interface PairFailure {
  /** One of PAIR_ERRORS, `no_answer`, or something this panel does not know. */
  code: string;
  /** The server's own words, for a code without a text here. */
  detail: string;
  /** The code is used up, but the same request goes on without another. */
  keyKept: boolean;
  /** Its key is stored: this alone finishes the adding. */
  serial?: string;
  /** The entry it has over MQTT. */
  id?: string;
  retryAfter?: number;
  /** The only address the kept key is good at. */
  host?: string;
  port?: number;
}

/** Whether two serials name one controller, as the server compares them: `blk_AB` and `BLKab` do. */
export const sameSerial = (a: string | undefined, b: string | undefined): boolean => {
  const key = (serial: string | undefined) => serial?.trim().toLowerCase().replace(/_/g, '');
  return !!key(a) && key(a) === key(b);
};

export async function scanControllers(): Promise<FoundController[]> {
  // The search itself takes 3 s.
  const { data } = await axios.get<{ devices?: FoundController[] }>('/api/remote-devices/scan-boneio', { timeout: 20_000 });
  if (!Array.isArray(data?.devices)) throw new Error('not a list');
  return data.devices;
}

/** Pair, and have the open settings page take the new device in beside its unsaved edits. */
export async function pairController(request: PairRequest): Promise<PairedController> {
  // Several connections and a reload; given up too early, the code would be spent for nothing.
  const { data } = await axios.post<PairedController>('/api/remote-devices/pair-boneio', request, { timeout: 90_000 });
  // The settings page has read it by now: the reload of a pairing tells it when it starts and when it is done.
  forgetConfig();
  forgetLiveRemoteDevices();
  // One paired again is on the page already, perhaps under an ID changed there and not saved yet.
  if (data.repaired) return data;
  const { id, name, host, port, serial } = data;
  announce({ id, name, protocol: 'boneio_api', device_type: 'boneio_black', boneio_api: { host, port, serial } });
  return data;
}

function announce(entry: Record<string, unknown>): void {
  window.dispatchEvent(
    new CustomEvent<SavedEntries>(CONFIG_SAVED_ELSEWHERE, { detail: { section: 'remote_devices', entries: [entry] } }),
  );
}

/**
 * The entry of this controller was written although the pairing failed after
 * it: taken from the file, or the page's next save would drop it.
 */
export async function takeWrittenController(serial: string): Promise<void> {
  invalidateConfigCache();
  try {
    const config = ((await fetchConfig()) as { config?: { remote_devices?: Record<string, unknown>[] } })?.config;
    const entry = config?.remote_devices?.find((d) => (d.boneio_api as { serial?: string } | undefined)?.serial === serial);
    if (entry) announce(entry);
  } catch {
    // The page reads it at its next load.
  }
}

export function readPairFailure(err: unknown): PairFailure {
  const response = (err as { response?: { data?: Record<string, unknown> } })?.response;
  if (!response) return { code: 'no_answer', detail: '', keyKept: false };
  const data = response.data && typeof response.data === 'object' ? response.data : {};
  const text = (value: unknown) => (typeof value === 'string' ? value : undefined);
  const number = (value: unknown) => (typeof value === 'number' ? value : undefined);
  return {
    code: text(data.code) ?? '',
    detail: apiErrorMessage(err),
    keyKept: data.key_kept === true,
    serial: text(data.serial),
    id: text(data.id),
    retryAfter: number(data.retry_after),
    host: text(data.host),
    port: number(data.port),
  };
}

/** Why this is not a code to send: one for Home Assistant, not a code at all, or null when it may be one. */
export function codeProblem(code: string): 'ha_code' | 'not_a_controller_code' | null {
  // As the controller reads it: white space, dashes and case do not matter.
  const chars = code.replace(/[\s-]/g, '').toUpperCase();
  if (chars.startsWith('BB') && chars.length === 18) return null;
  return chars.startsWith('HA') ? 'ha_code' : 'not_a_controller_code';
}

/** How often the state of the links is read while it is on screen. */
const LINKS_MS = 5000;

/** How each controller is reached, by the id of its device; read again while `active` and the page is shown. */
export function useControllerLinks(active: boolean): { links: Record<string, ControllerLink>; refresh: () => void } {
  const [links, setLinks] = useState<Record<string, ControllerLink>>({});
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    const load = () => {
      if (document.hidden) return;
      axios.get<{ links?: ControllerLink[] }>('/api/remote-devices/boneio-links').then(
        ({ data }) => {
          if (!cancelled && Array.isArray(data?.links)) setLinks(Object.fromEntries(data.links.map((l) => [l.id, l])));
        },
        // What was shown stays; asked again in a moment.
        () => undefined,
      );
    };
    load();
    const timer = setInterval(load, LINKS_MS);
    document.addEventListener('visibilitychange', load);
    return () => {
      cancelled = true;
      clearInterval(timer);
      document.removeEventListener('visibilitychange', load);
    };
  }, [active, tick]);
  return { links, refresh: () => setTick((n) => n + 1) };
}

/**
 * Change part of a config section without losing the rest of it.
 *
 * `PUT /api/config/<section>` replaces the whole section, so a caller that
 * wants to flip one setting has to send every other one back as stored.
 * Whatever is missing from the body is gone from config.yaml: drop `expose`
 * from `web` and the panel comes back on the LAN at the next start, drop
 * `cloud` and the backend reads it as PWA switched off — it stops
 * registration and puts the local Caddy template back.
 *
 * The section is read fresh from the device rather than from the config
 * cache, so what gets merged into is what is saved, not a copy from before
 * the last change. A secret comes back as the mask `GET /api/config` gave in
 * its place, and the controller puts the stored value (or its `!secret`
 * reference) back, as for any save from the panel.
 */

import type { AxiosRequestConfig } from 'axios';
import axios from '@/api/axios';

export type Section = Record<string, unknown>;
export type WebSection = Section;

/** What GET /api/config answers: the sections sit under `config`. */
interface ConfigResponse {
  config?: Record<string, unknown>;
}

/**
 * Read the stored section `name`, apply `change` to it and save the result.
 *
 * @param name The section, e.g. `mqtt`.
 * @param change Gets the section as stored ({} when there is none) and
 *   returns the whole section to save — spread the argument into it.
 * @param options Passed to the PUT, e.g. a longer timeout.
 * @returns The body of the PUT response.
 */
export async function updateSection<T = Record<string, unknown>>(
  name: string,
  change: (section: Section) => Section,
  options?: AxiosRequestConfig,
): Promise<T> {
  const { data } = await axios.get<ConfigResponse>('/api/config');
  const stored = data?.config?.[name];
  const section = stored && typeof stored === 'object' && !Array.isArray(stored) ? (stored as Section) : {};
  const { data: saved } = await axios.put<T>(`/api/config/${name}`, change(section), options);
  return saved;
}

/** `updateSection` for `web`. */
export function updateWebSection<T = Record<string, unknown>>(
  change: (web: WebSection) => WebSection,
  options?: AxiosRequestConfig,
): Promise<T> {
  return updateSection<T>('web', change, options);
}

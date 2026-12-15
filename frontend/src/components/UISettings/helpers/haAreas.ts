import { createContext, useContext } from 'react';
import type { AreaEntity } from '@/types/config';
import { sanitizeId } from './idValidation';

/** An area of a Home Assistant connected over the native API, and the API keys of those that have it. */
export interface HaArea {
  name: string;
  clients: string[];
}

export interface HaAreasContextValue {
  /** The connected Home Assistants' areas, as GET /api/native/areas lists them. */
  areas: HaArea[];
  /** Put an area of this name in the areas being edited, unless one is there; its id. */
  addArea: (name: string) => string;
}

/**
 * Given only where a section's save writes new areas first (UISettings): a
 * form elsewhere would put an entry in an area the controller does not have.
 */
export const HaAreasContext = createContext<HaAreasContextValue | null>(null);

export const useHaAreas = () => useContext(HaAreasContext);

/** Two area names are one area as Home Assistant compares them: case and spaces do not matter. */
export function sameAreaName(a: string, b: string): boolean {
  const key = (name: string) => name.toLowerCase().replace(/ /g, '');
  return key(a) === key(b);
}

/** The Home Assistant areas none of ``areas`` has by name. */
export function missingHaAreas(ha: HaArea[], areas: Partial<AreaEntity>[]): HaArea[] {
  return ha.filter((area) => !areas.some((own) => own.name && sameAreaName(own.name, area.name)));
}

/**
 * ``areas`` with an area for each of ``names`` none of them has yet, and the
 * id each name ends up with. A new id comes from the name, ``area`` when
 * nothing of it is left, and ``_2``, ``_3`` while it is taken, as the
 * controller makes one for an area Home Assistant names.
 */
export function withAreas(
  areas: Partial<AreaEntity>[],
  names: string[],
): { areas: Partial<AreaEntity>[]; ids: string[] } {
  const next = [...areas];
  const taken = new Set(areas.map((area) => String(area.id)));
  const ids = names.map((name) => {
    const own = next.find((area) => area.name && sameAreaName(area.name, name));
    if (own?.id) return own.id;
    const base = sanitizeId(name) || 'area';
    let id = base;
    for (let suffix = 2; taken.has(id); suffix += 1) id = `${base}_${suffix}`;
    taken.add(id);
    next.push({ id, name: name.trim() });
    return id;
  });
  return { areas: next, ids };
}

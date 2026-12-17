import type { CoverEntity } from '@/types/config';

/**
 * Normalize cover entity to ensure it has an ID.
 * If no explicit ID is set, generates one from open_relay and close_relay.
 */
export function normalizeCover<T extends CoverEntity>(cover: T, index: number = 0): T & { id: string } {
  if (cover.id) {
    return { ...cover, id: cover.id };
  }
  
  // Generate ID from relays if available
  if (cover.open_relay && cover.close_relay) {
    return {
      ...cover,
      id: `cover_${cover.open_relay}_${cover.close_relay}`.toLowerCase()
    };
  }
  
  // Fallback to index-based ID
  return {
    ...cover,
    id: `cover_${index}`
  };
}

/**
 * Normalize array of covers to ensure all have IDs
 */
export function normalizeCovers<T extends CoverEntity>(covers: T[]): Array<T & { id: string }> {
  return covers
    .filter(cover => cover && typeof cover === 'object')
    .map((cover, index) => normalizeCover(cover, index));
}

/** A `cover_group` entry carries `covers`; a cover never does. */
type MaybeGroup = CoverEntity & { covers?: string[] };

/**
 * Marks each group venetian when every member resolves to a venetian cover in
 * `all`, so tilt actions are offered for it exactly when the backend reports
 * the group as venetian. Other entries pass through untouched.
 */
export function withGroupPlatform<T extends MaybeGroup>(all: T[]): T[] {
  const byId = new Map(all.map((c) => [c.id, c]));
  return all.map((c) => {
    if (!Array.isArray(c.covers) || c.covers.length === 0) return c;
    const venetian = c.covers.every((id) => byId.get(id)?.platform === 'venetian');
    return venetian ? { ...c, platform: 'venetian' } : c;
  });
}

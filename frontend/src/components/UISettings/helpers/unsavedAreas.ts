import type { AreaEntity } from '@/types/config';

/**
 * Whether a section's entries put one in an area the controller does not have
 * yet: one added in the form and not saved. The controller refuses such a
 * reference, so the areas are saved first.
 */
export function namesUnsavedArea(entries: unknown, saved: AreaEntity[] | undefined): boolean {
  if (!Array.isArray(entries)) return false;
  const known = new Set((saved ?? []).map(a => String(a.id)));
  return entries.some((entry) => {
    const area = (entry as { area?: unknown } | null)?.area;
    return area != null && area !== '' && !known.has(String(area));
  });
}

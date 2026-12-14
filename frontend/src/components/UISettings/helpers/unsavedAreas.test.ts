import { describe, expect, it } from 'vitest';
import { namesUnsavedArea } from './unsavedAreas';

describe('namesUnsavedArea', () => {
  const saved = [{ id: 'kuchnia', name: 'Kuchnia' }];
  it('is true only for an area missing from the saved ones', () => {
    expect(namesUnsavedArea([{ id: 'out_1', area: 'salon' }], saved)).toBe(true);
    expect(namesUnsavedArea([{ id: 'out_1', area: 'kuchnia' }], saved)).toBe(false);
    expect(namesUnsavedArea([{ id: 'out_1', area: '' }, { id: 'out_2' }, null], saved)).toBe(false);
    expect(namesUnsavedArea([{ id: 'out_1', area: 'salon' }], undefined)).toBe(true);
    expect(namesUnsavedArea({ area: 'salon' }, saved)).toBe(false);
  });
});

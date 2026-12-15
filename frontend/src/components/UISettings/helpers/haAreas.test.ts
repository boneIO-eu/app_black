import { describe, expect, it } from 'vitest';
import { missingHaAreas, withAreas } from './haAreas';

const ha = (...names: string[]) => names.map((name) => ({ name, clients: ['HA'] }));

describe('missingHaAreas', () => {
  it('leaves out the areas the controller has by name, case and spaces aside', () => {
    const own = [{ id: 'salon', name: 'Salon Duży' }];
    expect(missingHaAreas(ha('salonduży', 'Kuchnia'), own).map((a) => a.name)).toEqual(['Kuchnia']);
  });
});

describe('withAreas', () => {
  it('gives Polish names ids without accents and falls back to area', () => {
    const { areas, ids } = withAreas([], ['Łazienka', 'Pokój dziecka', '???']);
    expect(ids).toEqual(['lazienka', 'pokoj_dziecka', 'area']);
    expect(areas).toEqual([
      { id: 'lazienka', name: 'Łazienka' },
      { id: 'pokoj_dziecka', name: 'Pokój dziecka' },
      { id: 'area', name: '???' },
    ]);
  });

  it('keeps ids apart, within one import too, and reuses an area of the same name', () => {
    const { areas, ids } = withAreas([{ id: 'salon', name: 'Inny' }], ['Salon', 'Sa-lon', 'Salon', 'inny']);
    expect(ids).toEqual(['salon_2', 'sa-lon', 'salon_2', 'salon']);
    expect(areas).toHaveLength(3);
  });
});

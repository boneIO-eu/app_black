// @vitest-environment jsdom
/** Settings → Areas: importing the areas of a connected Home Assistant. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import HaAreasImport from './HaAreasImport';
import { HaAreasContext, type HaArea } from './helpers/haAreas';

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string, vars?: Record<string, string>) => (vars ? `${key} ${Object.values(vars).join()}` : key) }),
}));

const own = [{ id: 'salon', name: 'Salon' }];

function show(areas: HaArea[], onImport = vi.fn(async () => {})) {
  render(
    <HaAreasContext.Provider value={{ areas, addArea: () => '' }}>
      <HaAreasImport value={own} onImport={onImport} />
    </HaAreasContext.Provider>,
  );
  return onImport;
}

describe('HaAreasImport', () => {
  afterEach(() => cleanup());

  it('is not there without a Home Assistant to import from', () => {
    show([]);
    expect(screen.queryByText('areas.import_button')).toBeNull();
  });

  it('ticks the missing areas, greys out the ones here, and saves the ticked', async () => {
    const onImport = show([{ name: 'salon', clients: ['HA'] }, { name: 'Gabinet', clients: ['HA'] }, { name: 'Łazienka', clients: ['HA'] }]);
    fireEvent.click(screen.getByText('areas.import_button'));
    const [salon, gabinet, lazienka] = screen.getAllByRole('checkbox') as HTMLInputElement[];
    expect([salon.checked, salon.disabled]).toEqual([true, true]);
    expect([gabinet.checked, lazienka.checked]).toEqual([true, true]);
    expect(screen.queryByText(/areas.import_from/)).toBeNull();
    fireEvent.click(gabinet);
    fireEvent.click(screen.getByText('areas.import_confirm'));
    await waitFor(() => expect(onImport).toHaveBeenCalledWith([...own, { id: 'lazienka', name: 'Łazienka' }]));
  });

  it('names the Home Assistant of each area when more than one is connected', () => {
    show([{ name: 'Gabinet', clients: ['dom', 'biuro'] }, { name: 'Garaż', clients: ['dom'] }]);
    fireEvent.click(screen.getByText('areas.import_button'));
    expect(screen.getByText('areas.import_from dom, biuro')).toBeTruthy();
  });
});

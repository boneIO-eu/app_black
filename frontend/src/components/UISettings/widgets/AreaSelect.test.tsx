// @vitest-environment jsdom
/** The area picker: the controller's areas, and those of a connected Home Assistant it lacks. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import AreaSelect from './AreaSelect';
import { HaAreasContext } from '../helpers/haAreas';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

// The select as plain markup: each item a button that picks its value.
vi.mock('@/components/ui/select', async () => {
  const React = await import('react');
  const Pick = React.createContext<{ pick: (v: string) => void; disabled?: boolean }>({ pick: () => {} });
  return {
    Select: ({ children, onValueChange, disabled }: { children: React.ReactNode; onValueChange: (v: string) => void; disabled?: boolean }) => (
      <Pick.Provider value={{ pick: onValueChange, disabled }}><div data-disabled={disabled ? 'yes' : 'no'}>{children}</div></Pick.Provider>
    ),
    SelectTrigger: () => null,
    SelectValue: () => null,
    SelectContent: ({ children }: { children: React.ReactNode }) => <>{children}</>,
    SelectGroup: ({ children }: { children: React.ReactNode }) => <div role="group">{children}</div>,
    SelectLabel: ({ children }: { children: React.ReactNode }) => <div role="heading">{children}</div>,
    SelectItem: ({ children, value }: { children: React.ReactNode; value: string }) => {
      const { pick } = React.useContext(Pick);
      return <button role="option" onClick={() => pick(value)}>{children}</button>;
    },
  };
});

const ha = (...names: string[]) => names.map((name) => ({ name, clients: ['HA'] }));

describe('AreaSelect', () => {
  afterEach(() => cleanup());

  it('lists only the areas the controller has without a Home Assistant', () => {
    render(<AreaSelect value={undefined} onChange={vi.fn()} areas={[{ id: 'salon', name: 'Salon' }]} />);
    expect(screen.queryByRole('group')).toBeNull();
    expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual(['outputs.no_area', 'Salon']);
  });

  it('offers the Home Assistant areas it lacks in a group, and picking one adds it', () => {
    const addArea = vi.fn(() => 'gabinet');
    const onChange = vi.fn();
    render(
      <HaAreasContext.Provider value={{ areas: ha('salon', 'Gabinet'), addArea }}>
        <AreaSelect value={undefined} onChange={onChange} areas={[{ id: 'salon', name: 'Salon' }]} />
      </HaAreasContext.Provider>,
    );
    const group = screen.getByRole('group');
    expect(group.textContent).toBe('outputs.area_from_haGabinet');
    fireEvent.click(screen.getByRole('option', { name: 'Gabinet' }));
    expect(addArea).toHaveBeenCalledWith('Gabinet');
    expect(onChange).toHaveBeenCalledWith('gabinet');
  });

  it('is enabled on a controller without areas when Home Assistant has some', () => {
    const { container } = render(
      <HaAreasContext.Provider value={{ areas: ha('Kuchnia'), addArea: () => 'kuchnia' }}>
        <AreaSelect value={undefined} onChange={vi.fn()} areas={[]} />
      </HaAreasContext.Provider>,
    );
    expect(container.querySelector('[data-disabled]')?.getAttribute('data-disabled')).toBe('no');
    expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual(['outputs.no_area', 'Kuchnia']);
  });
});

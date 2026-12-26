// @vitest-environment jsdom
/** The banner of the alarms about the controller itself, on every page. */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import en from '@/locales/en/common.json';
import pl from '@/locales/pl/common.json';
import { WebSocketContext } from '@/contexts/WebSocketContext';
import type { ControllerAlarm } from '@/hooks/useWebSocket';
import ControllerAlarmBanner from './ControllerAlarmBanner';

const { auth } = vi.hoisted(() => ({ auth: { isAdmin: true, isAuthRequired: true } }));
vi.mock('@/hooks/useAuth', () => ({ useAuth: () => auth }));
vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({
    t: (key: string, values: Record<string, unknown> = {}) => {
      const words = key.split('.').reduce<unknown>((held, part) => (held as Record<string, unknown>)?.[part], pl);
      return String(words ?? key).replace(/\{\{(\w+)\}\}/g, (_, name) => String(values[name]));
    },
  }),
}));

const hot = (more = {}): ControllerAlarm => (
  { id: 'overheat_alert', value: 76.1, threshold: 74, raised_at: 100, sensor_id: 'board', ...more });
const low = (more = {}): ControllerAlarm => ({ id: 'supply_alert', value: 18.3, threshold: 20, raised_at: 50, ...more });

const page = (...alarms: ControllerAlarm[]) => (
  <MemoryRouter>
    <WebSocketContext.Provider
      value={{ outputs: [], inputs: [], sensors: [], modbus_devices: [], covers: [], groups: [], alarms }}
    >
      <ControllerAlarmBanner />
    </WebSocketContext.Provider>
  </MemoryRouter>
);
/** A phone in the hand, or a window. */
const screenIs = (small: boolean) => { window.matchMedia = vi.fn(() => ({ matches: small })) as unknown as typeof window.matchMedia; };
const alert = () => screen.queryByRole('alert');
const button = () => screen.getByRole('button');

describe('ControllerAlarmBanner', () => {
  beforeEach(() => {
    sessionStorage.clear();
    screenIs(false);
    Object.assign(auth, { isAdmin: true, isAuthRequired: true });
  });
  afterEach(cleanup);

  it('is there only while an alarm stands', () => {
    const { rerender } = render(page());
    expect(alert()).toBeNull();
    rerender(page(hot()));
    expect(alert()?.textContent).toContain('Sterownik się przegrzewa');
    expect(alert()?.textContent).toContain('76.1 °C');
    expect(alert()?.textContent).toContain('74 °C');
    rerender(page());
    expect(alert()).toBeNull();
  });

  it('says both when both stand, each with its value', () => {
    render(page(low(), hot()));
    expect(alert()?.textContent).toContain('18.3 V');
    expect(alert()?.textContent).toContain('24 V');
    expect(alert()?.textContent).toContain('76.1 °C');
  });

  it('shows a new value without a screen reader reading the alarm again', () => {
    const { rerender } = render(page(hot()));
    rerender(page(hot({ value: 78 })));
    expect(screen.getByText('78.0 °C').getAttribute('aria-live')).toBe('off');
  });

  it('leads an administrator to the hardware errors, and only one who may open them', () => {
    const { unmount } = render(page(hot()));
    expect(screen.getByRole('link').getAttribute('href')).toBe('/settings/hardware_errors');
    unmount();
    Object.assign(auth, { isAdmin: false });
    const { unmount: gone } = render(page(hot()));
    expect(alert()).not.toBeNull();
    expect(screen.queryByRole('link')).toBeNull();
    gone();
    Object.assign(auth, { isAuthRequired: false });
    render(page(hot()));
    expect(screen.getByRole('link')).toBeTruthy();
  });

  it('folds to its title, stays so on the next page and unfolds again', () => {
    const { unmount } = render(page(hot()));
    expect(button().getAttribute('aria-expanded')).toBe('true');
    fireEvent.click(button());
    expect(alert()?.textContent).toContain('Sterownik się przegrzewa');
    expect(screen.queryByRole('link')).toBeNull();
    unmount();
    render(page(hot({ value: 77 })));
    expect(button().getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(button());
    expect(screen.getByRole('link')).toBeTruthy();
  });

  it('comes back in full when another alarm rises, or the same one again', () => {
    const { rerender } = render(page(low()));
    fireEvent.click(button());
    rerender(page(low(), hot()));
    expect(screen.getByRole('link')).toBeTruthy();
    fireEvent.click(button());
    rerender(page(low()));
    expect(screen.queryByRole('link')).toBeNull();
    rerender(page(low({ raised_at: 900 })));
    expect(screen.getByRole('link')).toBeTruthy();
  });

  it('starts folded on a small screen, a new alarm too, and shows what to do when asked', () => {
    screenIs(true);
    const { rerender } = render(page(low()));
    expect(alert()?.textContent).toContain('18.3 V');
    expect(button().getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(button());
    expect(screen.getByRole('link')).toBeTruthy();
    rerender(page(low(), hot()));
    expect(alert()?.textContent).toContain('76.1 °C');
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('stays in view while the page scrolls', () => {
    render(page(low(), hot()));
    expect(alert()?.className.split(' ')).toEqual(expect.arrayContaining(['sticky', 'top-16']));
  });

  it('leaves out an alarm this version of the panel does not know', () => {
    const unknown = { id: 'fan_alert', value: 1, threshold: 2, raised_at: 3 };
    const { rerender } = render(page(unknown));
    expect(alert()).toBeNull();
    rerender(page(unknown, hot()));
    expect(alert()?.textContent).toContain('76.1 °C');
    expect(alert()?.textContent).not.toContain(' V');
  });

  it('has the same words in both languages', () => {
    expect(Object.keys(en.controller_alarm)).toEqual(Object.keys(pl.controller_alarm));
  });
});

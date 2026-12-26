// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import en from '@/locales/en/common.json';
import pl from '@/locales/pl/common.json';

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({
    t: (key: string, values: Record<string, unknown> = {}) => {
      const words = key.split('.').reduce<unknown>((held, part) => (held as Record<string, unknown>)?.[part], pl);
      return String(words ?? values.defaultValue ?? key).replace(/\{\{(\w+)\}\}/g, (_, name) => String(values[name]));
    },
  }),
}));

import HardwareErrors from './HardwareErrors';

describe('HardwareErrors - what a start left out of config.yaml', () => {
  afterEach(cleanup);

  const fault = (id: string, place: string, more = {}) => (
    { type: 'config', kind: 'action', section: 'event', id, place, missing: 'boneio_output', message: 'x', ...more });
  const lines = () => screen.getAllByText(/^config\.yaml, /).map((line) => line.textContent);

  it('names the entry, the place in words and the field', () => {
    render(<HardwareErrors errors={[
      fault('btn', 'actions.single[0]'),
      fault('eve', 'actions[1].delay', { section: 'schedule', kind: 'delay' }),
      fault('b', 'actions.sinle', { kind: 'value' }),
      fault('c', 'actions.double[1]', { kind: 'taken_out', missing: 'config.yaml.pre-v8' }),
      fault('', 'port', { section: 'mqtt', kind: 'number' }),
      { type: 'sensor', sensor_type: 'ina', id: 'i', name: 'INA', address: 64, error: 'brak', message: 'x' },
    ]} />);
    const [action, delay, slot, taken, port] = lines();
    expect(action).toMatch(/^config\.yaml, event 'btn', pojedyncze kliknięcie, akcja 1: .*„boneio_output”/);
    expect(delay).toContain("schedule 'eve', akcja 2, delay: ");
    expect(slot).toContain("event 'b', sinle: ");
    expect(taken).toMatch(/^config\.yaml, event 'c', podwójne kliknięcie, akcja 2: .*backups.* config\.yaml\.pre-v8\./);
    expect(port).toContain('config.yaml, mqtt, port: ');
    expect(screen.getByText(/INA \(0x40\): brak/)).toBeTruthy();
  });

  it('says what is wrong with the supply and the temperature, and what to do', () => {
    render(<HardwareErrors errors={[
      { type: 'power', id: 'supply_alert', voltage: 20.8, threshold: 20, message: 'x' },
      { type: 'temperature', id: 'overheat_alert', temperature: 76.1, threshold: 74, message: 'x' },
    ]} />);
    expect(screen.getByText(/20\.8 V.*24 V/).textContent).not.toContain('{{');
    expect(screen.getByText(/przegrzewa.*76\.1 °C.*74 °C/)).toBeTruthy();
  });

  it('shows one line for the same fault of many entries', () => {
    render(<HardwareErrors errors={[
      ...Array.from({ length: 12 }, (_, i) => fault(`b${i}`, `actions.single[${i}]`)),
      fault('b0', 'actions.long[0]', { missing: 'action' }),
    ]} />);
    const [many, other] = lines();
    expect(lines()).toHaveLength(2);
    expect(many).toContain("event 'b0', 'b1', 'b2' i jeszcze 9 (razem 12): ");
    expect(other).toContain("event 'b0', długie przytrzymanie, akcja 1: ");
  });

  it('has the same kinds in both languages', () => {
    const kinds = Object.entries(en.system_update.config_left_out);
    expect(Object.keys(pl.system_update.config_left_out)).toEqual(kinds.map(([kind]) => kind));
    for (const [, words] of kinds) expect(words).toContain('{{where}}');
    expect(Object.keys(pl.system_update.config_place)).toEqual(Object.keys(en.system_update.config_place));
  });

  it('shows an entry that did not come up in the words of the controller', () => {
    render(<HardwareErrors errors={[{
      type: 'config', section: 'cover', id: 'cover', message: "cover 'blind': open relay 'up' not found (config.yaml, cover)",
    }]} />);
    expect(screen.getByText(/open relay 'up' not found/)).toBeTruthy();
  });
});

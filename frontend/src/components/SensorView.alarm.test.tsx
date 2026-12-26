// @vitest-environment jsdom
/** The controller's temperature is red while it overheats, and no other sensor is. */
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { WebSocketContext } from '@/contexts/WebSocketContext';
import type { ControllerAlarm } from '@/hooks/useWebSocket';
import SensorView from './SensorView';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('./Sparkline', () => ({ default: () => null }));
afterEach(() => { cleanup(); localStorage.clear(); });

const sensor = (id: string, state: number) => ({
  event_type: 'sensor' as const, entity_id: id, state: { id, name: id, state, unit: '°C', timestamp: 1 },
});
const sensors = [sensor('board', 76.5), sensor('attic', 80)];
const page = (alarms: ControllerAlarm[]) => (
  <WebSocketContext.Provider value={{ outputs: [], inputs: [], sensors, modbus_devices: [], covers: [], groups: [], alarms }}>
    <SensorView />
  </WebSocketContext.Provider>
);
const red = (value: string) => screen.getByText(value).className.includes('text-error');

it.each(['grid', 'list'])('turns red and back as a %s, with the same reading', (mode) => {
  localStorage.setItem('sensorViewMode', mode);
  const { rerender } = render(page([]));
  expect(red('76.50')).toBe(false);
  rerender(page([{ id: 'overheat_alert', value: 76.5, threshold: 74, raised_at: 1, sensor_id: 'board' }]));
  expect([red('76.50'), red('80.00')]).toEqual([true, false]);
  rerender(page([]));
  expect(red('76.50')).toBe(false);
});

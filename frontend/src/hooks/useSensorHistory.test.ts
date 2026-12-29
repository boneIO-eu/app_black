// @vitest-environment jsdom
/** The history of a sensor outlives a page load, where the states come one by one. */
import { beforeEach, expect, it } from 'vitest';
import { renderHook } from '@testing-library/react';
import { useSensorHistory } from './useSensorHistory';

const HOUR = 3600;
const now = 1_800_000_000;
const sensor = (id: string, timestamp = now) => ({ id, state: 20, timestamp });
const stored = () => JSON.parse(localStorage.getItem('sensorHistory') ?? '{}');

beforeEach(() => {
  localStorage.setItem('sensorHistory', JSON.stringify({
    cpu: [{ timestamp: now - 60, value: 10 }, { timestamp: now - 30, value: 11 }],
    adc: [{ timestamp: now - 30, value: 1 }],
    gone: [{ timestamp: now - 3 * HOUR, value: 5 }],
  }));
});

it('keeps what it had while no state has come, or only some', () => {
  const { result, rerender } = renderHook(({ sensors }) => useSensorHistory(sensors), {
    initialProps: { sensors: [] as ReturnType<typeof sensor>[] },
  });
  expect(Object.keys(stored())).toContain('cpu');
  rerender({ sensors: [sensor('adc')] });
  rerender({ sensors: [sensor('adc'), sensor('cpu')] });
  expect(result.current.get('cpu')?.map((point) => point.value)).toEqual([10, 11, 20]);
  expect(result.current.get('adc')).toHaveLength(2);
});

it('drops a sensor not heard of for as long as history is kept', () => {
  renderHook(() => useSensorHistory([sensor('cpu')]));
  expect(Object.keys(stored()).sort()).toEqual(['adc', 'cpu']);
});

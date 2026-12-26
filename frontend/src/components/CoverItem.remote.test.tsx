// @vitest-environment jsdom
/** The card of a cover on another device: what it may say, and what may be pressed. */
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

import CoverItem from './CoverItem';
import type { CoverState } from '@/hooks/useWebSocket';

const cover = (over: Partial<CoverState> = {}): CoverState => ({
  id: 'far', name: 'Far', state: 'unknown', position: 0, current_operation: 'idle', timestamp: 0, tilt: 0,
  kind: 'cover', remote_target: 'peer/blind', available: true, ...over,
});
const show = (state: CoverState, memberStates: CoverState[] = []) => {
  const action = vi.fn();
  render(<CoverItem cover={state} action={action} isGrid error={null} memberStates={memberStates} />);
  return action;
};
const button = (name: string) => screen.getByRole('button', { name }) as HTMLButtonElement;
const disabled = (...names: string[]) => names.map((name) => button(name).disabled);
const sliders = () => screen.getAllByRole('slider') as HTMLInputElement[];
const MOVES = ['covers.open', 'covers.stop', 'covers.close'];

afterEach(() => { cleanup(); vi.useRealTimers(); });

it('says unknown without a percent, and everything can be pressed', () => {
  show(cover({ kind: 'venetian' }));
  expect(screen.getByText('covers.unknown')).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/\(\d+%\)|: 0%/);
  expect(disabled(...MOVES, 'covers.tilt_down', 'covers.tilt_up')).toEqual([false, false, false, false, false]);
  expect(sliders().map((s) => s.disabled)).toEqual([false, false]);
});

it('says so of a group, and of a member in its list', () => {
  show(cover({ id: 'all', remote_target: null, members: ['far', 'here'] }),
    [cover(), cover({ id: 'here', name: 'Here', state: 'open', position: 40, remote_target: null })]);
  expect(screen.getByText('covers.unknown')).toBeTruthy();
  expect(disabled(...MOVES)).toEqual([false, false, false]);
  fireEvent.click(button('covers.show_members'));
  expect(screen.getByTestId('cover-member-far').textContent).toBe('Farcovers.unknown');
  expect(screen.getByTestId('cover-member-here').textContent).toBe('Here40%');
});

it('never blocks Stop at rest where the device may not tell a movement', () => {
  show(cover({ state: 'open', position: 40 }));
  expect(disabled(...MOVES)).toEqual([false, false, false]);
  cleanup();
  show(cover({ state: 'open', position: 40, id: 'here', remote_target: null }));
  expect(button('covers.stop').disabled).toBe(true);  // this controller knows
  cleanup();
  // A group with such a cover in it.
  show(cover({ id: 'all', state: 'open', position: 40, remote_target: null, members: ['far'] }), [cover({ state: 'open' })]);
  expect(button('covers.stop').disabled).toBe(false);
});

it('blocks every control of one out of reach but Stop: it may be moving all the same', () => {
  show(cover({ available: false, kind: 'venetian' }));
  expect(screen.getByText('covers.unavailable')).toBeTruthy();
  expect(disabled(...MOVES, 'covers.tilt_down', 'covers.tilt_up')).toEqual([true, false, true, true, true]);
  expect(sliders().every((s) => s.disabled)).toBe(true);
  cleanup();
  show(cover({ id: 'all', available: false, remote_target: null, members: ['far'] }), [cover({ available: false })]);
  expect(disabled(...MOVES)).toEqual([true, false, true]);
});

it('has a position slider to use only where the device takes a position', () => {
  show(cover({ supports_position: false }));
  expect(sliders()[0].disabled).toBe(true);
});

it('hands every command to the view, which tells when one fails', () => {
  vi.useFakeTimers();
  const action = show(cover({ kind: 'venetian' }));
  for (const name of [...MOVES, 'covers.tilt_down', 'covers.tilt_up']) fireEvent.click(button(name));
  fireEvent.change(sliders()[0], { target: { value: '35' } });
  fireEvent.change(sliders()[1], { target: { value: '60' } });
  vi.advanceTimersByTime(400);
  expect(action.mock.calls.map(([, , ...rest]) => rest)).toEqual([
    ['open'], ['stop'], ['close'], ['set_tilt', 0], ['set_tilt', 100], ['set_position', 35], ['set_tilt', 60],
  ]);
});

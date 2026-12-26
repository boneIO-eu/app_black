// @vitest-environment jsdom
/** Covers on other devices stand in a panel of their own, as remote outputs do. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn(async () => ({ data: { devices: [], errors: [] } })), post: vi.fn(async () => ({})) } }));

vi.mock('../hooks/useAuth', () => ({ useAuth: () => ({ isAdmin: true }) }));
const rooms = vi.hoisted(() => [{ id: 'salon', name: 'Salon' }]);
vi.mock('@/hooks/useAreas', () => ({ useAreas: () => rooms }));
const grouped = vi.hoisted(() => ({ on: false }));
vi.mock('@/hooks/useGroupByArea', () => ({ useGroupByArea: () => [grouped.on, vi.fn()] }));

import OutputsView from './OutputsView';
import { WebSocketContext } from '@/contexts/WebSocketContext';

const cover = (id: string, more = {}) => ({
  event_type: 'cover', entity_id: id,
  state: { id, name: id, state: 'open', position: 50, kind: 'time', timestamp: 1, tilt: 0, current_operation: 'idle', ...more },
});
const show = () => render(
  <MemoryRouter>
    <WebSocketContext.Provider value={{
      outputs: [], groups: [], inputs: [], sensors: [],
      covers: [cover('here'), cover('there', { remote_target: 'peer/c1' }), cover('there in a room', { remote_target: 'peer/c2', area: 'salon' })],
    } as never}>
      <OutputsView error={null} />
    </WebSocketContext.Provider>
  </MemoryRouter>,
);
/** The covers after the title of the remote panel, and those before it. */
const split = () => {
  const text = document.body.textContent ?? '';
  const at = text.indexOf('outputs.remote_covers');
  return at < 0 ? [text, ''] : [text.slice(0, at), text.slice(at)];
};

beforeEach(() => { grouped.on = false; });
afterEach(cleanup);

it('gives covers on other devices a panel of their own', () => {
  show();
  const [local, remote] = split();
  expect(local).toContain('here');
  expect(local).not.toContain('there');
  expect(remote).toContain('there');
  expect(remote).toContain('there in a room');
  expect(screen.getAllByText('there')).toHaveLength(1);
});

it('leaves one with a room in that room when the page is grouped by area', () => {
  grouped.on = true;
  show();
  const [local, remote] = split();
  expect(local).toContain('there in a room');
  expect(remote).not.toContain('there in a room');
  expect(remote).toContain('there');
});

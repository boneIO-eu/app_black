// @vitest-environment jsdom
/** Covers on other devices stand in a panel of their own, as remote outputs do. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn(async () => ({ data: { devices: [], errors: [] } })), post: vi.fn(async () => ({})) } }));

vi.mock('../hooks/useAuth', () => ({ useAuth: () => ({ isAdmin: true }) }));
const rooms = vi.hoisted(() => [{ id: 'salon', name: 'Salon' }]);
vi.mock('@/hooks/useAreas', () => ({ useAreas: () => rooms }));
const grouped = vi.hoisted(() => ({ on: false }));
vi.mock('@/hooks/useGroupByArea', () => ({ useGroupByArea: () => [grouped.on, vi.fn()] }));

import axios from '@/api/axios';
import OutputsView from './OutputsView';
import { WebSocketContext } from '@/contexts/WebSocketContext';

const cover = (id: string, more = {}) => ({
  event_type: 'cover', entity_id: id,
  state: { id, name: id, state: 'open', position: 50, kind: 'time', timestamp: 1, tilt: 0, current_operation: 'idle', ...more },
});
const show = (covers = [cover('here'), cover('there', { remote_target: 'peer/c1' }), cover('there in a room', { remote_target: 'peer/c2', area: 'salon' })]) => render(
  <MemoryRouter>
    <WebSocketContext.Provider value={{
      outputs: [], groups: [], inputs: [], sensors: [],
      covers,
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

beforeEach(() => { grouped.on = false; vi.mocked(axios.post).mockClear(); });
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

const press = (name: string, within_: ReturnType<typeof within> | typeof screen = screen) =>
  fireEvent.click(within_.getByRole('button', { name }));
const posted = () => vi.mocked(axios.post).mock.calls.map(([url, body]) => [url, body]);

it('sends the slats and tells when the device did not take a command', async () => {
  show([cover('there', { remote_target: 'peer/c1', kind: 'venetian' })]);
  press('covers.tilt_up');
  await waitFor(() => expect(posted()).toEqual([['/api/covers/there/set_tilt', { tilt: 100 }]]));
  expect(screen.queryByText('covers.command_failed')).toBeNull();

  vi.spyOn(console, 'error').mockImplementation(() => {});
  vi.mocked(axios.post).mockRejectedValueOnce(new Error('500'));
  press('covers.tilt_down');
  expect(await screen.findByText('covers.command_failed')).toBeTruthy();
  press('covers.tilt_down');
  await waitFor(() => expect(screen.queryByText('covers.command_failed')).toBeNull());
});

it('draws a CAN cover without an entry as unknown, with slats if it has them, and drives it', async () => {
  // As CANRemoteDevice and BlackDevice list them: a capability, and no state.
  const covers = [{ id: 'c1', name: 'Blind', tilt: true }, { id: 'c2', name: 'Roller', tilt: false }];
  vi.mocked(axios.get).mockImplementation(async (url) => ({
    data: { errors: [], devices: url === '/api/remote-devices/all' ? [{ id: 'slave', name: 'Slave', protocol: 'can', covers }] : [] },
  }));
  show([]);
  await screen.findByText('Slave - Blind');
  expect(screen.getAllByText('covers.unknown')).toHaveLength(2);
  expect(screen.getAllByRole('button', { name: 'covers.tilt_up' })).toHaveLength(1);
  press('covers.tilt_up');
  const url = '/api/remote-devices/slave/cover/c1/action';
  await waitFor(() => expect(posted()).toEqual([[url, { action: 'TILT', tilt_position: 100 }]]));
  fireEvent.change(screen.getAllByRole('slider')[0], { target: { value: '35' } });
  await waitFor(() => expect(posted()[1]).toEqual([url, { action: 'SET_POSITION', position: 35 }]));
});

it('shows the slats in the long-press card too', async () => {
  show([cover('there', { remote_target: 'peer/c1', kind: 'venetian' })]);
  fireEvent.contextMenu(screen.getByText('there').closest('.stg-inset')!);
  fireEvent.click(document.body);  // the release of that press, which the card swallows
  const dialog = within(await screen.findByRole('dialog'));
  press('covers.tilt_up', dialog);
  await waitFor(() => expect(posted()).toEqual([['/api/covers/there/set_tilt', { tilt: 100 }]]));
});

it('names the area of a remote output, grouped by area or not', async () => {
  for (const on of [false, true]) {
    grouped.on = on;
    const output = { event_type: 'output', entity_id: 'lamp', state: { id: 'lamp', name: 'lamp', state: 'OFF', type: 'light', remote: true, area: 'salon', timestamp: 1, pin: 0, expander_id: null, interlock_groups: [] } };
    render(
      <MemoryRouter>
        <WebSocketContext.Provider value={{ outputs: [output], groups: [], inputs: [], sensors: [], covers: [] } as never}>
          <OutputsView error={null} />
        </WebSocketContext.Provider>
      </MemoryRouter>,
    );
    expect(await screen.findByText('outputs.area_short: Salon')).toBeTruthy();
    cleanup();
  }
});

// @vitest-environment jsdom
/** An output action on a remote output offers what that output takes: a slave
 *  boneIO Black's LED output takes brightness, its other outputs do not. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import OutputAction from './OutputAction';
import type { RemoteDevice } from './types';
import type { OutputEntity } from '@/types/config';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

const slave = {
  id: 'salon', name: 'Salon', protocol: 'can', device_type: 'boneio_black', can: { serial: 'cc123456' },
  _can_outputs: [{ id: 'strip', name: 'Strip', type: 'led' }, { id: 'pump', name: 'Pump', type: 'switch' }],
} as unknown as RemoteDevice;

const remoteOutputs = [
  { id: 'salon_strip', device_id: 'salon', output_id: 'strip', output_type: 'light' },
  { device_id: 'salon', output_id: 'pump', output_type: 'switch' },
] as unknown as OutputEntity[];

function renderAction(boneio_output: string, action_output: string) {
  render(
    <OutputAction
      action={{ action: 'output', boneio_output, action_output, brightness: 128 }}
      onUpdate={vi.fn()}
      t={(key: string) => key}
      allOutputs={remoteOutputs}
      allOutputGroups={[]}
      allRemoteDevices={[slave]}
      actionOutputOptions={['TOGGLE', 'ON', 'OFF', 'SET_BRIGHTNESS', 'BRIGHTNESS_UP', 'CYCLE_COLOR']}
    />,
  );
}

const neighbour = (outputs: object[]) => ({ id: 'cellar', protocol: 'boneio_api', _can_outputs: outputs }) as unknown as RemoteDevice;

describe('OutputAction - an output of a controller over its API', () => {
  afterEach(() => cleanup());
  const show = (outputs: object[], action_output: string) => render(
    <OutputAction
      action={{ action: 'output', boneio_output: 'cellar_lamp', action_output }}
      onUpdate={vi.fn()} t={(key: string) => key} allOutputGroups={[]} allRemoteDevices={[neighbour(outputs)]}
      allOutputs={[{ device_id: 'cellar', output_id: 'lamp', output_type: 'light' }] as unknown as OutputEntity[]}
      actionOutputOptions={['TOGGLE', 'ON', 'OFF', 'SET_BRIGHTNESS', 'BRIGHTNESS_UP', 'CYCLE_COLOR']}
    />,
  );

  it('dims a light that dims, and no other', () => {
    show([{ id: 'lamp', type: 'light', supports_brightness: true }], 'BRIGHTNESS_UP');
    expect(screen.getByText('event_form.brightness_step')).toBeTruthy();
    cleanup();
    show([{ id: 'lamp', type: 'light', supports_brightness: false }], 'ON');
    expect(screen.queryByText('event_form.brightness')).toBeNull();
  });
});

describe('OutputAction - remote output on a slave Black', () => {
  afterEach(() => cleanup());

  it('sets the brightness of a LED', () => {
    renderAction('salon_strip', 'SET_BRIGHTNESS');
    expect(screen.getByText('event_form.brightness')).toBeTruthy();
  });

  it("steps a LED's brightness", () => {
    renderAction('salon_strip', 'BRIGHTNESS_UP');
    expect(screen.getByText('event_form.brightness_step')).toBeTruthy();
  });

  it('gives a switch no brightness, under the id the controller gives an entry without one', () => {
    renderAction('salon_pump', 'ON');
    expect(screen.queryByText('event_form.brightness')).toBeNull();
    expect(screen.getByText('event_form.output_action')).toBeTruthy();
  });
});

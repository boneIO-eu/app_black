// @vitest-environment jsdom
/** A slave boneIO Black's LED output takes brightness in actions; its other outputs do not. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import RemoteOutputAction from './RemoteOutputAction';
import type { RemoteDevice } from './types';

const slave = {
  id: 'salon', name: 'Salon', protocol: 'can', device_type: 'boneio_black', can: { serial: 'cc123456' },
  _can_outputs: [{ id: 'strip', name: 'Strip', type: 'led' }, { id: 'pump', name: 'Pump', type: 'switch' }],
} as unknown as RemoteDevice;

function renderAction(output_id: string, action_output: string) {
  render(
    <RemoteOutputAction
      action={{ action: 'remote_output', remote_device: 'salon', output_id, action_output, brightness: 128 }}
      onUpdate={vi.fn()}
      t={(key: string) => key}
      allRemoteDevices={[slave]}
      actionOutputOptions={['TOGGLE', 'ON', 'OFF', 'SET_BRIGHTNESS', 'BRIGHTNESS_UP', 'CYCLE_COLOR']}
    />,
  );
}

describe('RemoteOutputAction - slave Black', () => {
  afterEach(() => cleanup());

  it('sets the brightness of a LED', () => {
    renderAction('strip', 'SET_BRIGHTNESS');
    expect(screen.getByText('event_form.brightness')).toBeTruthy();
  });

  it("steps a LED's brightness", () => {
    renderAction('strip', 'BRIGHTNESS_UP');
    expect(screen.getByText('event_form.brightness_step')).toBeTruthy();
  });

  it('gives a switch no brightness', () => {
    renderAction('pump', 'ON');
    expect(screen.queryByText('event_form.brightness')).toBeNull();
  });
});

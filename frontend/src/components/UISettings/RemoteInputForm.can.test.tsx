// @vitest-environment jsdom
/**
 * An Edge Input 4 input: inputs 1-4, and no settings the module ignores
 * (click timings, sequences, periodic long press).
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import RemoteInputForm from './RemoteInputForm';
import { canInputOptions } from '@/components/canNodes';

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock('@/api/axios', () => ({ default: { get: vi.fn(() => Promise.resolve({ data: {} })), post: vi.fn() } }));

const module = {
  id: 'ein4_hall', name: 'Hall', protocol: 'can' as const, device_type: 'edge_input4' as const,
  can: { serial: 'a83c6b64' },
};

const slave = {
  id: 'salon', name: 'Salon', protocol: 'can' as const, device_type: 'boneio_black' as const,
  can: { serial: 'cc123456' },
};

function renderForm(remoteSource: string, deviceId = 'ein4_hall') {
  return render(
    <RemoteInputForm
      data={{ id: 'hall_2', device_id: deviceId, remote_source: remoteSource, input_id: '2', mode: 'event' }}
      onChange={vi.fn()}
      onSave={vi.fn()}
      onCancel={vi.fn()}
      isNew={false}
      allRemoteDevices={[module, slave]}
      initialTab="advanced"
    />,
  );
}

describe('RemoteInputForm - CAN', () => {
  afterEach(() => cleanup());

  it('offers inputs 1 to 4', () => {
    expect(canInputOptions().map((o) => o.id)).toEqual(['1', '2', '3', '4']);
  });

  it('hides what the module does not do', async () => {
    renderForm('can');
    expect(screen.queryByText('event_form.double_click_duration')).toBeNull();
    expect(screen.queryByText('event_form.long_press_mqtt_mode')).toBeNull();
    expect(screen.queryByRole('tab', { name: /event_form\.sequences/ })).toBeNull();
    expect(screen.getByText('can.module_timing_note')).toBeTruthy();
    expect(screen.getByText('event_form.enable_triple_click')).toBeTruthy();
  });

  it("a slave Black's input points to the slave's own timings, not the module's", () => {
    renderForm('can', 'salon');
    expect(screen.getByText('can.black_timing_note')).toBeTruthy();
    expect(screen.queryByText('can.module_timing_note')).toBeNull();
  });

  it('keeps them for other sources', async () => {
    renderForm('esphome_api');
    expect(screen.getByText('event_form.long_press_mqtt_mode')).toBeTruthy();
    await userEvent.click(screen.getByRole('tab', { name: /event_form\.sequences/ }));
  });
});

// @vitest-environment jsdom
/**
 * A threshold needs a bound: above, below, or both with below above above.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/api/axios', () => ({
  default: {
    get: vi.fn(async () => ({
      data: {
        dallas: [{ id: 'salon_temp', name: 'Salon', unit: '°C' }],
        zigbee2mqtt: [
          { id: 'zigbee_0xa_temperature', name: 'Czujnik Temperature', unit: '°C', diagnostic: false },
          { id: 'zigbee_0xa_linkquality', name: 'Czujnik Linkquality', diagnostic: true },
        ],
        threshold: [{ id: 'other' }],
      },
    })),
  },
}));
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

import ThresholdForm, { thresholdErrors } from '../ThresholdForm';

const t = (key: string) => key;

describe('ThresholdForm', () => {
  afterEach(() => cleanup());

  it('needs above or below', () => {
    expect(thresholdErrors({ id: 'hot', sensor_id: 's' }, t)).toEqual(['threshold.error_bound_required']);
    expect(thresholdErrors({ id: 'hot', sensor_id: 's', above: 25 }, t)).toEqual([]);
    expect(thresholdErrors({ id: 'cold', sensor_id: 's', below: 18 }, t)).toEqual([]);
  });

  it('with both, is on between them, so below must be over above', () => {
    expect(thresholdErrors({ id: 'band', sensor_id: 's', above: 20, below: 18 }, t)).toEqual(['threshold.error_band']);
    expect(thresholdErrors({ id: 'band', sensor_id: 's', above: 18, below: 20 }, t)).toEqual([]);
  });

  it('needs a sensor, an id of its own and a hysteresis of zero or more', () => {
    expect(thresholdErrors({ name: 'Za ciepło', above: 1, hysteresis: -1 }, t, ['za_cieplo'])).toEqual([
      'threshold.error_id_duplicate', 'threshold.error_sensor_required', 'threshold.error_hysteresis',
    ]);
  });

  it('reports a missing bound to the dialog', () => {
    const onValidationChange = vi.fn();
    render(<ThresholdForm data={{ id: 'hot', sensor_id: 's' }} onChange={vi.fn()} onValidationChange={onValidationChange} attemptedSubmit />);
    expect(onValidationChange).toHaveBeenLastCalledWith(true);
    expect(screen.getByText('threshold.error_bound_required')).toBeTruthy();
  });

  it('keeps the id of a threshold being edited when it is renamed: actions and conditions use it', () => {
    const onChange = vi.fn();
    render(<ThresholdForm data={{ name: 'Za ciepło', sensor_id: 's', above: 25 }} onChange={onChange} editingIndex={0}
      existingItems={[{ name: 'Za ciepło', sensor_id: 's', above: 25 }]} />);
    fireEvent.change(screen.getByDisplayValue('Za ciepło'), { target: { value: 'Gorąco' } });
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ name: 'Gorąco', id: 'za_cieplo' }));
  });

  it('lets a new threshold\'s id follow its name', () => {
    const onChange = vi.fn();
    render(<ThresholdForm data={{ name: 'Za', sensor_id: 's', above: 25 }} onChange={onChange} />);
    fireEvent.change(screen.getByDisplayValue('Za'), { target: { value: 'Gorąco' } });
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ name: 'Gorąco', id: 'goraco' }));
  });
});

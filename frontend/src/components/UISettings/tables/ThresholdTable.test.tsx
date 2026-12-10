// @vitest-environment jsdom
/** The thresholds list reads as a table, not as the entries' raw JSON. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import ThresholdTable from './ThresholdTable';

vi.mock('../../../hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

const hot = {
  id: 'hot_room', name: 'Hot room', sensor_id: 'zigbee_temp', above: 25, hysteresis: 0.5,
  actions: { pressed: [{ action: 'mqtt' }], released: [{ action: 'mqtt' }, { action: 'mqtt' }] },
};
const band = { id: 'band', sensor_id: 'board', above: 20, below: 30 };

describe('ThresholdTable', () => {
  afterEach(cleanup);

  it('shows the sensor, the condition and how many actions each edge has', () => {
    render(<ThresholdTable items={[hot, band]} onEdit={vi.fn()} onDelete={vi.fn()} />);
    expect(screen.getAllByText('Hot room').length).toBeGreaterThan(0);
    expect(screen.getAllByText('zigbee_temp').length).toBeGreaterThan(0);
    expect(screen.getAllByText('> 25 (± 0.5)').length).toBeGreaterThan(0);
    expect(screen.getAllByText('20 … 30').length).toBeGreaterThan(0);
    expect(screen.getAllByText('threshold.pressed: 1').length).toBeGreaterThan(0);
    expect(screen.getAllByText('threshold.released: 2').length).toBeGreaterThan(0);
    expect(document.body.textContent).not.toContain('"sensor_id"');
  });
});

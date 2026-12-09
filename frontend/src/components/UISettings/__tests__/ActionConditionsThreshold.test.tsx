// @vitest-environment jsdom
/**
 * A threshold is a binary input on the controller, so a state condition on a
 * binary sensor offers it.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('@/contexts/ConfigContext', () => ({ useConfig: () => ({ hasLocation: false }) }));

import ActionConditions from '../ActionFields/ActionConditions';
import { ThresholdsContext } from '../ActionFields/thresholdsContext';

describe('a state condition on a binary sensor', () => {
  afterEach(() => cleanup());

  it('names a threshold it points at', () => {
    render(
      <ThresholdsContext.Provider value={[{ id: 'za_cieplo', name: 'Za ciepło w salonie', sensor_id: 'x' }]}>
        <ActionConditions
          action={{ condition: { type: 'state', entity: 'binary_sensor', entity_id: 'za_cieplo', state: 'on' } } as never}
          onUpdate={vi.fn()}
          t={(key: string) => key}
          allBinarySensors={[]}
        />
      </ThresholdsContext.Provider>,
    );
    expect(screen.getAllByText(/Za ciepło w salonie/).length).toBeGreaterThan(0);
  });
});

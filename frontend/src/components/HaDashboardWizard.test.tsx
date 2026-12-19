// @vitest-environment jsdom
/**
 * Irrigation and Modbus have no area step of their own: choosing only them must
 * still lead to an export, not to an empty area list with Next disabled.
 */
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import HaDashboardWizard from './HaDashboardWizard';

const get = vi.fn();

vi.mock('@/api/axios', () => ({
  default: { get: (...args: unknown[]) => get(...args) },
}));

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

afterEach(() => {
  cleanup();
  get.mockReset();
  localStorage.clear();
});

it('exports Modbus alone when every output sits in an area', async () => {
  get.mockImplementation((url: string) =>
    Promise.resolve({
      data:
        url === '/api/dashboard/meta'
          ? {
              types: {
                outputs: {
                  count: 1,
                  enabled: true,
                  entities: [{ id: 'out1', name: 'Lamp', area: 'kitchen' }],
                },
                modbus: { count: 1, enabled: true, entities: [{ id: 'meter', name: 'Meter' }] },
              },
              areas: [{ id: 'kitchen', counts: { outputs: 1 } }],
            }
          : { sections: [{ area: '📡 Meter', yaml: 'x', entity_count: 1 }], summary: { modbus: 1 } },
    }),
  );
  const user = userEvent.setup();
  render(
    <MemoryRouter>
      <HaDashboardWizard />
    </MemoryRouter>,
  );

  await user.click(await screen.findByText('dashboard_wizard.outputs'));
  await user.click(screen.getByRole('button', { name: /dashboard_wizard.next/ }));

  await waitFor(() => expect(screen.getByText('📡 Meter')).toBeTruthy());
  expect(get).toHaveBeenCalledWith('/api/dashboard/generate', {
    params: { types: 'modbus' },
  });
});

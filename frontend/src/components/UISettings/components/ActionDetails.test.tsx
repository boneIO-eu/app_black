// @vitest-environment jsdom
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import ActionDetails from './ActionDetails';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (k: string) => k }) }));

describe('ActionDetails', () => {
  it('names a remote cover by its remote_outputs entry', () => {
    render(
      <ActionDetails
        item={{ actions: { single: [{ action: 'cover', boneio_cover: 'esp_blind', action_cover: 'TOGGLE' }] } }}
        allAreas={[]}
        allOutputs={[{ device_id: 'esp', output_id: 'blind', name: 'Living blind', output_type: 'cover' }]}
        allCovers={[]}
      />,
    );
    expect(screen.getByText(/Living blind \(esp_blind\)/)).toBeTruthy();
  });
});

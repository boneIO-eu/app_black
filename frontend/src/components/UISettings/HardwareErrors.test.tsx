// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import en from '@/locales/en/common.json';
import pl from '@/locales/pl/common.json';

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string, values?: object) => `${key} ${JSON.stringify(values ?? {})}` }),
}));

import HardwareErrors from './HardwareErrors';

describe('HardwareErrors - what a start left out of config.yaml', () => {
  afterEach(cleanup);

  it.each(['action', 'interval'] as const)('names the entry and the place of an %s', (kind) => {
    render(<HardwareErrors errors={[{
      type: 'config', kind, section: 'event', id: 'btn', place: 'actions.single[0]', missing: 'boneio_output', message: 'x',
    }]} />);
    const text = screen.getByText(new RegExp(`config_left_out\\.${kind}`)).textContent;
    for (const said of ['event', 'btn', 'actions.single[0]', 'boneio_output']) expect(text).toContain(said);
    for (const words of [en, pl]) expect(words.system_update.config_left_out[kind]).toContain('{{id}}');
  });

  it('shows an entry that did not come up in the words of the controller', () => {
    render(<HardwareErrors errors={[{
      type: 'config', section: 'cover', id: 'cover', message: "cover 'blind': open relay 'up' not found (config.yaml, cover)",
    }]} />);
    expect(screen.getByText(/open relay 'up' not found/)).toBeTruthy();
  });
});

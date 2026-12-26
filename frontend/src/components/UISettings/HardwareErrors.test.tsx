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

  it('names the entry, the place and the field', () => {
    render(<HardwareErrors errors={[
      { type: 'config', kind: 'action', section: 'event', id: 'btn', place: 'actions.single[0]', missing: 'boneio_output', message: 'x' },
      { type: 'config', kind: 'number', section: 'mqtt', id: '', place: 'port', message: 'x' },
    ]} />);
    const text = screen.getByText(/config_left_out\.action/).textContent;
    for (const said of ["event 'btn', actions.single[0]", 'boneio_output']) expect(text).toContain(said);
    expect(screen.getByText(/config_left_out\.number/).textContent).toContain('"mqtt, port"');
  });

  it('has the same kinds in both languages', () => {
    const kinds = Object.entries(en.system_update.config_left_out);
    expect(Object.keys(pl.system_update.config_left_out)).toEqual(kinds.map(([kind]) => kind));
    for (const [, words] of kinds) expect(words).toContain('{{where}}');
  });

  it('shows an entry that did not come up in the words of the controller', () => {
    render(<HardwareErrors errors={[{
      type: 'config', section: 'cover', id: 'cover', message: "cover 'blind': open relay 'up' not found (config.yaml, cover)",
    }]} />);
    expect(screen.getByText(/open relay 'up' not found/)).toBeTruthy();
  });
});

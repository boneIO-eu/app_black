// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render } from '@testing-library/react';
import { withGroupPlatform } from '../helpers/coverUtils';

const captured: { items: { id: string; disabled?: boolean }[] } = { items: [] };
vi.mock('../SearchableEntityPicker', () => ({
  default: (p: { items: { id: string; disabled?: boolean }[] }) => { captured.items = p.items; return null; },
}));
// Radix Select does not open in jsdom: a native select with the same options.
vi.mock('@/components/ui/select', () => ({
  Select: ({ children }: { children: React.ReactNode }) => <select>{children}</select>,
  SelectTrigger: () => null,
  SelectValue: () => null,
  SelectContent: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  SelectItem: ({ value }: { value: string }) => <option value={value}>{value}</option>,
}));

import CoverAction from '../ActionFields/CoverAction';

const locals = [
  { id: 'a', platform: 'venetian' }, { id: 'b', platform: 'venetian' }, { id: 'c', platform: 'time_based' },
];
const options = ['OPEN', 'CLOSE', 'TILT_OPEN'];

const renderAction = (covers: unknown[], picked: string, saved = true) =>
  render(
    <CoverAction
      action={{ action: 'cover', boneio_cover: picked } as never}
      onUpdate={vi.fn()}
      t={(k: string) => k}
      allCovers={covers as never}
      allAreas={[]}
      actionCoverOptions={options}
      isCoverSaved={() => saved}
    />,
  );
const offered = (c: HTMLElement) => [...c.querySelectorAll('option')].map((o) => o.value);

describe('cover groups in the action picker', () => {
  afterEach(() => cleanup());

  it('lists a saved group as selectable', () => {
    renderAction([...locals, { id: 'g', covers: ['a', 'b'] }], 'g');
    expect(captured.items.find((i) => i.id === 'g')?.disabled).toBe(false);
  });

  it('offers tilt actions for a group of venetian covers', () => {
    const { container } = renderAction(withGroupPlatform([...locals, { id: 'g', covers: ['a', 'b'] }] as never), 'g');
    expect(offered(container)).toContain('TILT_OPEN');
  });

  it('does not offer tilt actions for a mixed group', () => {
    const { container } = renderAction(withGroupPlatform([...locals, { id: 'g', covers: ['a', 'c'] }] as never), 'g');
    expect(offered(container)).not.toContain('TILT_OPEN');
  });
});

describe('withGroupPlatform', () => {
  it('leaves plain covers alone', () => {
    expect(withGroupPlatform(locals as never)).toEqual(locals);
  });
});

// @vitest-environment jsdom
/** OpenStreetMap answers a tile request without a Referer with an "Access blocked" picture. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { cleanup, render } from '@testing-library/react';
import TilePicker from './TilePicker';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  // jsdom has no layout, and without a width the map asks for no tiles.
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(600);
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(300);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it('tells the tile server the origin of the panel, against the same-origin policy of the page', () => {
  const { container } = render(<TilePicker latitude={52.4} longitude={16.9} onPick={() => {}} />);
  const tiles = [...container.querySelectorAll('img')];
  expect(tiles.length).toBeGreaterThan(0);
  for (const tile of tiles) expect(tile.getAttribute('referrerpolicy')).toBe('origin');
});

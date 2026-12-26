// @vitest-environment jsdom
/** What the map asks of the tile server, and how it zooms. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render } from '@testing-library/react';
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

// OpenStreetMap answers a tile request without a Referer with an "Access blocked" picture.
it('tells the tile server the origin of the panel, against the same-origin policy of the page', () => {
  const { container } = render(<TilePicker latitude={52.4} longitude={16.9} onPick={() => {}} />);
  const tiles = [...container.querySelectorAll('img')];
  expect(tiles.length).toBeGreaterThan(0);
  for (const tile of tiles) expect(tile.getAttribute('referrerpolicy')).toBe('origin');
});

describe('zoom', () => {
  const zoomOf = (container: HTMLElement) => container.querySelector('img')!.src.split('/')[3];
  const show = () => render(<TilePicker latitude={52.4} longitude={16.9} onPick={() => {}} />);

  it('leaves the pointer to the buttons on the map, so that they can be clicked', () => {
    const capture = vi.fn();
    HTMLElement.prototype.setPointerCapture = capture;
    const { container, getByTitle } = show();
    fireEvent.pointerDown(getByTitle('location.map_zoom_in'));
    fireEvent.click(getByTitle('location.map_zoom_in'));
    expect(capture).not.toHaveBeenCalled();
    expect(zoomOf(container)).toBe('12');
    fireEvent.pointerDown(container.querySelector('.cursor-grab')!);
    expect(capture).toHaveBeenCalledOnce();
  });

  it('follows the wheel, one level for many small steps of a touchpad', () => {
    const { container } = show();
    const box = container.querySelector('.cursor-grab')!;
    fireEvent.wheel(box, { deltaY: -100 });
    expect(zoomOf(container)).toBe('12');
    for (let i = 0; i < 10; i++) fireEvent.wheel(box, { deltaY: 10 });
    expect(zoomOf(container)).toBe('11');
  });
});

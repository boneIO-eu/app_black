// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render } from '@testing-library/react';

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string) => key, language: 'en' }),
}));

import { DocsDock } from './DocsDock';

function mockMedia() {
  window.matchMedia = ((query: string) => ({
    matches: query.includes('min-width'),
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
  })) as unknown as typeof window.matchMedia;
}

function ready(origin: string) {
  act(() => {
    window.dispatchEvent(
      new MessageEvent('message', { origin, data: { type: 'boneio-docs-ready' } }),
    );
  });
}

describe('DocsDock', () => {
  beforeEach(() => {
    mockMedia();
    vi.useFakeTimers();
  });
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it('mounts no frame until opened', () => {
    const { container } = render(<DocsDock section="can" open={false} onClose={() => {}} />);
    expect(container.querySelector('iframe')).toBeNull();
  });

  it('follows the section', () => {
    const { container, rerender } = render(<DocsDock section="can" open onClose={() => {}} />);
    expect(container.querySelector('iframe')?.getAttribute('src')).toContain('configuration/canbus?embed=1');
    rerender(<DocsDock section="logger" open onClose={() => {}} />);
    expect(container.querySelector('iframe')?.getAttribute('src')).toContain('configuration/logger?embed=1');
  });

  it('says so for a section without a page, and keeps the dock open', () => {
    const { container, getByText } = render(<DocsDock section="nope" open onClose={() => {}} />);
    expect(container.querySelector('iframe')).toBeNull();
    expect(getByText('docs_dock.no_page')).toBeTruthy();
  });

  it('shows the offline message after 6 s without the ready message', () => {
    const { container, getByText } = render(<DocsDock section="can" open onClose={() => {}} />);
    act(() => void vi.advanceTimersByTime(6000));
    expect(container.querySelector('iframe')?.className).toBe('hidden');
    expect(getByText('docs_dock.offline')).toBeTruthy();
    expect(getByText('docs_dock.retry')).toBeTruthy();
  });

  it('shows a page that says ready after the wait', () => {
    const { container, queryByText } = render(<DocsDock section="can" open onClose={() => {}} />);
    act(() => void vi.advanceTimersByTime(6000));
    ready('https://boneio.eu');
    expect(queryByText('docs_dock.offline')).toBeNull();
    expect(container.querySelector('iframe')?.className).not.toBe('hidden');
  });

  it('ignores a ready message from another origin', () => {
    const { getByText } = render(<DocsDock section="can" open onClose={() => {}} />);
    ready('https://evil.example');
    act(() => void vi.advanceTimersByTime(6000));
    expect(getByText('docs_dock.offline')).toBeTruthy();
  });

  it('keeps the frame when boneio.eu says ready', () => {
    const { container } = render(<DocsDock section="can" open onClose={() => {}} />);
    ready('https://boneio.eu');
    act(() => void vi.advanceTimersByTime(6000));
    expect(container.querySelector('iframe')?.className).not.toBe('hidden');
  });

  it('closes on Escape', () => {
    const onClose = vi.fn();
    const { getByRole } = render(<DocsDock section="can" open onClose={onClose} />);
    fireEvent.keyDown(getByRole('complementary'), { key: 'Escape' });
    expect(onClose).toHaveBeenCalled();
  });
});

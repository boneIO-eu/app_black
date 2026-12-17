// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn(), post: vi.fn(async () => ({})) } }));

import CoverItem from './CoverItem';
import type { CoverState } from '@/hooks/useWebSocket';

const cover = (over: Partial<CoverState>): CoverState => ({
  id: 'x', name: 'X', state: 'open', position: 100, current_operation: 'idle',
  timestamp: 1, tilt: 0, kind: 'time', ...over,
});
const group = (over: Partial<CoverState> = {}) =>
  cover({ id: 'grp', name: 'Grupa', members: ['salon', 'kuchnia'], ...over });
const states = [cover({ id: 'salon', name: 'Salon' })];

const renderGroup = (g: CoverState) =>
  render(<CoverItem cover={g} action={vi.fn()} isGrid error={null} memberStates={states} />);

describe('CoverItem for a cover group', () => {
  afterEach(() => cleanup());

  it('shows its members once expanded', () => {
    renderGroup(group());
    expect(screen.queryByText('Salon')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'covers.show_members' }));
    expect(screen.getByText('Salon')).toBeTruthy();
    expect(screen.getByText('kuchnia')).toBeTruthy();
  });

  it('greys out a member without a state', () => {
    renderGroup(group());
    fireEvent.click(screen.getByRole('button', { name: 'covers.show_members' }));
    expect(screen.getByTestId('cover-member-kuchnia').className).toContain('opacity-50');
    expect(screen.getByTestId('cover-member-salon').className).not.toContain('opacity-50');
  });

  it('has no members toggle on a plain cover', () => {
    render(<CoverItem cover={cover({})} action={vi.fn()} isGrid error={null} />);
    expect(screen.queryByRole('button', { name: 'covers.show_members' })).toBeNull();
  });

  it('shows the tilt slider only for kind venetian', () => {
    const { unmount } = renderGroup(group({ kind: 'time' }));
    expect(screen.queryByText(/covers\.tilt/)).toBeNull();
    unmount();
    renderGroup(group({ kind: 'venetian' }));
    expect(screen.getAllByText(/covers\.tilt/).length).toBeGreaterThan(0);
  });
});

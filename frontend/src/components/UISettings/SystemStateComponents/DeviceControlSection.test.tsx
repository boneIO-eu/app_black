// @vitest-environment jsdom
/** Restart, reboot and shutdown ask in the panel's dialog, and only the confirm button sends. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import DeviceControlSection from './DeviceControlSection';

const post = vi.fn();

vi.mock('@/api/axios', () => ({ default: { post: (...args: unknown[]) => post(...args) } }));
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

beforeEach(() => {
  post.mockReset();
  post.mockResolvedValue({ data: {} });
});
afterEach(cleanup);

describe('DeviceControlSection', () => {
  it.each([
    ['device_management.restart_app', '/api/restart'],
    ['settings.reboot_device', '/api/reboot'],
    ['settings.shutdown_device', '/api/shutdown'],
  ])('%s is sent only after its dialog is confirmed', async (label, path) => {
    render(<DeviceControlSection />);
    await userEvent.click(screen.getByRole('button', { name: label }));
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'common.cancel' }));
    expect(post).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole('button', { name: label }));
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: label }));
    expect(post).toHaveBeenCalledWith(path);
  });
});

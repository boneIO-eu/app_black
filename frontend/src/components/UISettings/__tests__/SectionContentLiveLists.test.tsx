// @vitest-environment jsdom
/** The device list is read by one part of a page, however many are on it. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import type { ConfigSection, SettingsFormData } from '../types/section';

const get = vi.fn((url: string) => Promise.resolve({ data: url.endsWith('/all') ? { devices: [{ id: 'cellar', protocol: 'boneio_api', link: 'connected' }] } : {} }));
vi.mock('@/api/axios', () => ({ default: { get: (url: string) => get(url), post: vi.fn() } }));
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (k: string) => k, language: 'en' }) }));
vi.mock('@/hooks/useAuth', () => ({ useAuth: () => ({ isAdmin: true }) }));
const given: { _link?: string }[][] = [];
vi.mock('../ArrayTableWidget', () => ({
  default: (props: { allRemoteDevices: { _link?: string }[] }) => {
    given.push(props.allRemoteDevices);
    return null;
  },
}));

const { forgetLiveRemoteDevices } = await import('@/api/zigbee');
const { default: SectionContent } = await import('../components/SectionContent');
const formData = { remote_devices: [{ id: 'cellar', name: 'Cellar', protocol: 'boneio_api' }] } as unknown as SettingsFormData;
const show = (activeSection: string) => render(
  <MemoryRouter>
    <SectionContent
      activeSection={activeSection} formData={formData} originalData={formData} isDirty={false} schemaLoaded
      activeSectionData={{ name: activeSection, schema: {}, normalizedSchema: {}, uiSchema: {}, data: [] } as unknown as ConfigSection}
      onSectionChange={() => {}} onSaveSection={async () => true}
    />
  </MemoryRouter>,
);
const asked = () => get.mock.calls.filter(([url]) => url === '/api/remote-devices/all').length;

beforeEach(() => forgetLiveRemoteDevices());
afterEach(() => cleanup());

it('is read once per turn on the Remote devices page, with a device unfolded', async () => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
  try {
    show('remote_devices');
    fireEvent.click(screen.getByText('Cellar'));
    await vi.advanceTimersByTimeAsync(100);
    const before = asked();
    await vi.advanceTimersByTimeAsync(5000);
    expect(asked() - before).toBe(1);
  } finally {
    vi.useRealTimers();
  }
});

it.each(['output', 'cover', 'sensor', 'areas'])('is not read for %s, which has nothing to pick from it', async (section) => {
  const before = asked();
  show(section);
  await new Promise((r) => setTimeout(r, 20));
  expect(asked()).toBe(before);
});

it('reaches the forms that pick from it', async () => {
  show('remote_inputs');
  await waitFor(() => expect(given[given.length - 1][0]._link).toBe('connected'));
});

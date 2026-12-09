// @vitest-environment jsdom
/** A panel link from the MCP add tool opens the ESPHome device filled in, once. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import type { ConfigRecord } from '@/types/jsonSchema';

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock('../../../hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock('../components/TableRenderer', () => ({ default: () => null }));
vi.mock('../components/EditItemDialog', () => ({
  default: (props: { open: boolean; editingItem: ConfigRecord }) =>
    props.open ? <pre data-testid="editing">{JSON.stringify(props.editingItem)}</pre> : null,
}));

const { default: ArrayTableWidget } = await import('../ArrayTableWidget');

const device = {
  id: 'dimmer_salon', name: 'dimmer salon', protocol: 'esphome_api', device_type: 'esphome',
  esphome_api: { host: '10.0.0.5', port: 6053 },
};

describe('ArrayTableWidget add-device link', () => {
  afterEach(() => cleanup());

  it('opens the device for adding and reports the link used', () => {
    const opened = vi.fn();
    render(
      <ArrayTableWidget value={[]} onChange={vi.fn()} schema={{}} sectionType="remote_devices"
        addDevice={device} onEditItemOpened={opened} />,
    );
    const item = JSON.parse(screen.getByTestId('editing').textContent!);
    expect(item).toMatchObject({
      id: 'dimmer_salon', protocol: 'esphome_api',
      esphome_api: { host: '10.0.0.5', port: 6053, encryption_key: '' },
    });
    expect(opened).toHaveBeenCalledTimes(1);
  });

  it('ignores the link in any other section', () => {
    render(<ArrayTableWidget value={[]} onChange={vi.fn()} schema={{}} sectionType="output" addDevice={device} />);
    expect(screen.queryByTestId('editing')).toBeNull();
  });
});

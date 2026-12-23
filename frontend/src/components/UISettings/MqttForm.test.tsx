// @vitest-environment jsdom
/** Settings → MQTT: turning off what the controller sends asks first, and says what is lost. */
import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import en from '@/locales/en/common.json';
import pl from '@/locales/pl/common.json';
import MqttForm, { type MqttFormData } from './MqttForm';

const get = vi.fn();
vi.mock('@/api/axios', () => ({ default: { get: (...args: unknown[]) => get(...args), post: vi.fn() } }));
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('./mqttTls/MqttTlsSettings', () => ({ default: () => null }));

const saved: MqttFormData[] = [];
function Form({ start }: { start: MqttFormData }) {
  const [data, setData] = useState(start);
  return <MqttForm data={data} onChange={(next) => { saved.push(next); setData(next); }} />;
}

const box = (label: string) => screen.getByText(label).closest('label')!.querySelector('input') as HTMLInputElement;
const native = (enabled: boolean) => get.mockResolvedValue({ data: { config: { native_api: { enabled } } } });

beforeEach(() => {
  saved.length = 0;
  get.mockReset();
});
afterEach(cleanup);

describe('MqttForm: what the controller sends', () => {
  it('is on when the configuration says nothing', () => {
    render(<Form start={{ host: 'broker' }} />);
    expect(box('mqtt_config.publish_own').checked).toBe(true);
    expect(box('mqtt_config.enable_ha_discovery').disabled).toBe(false);
  });

  it('turns off only after the question, and keeps the two switches it overrides as they were', async () => {
    native(true);
    render(<Form start={{ host: 'broker', ha_discovery: { enabled: true }, send_boneio_autodiscovery: true }} />);
    await userEvent.click(box('mqtt_config.publish_own'));
    let dialog = await screen.findByRole('dialog');
    expect(dialog.textContent).toContain('mqtt_config.publish_own_off_confirm');
    expect(dialog.textContent).not.toContain('mqtt_config.publish_own_no_native');
    await userEvent.click(within(dialog).getByRole('button', { name: 'common.cancel' }));
    expect(saved).toEqual([]);

    await userEvent.click(box('mqtt_config.publish_own'));
    dialog = await screen.findByRole('dialog');
    await userEvent.click(within(dialog).getByRole('button', { name: 'templates.turn_off' }));
    expect(saved).toEqual([
      { host: 'broker', ha_discovery: { enabled: true }, send_boneio_autodiscovery: true, publish_own: false },
    ]);
    expect(box('mqtt_config.enable_ha_discovery').disabled).toBe(true);
    expect(box('mqtt_config.send_boneio_autodiscovery').disabled).toBe(true);
    expect(box('mqtt_config.receive_boneio_autodiscovery').disabled).toBe(false);
    expect((screen.getByRole('button', { name: 'mqtt_config.resend_ha_discovery_btn' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText('mqtt_config.resend_not_published')).toBeTruthy();

    await userEvent.click(box('mqtt_config.publish_own')); // back on: no question
    expect(saved[saved.length - 1]).toMatchObject({ publish_own: true });
  });

  it('warns, and still lets through, when the native API is off', async () => {
    native(false);
    render(<Form start={{ host: 'broker' }} />);
    await userEvent.click(box('mqtt_config.publish_own'));
    const dialog = await screen.findByRole('dialog');
    expect(dialog.textContent).toContain('mqtt_config.publish_own_no_native');
    await userEvent.click(within(dialog).getByRole('button', { name: 'templates.turn_off' }));
    expect(saved[saved.length - 1]).toMatchObject({ publish_own: false });
  });

  it('claims nothing about the native API when it cannot be read', async () => {
    get.mockRejectedValue(new Error('timeout'));
    render(<Form start={{ host: 'broker' }} />);
    await userEvent.click(box('mqtt_config.publish_own'));
    expect((await screen.findByRole('dialog')).textContent).not.toContain('mqtt_config.publish_own_no_native');
  });

  it('is worded in both languages, with the product named in full', () => {
    for (const locale of [en, pl]) {
      const words = locale.mqtt_config;
      expect(words.publish_own && words.publish_own_help && words.publish_own_no_native).toBeTruthy();
      expect(`${words.publish_own_help} ${words.publish_own_off_confirm}`).not.toMatch(/(?<!boneIO )Black/);
    }
  });
});

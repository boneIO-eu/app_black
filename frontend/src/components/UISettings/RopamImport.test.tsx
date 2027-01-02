// @vitest-environment jsdom
/** Settings → Remote devices: importing the inputs and outputs of a Ropam panel from its Home Assistant file. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import RopamImport from './RopamImport';
import { notAppliedList, recordNotApplied } from '@/api/notApplied';
import { CONFIG_SAVED_ELSEWHERE } from '@/components/canNodes';

const post = vi.fn();

vi.mock('@/api/axios', () => ({ default: { post: (...args: unknown[]) => post(...args) } }));
vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string, vars?: Record<string, string | number>) => (vars ? `${key} ${Object.values(vars).join()}` : key) }),
}));

const FILE = 'neogsm64ipc4:\n  mqtt:\n    binary_sensor: []\n';
const row = (input_id: string, kind: string, selected: boolean, exists = false) => ({
  input_id, kind, selected, exists, name: `Name ${input_id}`, topic: `n64/c4/${input_id}`,
});
const PREVIEW = {
  device: { id: 'ropam_c4', name: 'Ropam c4' },
  inputs: [row('in2', 'binary_sensor', true, true), row('in3', 'binary_sensor', true),
    { ...row('out1', 'switch', true), command_topic: 'n64/c4/cmd/out/1' }, row('out2', 'switch', false)],
  skipped: { sensor: 1 },
};

function choose(text: string) {
  render(<RopamImport />);
  fireEvent.click(screen.getByText('remote_devices.ropam_button'));
  const input = document.querySelector('input[type="file"]') as HTMLInputElement;
  fireEvent.change(input, { target: { files: [new File([text], 'neo64config.yaml')] } });
}

describe('RopamImport', () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it('previews the file, ticks the new lines, and adds what is ticked', async () => {
    post.mockResolvedValueOnce({ data: PREVIEW }).mockResolvedValueOnce({ data: { saved: true } });
    const reloaded = vi.fn();
    window.addEventListener(CONFIG_SAVED_ELSEWHERE, reloaded);
    choose(FILE);

    await screen.findByText('Name in3');
    expect(post).toHaveBeenCalledWith('/api/remote-devices/import/ropam/preview', { content: FILE });
    // The outputs lead, each with the topic it is switched on.
    expect(screen.getByText('n64/c4/cmd/out/1')).toBeTruthy();
    const [out1, in2, in3, out2] = screen.getAllByRole('checkbox') as HTMLInputElement[];
    expect([in2.checked, in2.disabled]).toEqual([true, true]);
    expect([out1.checked, in3.checked, out2.checked]).toEqual([true, true, false]);
    expect(screen.getByText('remote_devices.ropam_exists')).toBeTruthy();
    expect(screen.getByText('remote_devices.ropam_skipped 1')).toBeTruthy();

    fireEvent.click(out2);
    fireEvent.click(screen.getByText('remote_devices.ropam_confirm 3'));
    await waitFor(() => expect(reloaded).toHaveBeenCalled());
    expect(post).toHaveBeenLastCalledWith('/api/remote-devices/import/ropam', { content: FILE, selected: ['in3', 'out1', 'out2'] });
    window.removeEventListener(CONFIG_SAVED_ELSEWHERE, reloaded);
  });

  it('records what was added and does not run, and leaves other reasons', async () => {
    recordNotApplied(['remote_devices'], [{ section: 'remote_devices', error: 'id taken' }]);
    const failed = { section: 'remote_inputs', error: 'no bridge' };
    post.mockResolvedValueOnce({ data: PREVIEW })
      .mockResolvedValueOnce({ data: { saved: true, applied: false, not_applied: [failed] } });
    choose(FILE);
    await screen.findByText('Name in3');
    fireEvent.click(screen.getByText('remote_devices.ropam_confirm 2'));
    await waitFor(() => expect(notAppliedList()).toHaveLength(2));
    expect(notAppliedList().map((e) => e.section)).toEqual(['remote_devices', 'remote_inputs']);
  });

  it('shows why a file cannot be imported', async () => {
    post.mockRejectedValueOnce({ response: { status: 422, data: { detail: 'The file has no mqtt section of a Home Assistant package.' } } });
    choose('homeassistant: {}\n');
    expect((await screen.findByRole('alert')).textContent).toBe('The file has no mqtt section of a Home Assistant package.');
    expect((screen.getByText(/remote_devices.ropam_confirm/) as HTMLButtonElement).disabled).toBe(true);
  });
});

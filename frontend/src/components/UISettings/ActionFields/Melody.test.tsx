// @vitest-environment jsdom
/** The melody of an output action: offered on a buzzer only, and gone with whatever it does not go with. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import axios from '@/api/axios';
import ActionFields from '../ActionFields';
import OutputAction from './OutputAction';
import { MELODIES, applyActionUpdate, cleanActionFields } from './helpers';
import { actionSummary } from '../helpers/actionSummary';
import ActionDetails from '../components/ActionDetails';
import { applyAiConfigResponse, buildAiConfigContext } from '../helpers/aiConfig';
import { stripHiddenAndDefaults } from '../helpers/configSchemaUtils';
import en from '@/locales/en/common.json';
import pl from '@/locales/pl/common.json';
import schema from '../../../../../boneio/webui/schema/schedule.schema.json';
import type { OutputEntity } from '@/types/config';

const t = (key: string) => key;
vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn(() => new Promise(() => {})), post: vi.fn() } }));
// Conditions read the config context; nothing here depends on them.
vi.mock('./ActionConditions', () => ({ default: () => null }));
// The select does not open in jsdom: a native one with the same props.
vi.mock('@/components/ui/select', () => ({
  Select: ({ value, onValueChange, children }: { value: string; onValueChange: (v: string) => void; children: React.ReactNode }) => (
    <select value={value} onChange={(e) => onValueChange(e.target.value)}>{children}</select>
  ),
  SelectTrigger: () => null,
  SelectValue: () => null,
  SelectContent: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  SelectItem: ({ value, children }: { value: string; children: React.ReactNode }) => <option value={value}>{children}</option>,
}));
vi.mock('../SearchableEntityPicker', () => ({
  default: ({ onChange }: { onChange: (id: string) => void }) => <button onClick={() => onChange('lamp')}>pick the lamp</button>,
}));

const OUTPUTS = [
  { id: 'siren', name: 'Siren', boneio_output: 'Buzzer', output_type: 'switch' },
  { id: 'lamp', boneio_output: 'out_01', output_type: 'light' },
  { id: 'far', device_id: 'other', output_id: 'buzzer', output_type: 'switch' },
] as OutputEntity[];

let current: Record<string, unknown> = {};
function Editor({ action }: { action: Record<string, unknown> }) {
  const [value, setValue] = useState(action);
  current = value;
  return (
    <OutputAction
      action={value} t={t} allOutputs={OUTPUTS} allOutputGroups={[]} actionOutputOptions={['TOGGLE', 'ON', 'OFF']}
      onUpdate={(field, next) => setValue((was) => applyActionUpdate(was, field, next))}
    />
  );
}
const PLAY = { action: 'output', boneio_output: 'siren', action_output: 'ON', melody: 'sos' };
const command = () => screen.getAllByRole('combobox')[0] as HTMLSelectElement;
const melody = () => screen.getAllByRole('combobox')[1] as HTMLSelectElement;
const play = () => screen.getByRole('button', { name: 'actions.melody_play' }) as HTMLButtonElement;

afterEach(() => { cleanup(); vi.clearAllMocks(); });

describe('melody in the action editor', () => {
  it('is offered on a buzzer and on no other output', () => {
    render(<Editor action={{ action: 'output', boneio_output: 'siren' }} />);
    expect([...melody().options].map((o) => o.value)).toEqual(['none', ...MELODIES]);
    expect(play().disabled).toBe(true);
    for (const boneio_output of ['lamp', 'far', '']) {
      cleanup();
      render(<Editor action={{ action: 'output', boneio_output }} />);
      expect(screen.queryByText('actions.melody')).toBeNull();
    }
  });

  it('means turning on, and goes when another command is chosen', async () => {
    render(<Editor action={{ action: 'output', boneio_output: 'siren', action_output: 'TOGGLE' }} />);
    await userEvent.selectOptions(melody(), 'doorbell');
    expect(current).toEqual({ ...PLAY, melody: 'doorbell' });
    await userEvent.selectOptions(command(), 'OFF');
    expect(current).toEqual({ action: 'output', boneio_output: 'siren', action_output: 'OFF' });
    await userEvent.selectOptions(melody(), 'sos');
    await userEvent.selectOptions(melody(), 'none');
    expect(current).toEqual({ action: 'output', boneio_output: 'siren', action_output: 'ON' });
  });

  it('shows the command a melody without one has', () => {
    render(<Editor action={{ action: 'output', boneio_output: 'siren', melody: 'sos' }} />);
    expect(command().value).toBe('ON');
  });

  it('goes with the buzzer when another output is picked', async () => {
    render(<Editor action={PLAY} />);
    await userEvent.click(screen.getByText('pick the lamp'));
    expect(current).toEqual({ action: 'output', boneio_output: 'lamp', action_output: 'ON' });
  });

  it('can be taken off an output that is no buzzer any more', async () => {
    render(<Editor action={{ ...PLAY, boneio_output: 'lamp' }} />);
    await userEvent.selectOptions(melody(), 'none');
    expect(current.melody).toBeUndefined();
  });

  it('stays turning on when the melody of an action without a command is taken off', async () => {
    render(<Editor action={{ action: 'output', boneio_output: 'siren', melody: 'sos' }} />);
    await userEvent.selectOptions(melody(), 'none');
    expect(current).toEqual({ action: 'output', boneio_output: 'siren', action_output: 'ON' });
  });

  it('says that turning on without a melody goes on', async () => {
    render(<Editor action={PLAY} />);
    expect(screen.getByText('actions.melody_none_on')).toBeTruthy();
    await userEvent.selectOptions(command(), 'OFF');
    expect(screen.queryByText('actions.melody_none_on')).toBeNull();
    expect(screen.getByText('actions.melody_none')).toBeTruthy();
  });

  it('goes from a remote output with another command', async () => {
    render(<Editor action={{ ...PLAY, boneio_output: 'far' }} />);
    await userEvent.selectOptions(command(), 'OFF');
    expect(current).toEqual({ action: 'output', boneio_output: 'far', action_output: 'OFF' });
  });

  it('is refused by the test of the action in words', async () => {
    vi.mocked(axios.post).mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: 'on', message: 'x' } } } });
    render(
      <ActionFields action={PLAY} index={0} onUpdate={vi.fn()} allOutputs={OUTPUTS} allOutputGroups={[]} allCovers={[]} allAreas={[]}
        actionTypeOptions={['output']} actionOutputOptions={['ON']} actionCoverOptions={[]} />,
    );
    await userEvent.click(screen.getByTitle('event_form.test_action'));
    expect((await screen.findByText('event_form.test_action_error')).title).toBe('actions.melody_refused_on');
  });

  it('plays now', async () => {
    vi.mocked(axios.post).mockResolvedValueOnce({ data: { status: 'ok' } });
    render(<Editor action={PLAY} />);
    await userEvent.click(play());
    expect(axios.post).toHaveBeenCalledWith('/api/outputs/siren/melody', { melody: 'sos' });
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it.each([
    [{ status: 409, data: { detail: { code: 'on', message: 'x' } } }, 'actions.melody_refused_on'],
    [{ status: 409, data: { detail: { code: 'interlock', message: 'x' } } }, 'actions.melody_refused_interlock'],
    [{ status: 404, data: { detail: 'Output not found' } }, 'actions.melody_refused_gone'],
    [{ status: 500, data: {} }, 'actions.melody_failed'],
    [undefined, 'actions.melody_failed'],
  ])('says why it does not play', async (response, said) => {
    vi.mocked(axios.post).mockRejectedValueOnce({ response });
    render(<Editor action={PLAY} />);
    await userEvent.click(play());
    expect((await screen.findByRole('alert')).textContent).toBe(said);
  });
});

describe('melody wherever an action is copied or described', () => {
  it('is what the controller takes', () => {
    const action = schema.properties.schedule.items.properties.actions.items.oneOf
      .find((one) => 'melody' in one.properties)!.properties as unknown as { melody: { enum: string[] } };
    expect(action.melody.enum).toEqual([...MELODIES]);
  });

  it('has a name in both languages', () => {
    for (const texts of [en.actions, pl.actions] as Record<string, string>[]) {
      expect(MELODIES.filter((name) => !texts[`melody_${name}`])).toEqual([]);
    }
  });

  it('stays with an output action and goes with another type', () => {
    expect(cleanActionFields('output', PLAY)).toEqual(PLAY);
    expect(cleanActionFields('virtual_switch', PLAY)).not.toHaveProperty('melody');
    expect(stripHiddenAndDefaults([{ actions: { single: [PLAY] } }], {})).toEqual([{ actions: { single: [PLAY] } }]);
  });

  it('is named in a list of actions', () => {
    const english = (key: string) => (en.actions as Record<string, string>)[key.replace('actions.', '')] ?? key;
    expect(actionSummary(PLAY, english, { allOutputs: OUTPUTS })).toBe('Melody SOS: Siren');
    render(<ActionDetails item={{ actions: { single: [PLAY] } }} allAreas={[]} allOutputs={OUTPUTS} allCovers={[]} />);
    expect(screen.getByText('actions.melody melody sos')).toBeTruthy();
  });

  const options = { actionTypeOptions: ['output'], actionOutputOptions: ['TOGGLE', 'ON', 'OFF'], actionCoverOptions: [] };

  it('is there for an assistant to read', () => {
    const context = buildAiConfigContext({
      entityType: 'event', data: {}, schema: {}, allOutputs: OUTPUTS,
      allConfiguredInputs: [{ boneio_input: 'in_01', actions: { single: [PLAY] } }], ...options,
    } as unknown as Parameters<typeof buildAiConfigContext>[0]);
    expect(context.available_outputs.map((o) => 'plays_melodies' in o && !!o.plays_melodies)).toEqual([true, false, false]);
    expect(context.melody_options).toEqual([...MELODIES]);
    expect(context.configured_inputs[0].actions).toEqual({ single: ['output:siren ON melody:sos'] });
  });

  it('comes back from an assistant, unless there is no such melody', () => {
    const answer = (name: string) => applyAiConfigResponse({
      entityType: 'event', data: {}, schema: {}, t, ...options,
      responseText: JSON.stringify({ version: 1, entity_type: 'event', apply_to: 'current_form',
        changes: { actions: { single: [{ ...PLAY, melody: name }] } } }),
    } as unknown as Parameters<typeof applyAiConfigResponse>[0]);
    expect(answer('sos').errors).toEqual([]);
    expect(answer('sos').data?.actions).toEqual({ single: [PLAY] });
    expect(answer('tada').errors).toHaveLength(1);
  });
});

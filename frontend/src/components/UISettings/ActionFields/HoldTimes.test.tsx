// @vitest-environment jsdom
/** Hold times of an action: not offered where the device cannot tell how long the button is held. */
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import ActionFields, { type ActionFieldsProps } from '../ActionFields';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('./ActionConditions', () => ({ default: () => null }));

const show = (extra: Partial<ActionFieldsProps>, action: object = {}) => render(
  <ActionFields
    action={{ action: 'mqtt', topic: 't', action_mqtt_msg: 'go', ...action }} index={0} onUpdate={vi.fn()}
    allOutputs={[]} allOutputGroups={[]} allCovers={[]} allAreas={[]}
    actionTypeOptions={['mqtt']} actionOutputOptions={[]} actionCoverOptions={[]} clickType="long" {...extra}
  />,
);
const offered = () => screen.queryByPlaceholderText('event_form.min_duration_ms') !== null;
const says = (key: string) => screen.queryByText(`event_form.${key}`) !== null;
const remote = [{ id: 'can_btn', remote_source: 'can' }, { id: 'mqtt_btn', remote_source: 'mqtt' }];

afterEach(cleanup);

it.each(['long', 'double_then_long', 'single_then_long'] as const)('says why a %s of a button on CAN has none', (clickType) => {
  show({ clickType, inputSource: 'can' }, { min_duration: 3000 });
  expect(offered()).toBe(false);
  expect(says('hold_time_unknown')).toBe(true);
  // A limit that does not apply is in the way of nothing.
  expect(says('repeat_on_hold')).toBe(true);
});

it('knows the source where only the input is named, as in Teach mode', () => {
  show({ allRemoteInputs: remote, excludeEntityId: 'can_btn' });
  expect([offered(), says('hold_time_unknown')]).toEqual([false, true]);
  cleanup();
  show({ allRemoteInputs: remote, excludeEntityId: 'mqtt_btn' });
  expect([offered(), says('hold_time_told')]).toEqual([true, true]);
});

it('offers them for an input of this controller with nothing to add, and not for a click', () => {
  show({ allRemoteInputs: remote, excludeEntityId: 'in_01' });
  expect([offered(), says('hold_time_unknown'), says('hold_time_told')]).toEqual([true, false, false]);
  cleanup();
  show({ clickType: 'single', inputSource: 'can' });
  expect([offered(), says('hold_time_unknown')]).toEqual([false, false]);
});

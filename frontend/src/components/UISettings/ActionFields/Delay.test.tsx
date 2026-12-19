// @vitest-environment jsdom
/** Delay before an action: where the field is offered and what it starts as. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import ActionFields, { type ActionFieldsProps } from '../ActionFields';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
// Conditions read the config context; nothing here depends on them.
vi.mock('./ActionConditions', () => ({ default: () => null }));

const mqtt = { action: 'mqtt', topic: 't', action_mqtt_msg: 'go' };

function renderAction(extra: Partial<ActionFieldsProps>, action: Record<string, unknown> = mqtt) {
  const onUpdate = vi.fn();
  render(
    <ActionFields
      action={action}
      index={0}
      onUpdate={onUpdate}
      allOutputs={[]}
      allOutputGroups={[]}
      allCovers={[]}
      allAreas={[]}
      actionTypeOptions={['mqtt']}
      actionOutputOptions={[]}
      actionCoverOptions={[]}
      {...extra}
    />,
  );
  return onUpdate;
}

const delayToggle = () => screen.getByText('actions.delay_execution').closest('label')!.querySelector('input')!;

describe('ActionFields - delay', () => {
  afterEach(() => cleanup());

  it.each(['single', 'triple', 'double_then_long'] as const)('a %s click offers it, starting at 2s with nothing cancelling it', (clickType) => {
    const onUpdate = renderAction({ clickType });
    expect(screen.getByText('actions.delay_click_hint')).toBeTruthy();
    fireEvent.click(delayToggle());
    expect(onUpdate).toHaveBeenLastCalledWith('delay', '2s');
  });

  it('a click may be cancelled by another click type', () => {
    renderAction({ clickType: 'single' }, { ...mqtt, delay: '2s' });
    expect(screen.getByText('quick_action.click_types.triple')).toBeTruthy();
    expect(screen.queryByText('actions.event_pressed')).toBeNull();
  });

  it('a virtual switch offers it with no cancel events', () => {
    const onUpdate = renderAction({ delayFor: 'virtual_switch' });
    expect(screen.getByText('actions.delay_switch_hint')).toBeTruthy();
    fireEvent.click(delayToggle());
    expect(onUpdate).toHaveBeenLastCalledWith('delay', '2s');

    cleanup();
    renderAction({ delayFor: 'virtual_switch' }, { ...mqtt, delay: '2s' });
    expect(screen.queryByText('actions.delay_cancel_on')).toBeNull();
  });

  it('a binary sensor keeps its 2min with the opposite event cancelling', () => {
    const onUpdate = renderAction({ clickType: 'released' });
    fireEvent.click(delayToggle());
    expect(onUpdate).toHaveBeenLastCalledWith('__batch', { delay: '2min', delay_cancel_on: ['pressed'] });
  });

  it('a schedule or a threshold does not offer it', () => {
    renderAction({});
    expect(screen.queryByText('actions.delay_execution')).toBeNull();
  });

  it('an action repeating on hold does not offer it', () => {
    renderAction({ clickType: 'long' }, { ...mqtt, repeat: true });
    expect(screen.queryByText('actions.delay_execution')).toBeNull();
  });
});

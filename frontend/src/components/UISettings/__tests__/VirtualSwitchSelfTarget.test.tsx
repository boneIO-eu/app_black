// @vitest-environment jsdom
/** A switch may set itself only as a delayed step back to the other state. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render } from '@testing-library/react';
import VirtualSwitchForm from '../VirtualSwitchForm';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('../../../hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('../widgets/AreaSelect', () => ({ default: () => null }));

function hasErrors(edge: 'on_turn_on' | 'on_turn_off', action: Record<string, unknown>): boolean {
  const onValidationChange = vi.fn();
  render(
    <VirtualSwitchForm
      data={{ id: '', name: 'Guests', actions: { [edge]: [{ action: 'virtual_switch', boneio_virtual_switch: 'guests', ...action }] } }}
      onChange={() => {}}
      onValidationChange={onValidationChange}
    />,
  );
  const calls = onValidationChange.mock.calls;
  return calls[calls.length - 1]?.[0] as boolean;
}

describe('VirtualSwitchForm - setting itself', () => {
  afterEach(() => cleanup());

  it.each([
    ['on_turn_on', { action_output: 'OFF', delay: '2h' }, false],
    ['on_turn_off', { action_output: 'ON', delay: '10s' }, false],
    ['on_turn_on', { action_output: 'OFF' }, true],
    ['on_turn_on', { action_output: 'TOGGLE', delay: '2h' }, true],
    ['on_turn_on', { action_output: 'ON', delay: '2h' }, true],
  ] as const)('%s %o → refused: %s', (edge, action, refused) => {
    expect(hasErrors(edge, action)).toBe(refused);
  });
});

import type { InputState } from '@/hooks/useWebSocket';

/**
 * The settings section an input is edited in. A threshold is a remote input
 * by class (its pin is `threshold:<sensor_id>`) but has its own section; the
 * backend tells them apart the same way (`learn._input_section`).
 */
export const inputSettingsSection = (state: Pick<InputState, 'pin' | 'remote'>): string => {
  if ((state.pin || '').startsWith('threshold:')) return 'threshold';
  return state.remote ? 'remote_inputs' : 'local_inputs';
};

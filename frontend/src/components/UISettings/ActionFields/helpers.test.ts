import { describe, it, expect } from 'vitest';
import {
  applyActionUpdate,
  cleanActionFields,
  validateAction,
  validateCondition,
  coverSupportsTilt,
  filterCoverActionsByTilt,
  filterCoverActionsByPosition,
  coverDataForAction,
  TILT_ACTIONS,
} from './helpers';

// ---------------------------------------------------------------------------
// cleanActionFields
// ---------------------------------------------------------------------------

describe('cleanActionFields', () => {
  it('returns only action when switching to unknown type with no prior fields', () => {
    const result = cleanActionFields('output', {});
    expect(result).toEqual({ action: 'output' });
  });

  // --- output_over_mqtt → remote_output (the bug scenario) ---
  it('strips boneio_id when switching from output_over_mqtt to remote_output', () => {
    const prior = {
      action: 'output_over_mqtt',
      boneio_id: 'boneio_led',
      boneio_output: 'OUT_01',
      action_output: 'TOGGLE',
    };
    const result = cleanActionFields('remote_output', prior);
    expect(result.boneio_id).toBeUndefined();
    expect(result.action).toBe('remote_output');
  });

  it('strips boneio_id when switching from cover_over_mqtt to remote_cover', () => {
    const prior = {
      action: 'cover_over_mqtt',
      boneio_id: 'boneio_main',
      boneio_cover: 'blinds_01',
      action_cover: 'TOGGLE',
    };
    const result = cleanActionFields('remote_cover', prior);
    expect(result.boneio_id).toBeUndefined();
    expect(result.action).toBe('remote_cover');
  });

  it('strips remote_device and output_id when switching from remote_output to output', () => {
    const prior = {
      action: 'remote_output',
      remote_device: 'boneio_led',
      output_id: 'chr_02',
      action_output: 'TOGGLE',
      brightness: 200,
    };
    const result = cleanActionFields('output', prior);
    expect(result.remote_device).toBeUndefined();
    expect(result.output_id).toBeUndefined();
    expect(result.brightness).toBeUndefined();
    expect(result.action).toBe('output');
  });

  it('keeps boneio_output when switching from output to output_over_mqtt', () => {
    const prior = {
      action: 'output',
      boneio_output: 'OUT_05',
      action_output: 'ON',
    };
    const result = cleanActionFields('output_over_mqtt', prior);
    expect(result.boneio_output).toBe('OUT_05');
    expect(result.action_output).toBe('ON');
    expect(result.action).toBe('output_over_mqtt');
  });

  it('keeps boneio_id when switching from output_over_mqtt to cover_over_mqtt', () => {
    const prior = {
      action: 'output_over_mqtt',
      boneio_id: 'boneio_remote',
      boneio_output: 'OUT_01',
    };
    const result = cleanActionFields('cover_over_mqtt', prior);
    expect(result.boneio_id).toBe('boneio_remote');
    expect(result.boneio_output).toBeUndefined();
    expect(result.action).toBe('cover_over_mqtt');
  });

  it('preserves shared fields (min_duration, max_duration, repeat, repeat_interval) across all types', () => {
    const prior = {
      action: 'output',
      min_duration: 500,
      max_duration: 2000,
      repeat: true,
      repeat_interval: '800ms',
      boneio_output: 'OUT_01',
    };
    const result = cleanActionFields('mqtt', prior);
    expect(result.min_duration).toBe(500);
    expect(result.max_duration).toBe(2000);
    expect(result.repeat).toBe(true);
    expect(result.repeat_interval).toBe('800ms');
    expect(result.boneio_output).toBeUndefined();
  });

  it('preserves delay and delay_cancel_on when switching action types', () => {
    const prior = {
      action: 'output',
      boneio_output: 'OUT_01',
      action_output: 'OFF',
      delay: '2min',
      delay_cancel_on: ['pressed'],
    };
    const result = cleanActionFields('remote_output', prior);
    expect(result.delay).toBe('2min');
    expect(result.delay_cancel_on).toEqual(['pressed']);
    expect(result.action).toBe('remote_output');
    // Type-specific fields from output should be stripped
    expect(result.boneio_output).toBeUndefined();
  });

  it('preserves delay without delay_cancel_on', () => {
    const prior = {
      action: 'output',
      boneio_output: 'OUT_01',
      delay: '30s',
    };
    const result = cleanActionFields('mqtt', prior);
    expect(result.delay).toBe('30s');
    expect(result.delay_cancel_on).toBeUndefined();
  });

  it('does not carry over undefined delay fields', () => {
    const prior = {
      action: 'output',
      boneio_output: 'OUT_01',
      delay: undefined,
      delay_cancel_on: undefined,
    };
    const result = cleanActionFields('mqtt', prior);
    expect('delay' in result).toBe(false);
    expect('delay_cancel_on' in result).toBe(false);
  });

  it('strips light-specific fields (brightness, rgb, transition) when switching from remote_output to output', () => {
    const prior = {
      action: 'remote_output',
      remote_device: 'wled_strip',
      output_id: 'light_1',
      brightness: 128,
      rgb: [255, 0, 0],
      transition: '1s',
      colors: [[255, 0, 0], [0, 255, 0]],
    };
    const result = cleanActionFields('output', prior);
    expect(result.brightness).toBeUndefined();
    expect(result.rgb).toBeUndefined();
    expect(result.transition).toBeUndefined();
    expect(result.colors).toBeUndefined();
  });

  it('keeps remote_device when switching from remote_output to remote_cover', () => {
    const prior = {
      action: 'remote_output',
      remote_device: 'esphome_garage',
      output_id: 'relay_1',
      action_output: 'TOGGLE',
    };
    const result = cleanActionFields('remote_cover', prior);
    expect(result.remote_device).toBe('esphome_garage');
    expect(result.output_id).toBeUndefined();
    expect(result.action).toBe('remote_cover');
  });

  it('does not carry over undefined values', () => {
    const prior = { action: 'output', boneio_output: undefined };
    const result = cleanActionFields('output', prior);
    expect('boneio_output' in result).toBe(false);
  });
});

// ---------------------------------------------------------------------------
// validateAction
// ---------------------------------------------------------------------------

const t = (key: string) => key;

describe('validateAction', () => {
  it('returns error when action type is missing', () => {
    expect(validateAction({}, t)).toBe('event_form.validation_action_type_required');
  });

  // output
  it('returns error for output without boneio_output', () => {
    expect(validateAction({ action: 'output' }, t)).toBe('event_form.validation_output_required');
  });

  it('returns null for valid output action', () => {
    expect(validateAction({ action: 'output', boneio_output: 'OUT_01' }, t)).toBeNull();
  });

  // cover
  it('returns error for cover without boneio_cover', () => {
    expect(validateAction({ action: 'cover' }, t)).toBe('event_form.validation_cover_required');
  });

  it('returns null for valid cover action', () => {
    expect(validateAction({ action: 'cover', boneio_cover: 'blind_01' }, t)).toBeNull();
  });

  // mqtt
  it('returns error for mqtt without topic', () => {
    expect(validateAction({ action: 'mqtt' }, t)).toBe('event_form.validation_topic_required');
  });

  it('returns null for valid mqtt action', () => {
    expect(validateAction({ action: 'mqtt', topic: 'home/light/set' }, t)).toBeNull();
  });

  // output_over_mqtt
  it('returns error for output_over_mqtt without boneio_id', () => {
    expect(validateAction({ action: 'output_over_mqtt', boneio_output: 'OUT_01' }, t))
      .toBe('event_form.validation_boneio_id_required');
  });

  it('returns error for output_over_mqtt without boneio_output', () => {
    expect(validateAction({ action: 'output_over_mqtt', boneio_id: 'boneio_led' }, t))
      .toBe('event_form.validation_output_required');
  });

  it('returns null for valid output_over_mqtt action', () => {
    expect(validateAction({
      action: 'output_over_mqtt',
      boneio_id: 'boneio_led',
      boneio_output: 'OUT_01',
    }, t)).toBeNull();
  });

  // remote_output
  it('returns error for remote_output without remote_device', () => {
    expect(validateAction({ action: 'remote_output', output_id: 'chr_02' }, t))
      .toBe('event_form.validation_remote_device_required');
  });

  it('returns error for remote_output without output_id', () => {
    expect(validateAction({ action: 'remote_output', remote_device: 'boneio_led' }, t))
      .toBe('event_form.validation_output_id_required');
  });

  it('returns null for valid remote_output action', () => {
    expect(validateAction({
      action: 'remote_output',
      remote_device: 'boneio_led',
      output_id: 'chr_02',
    }, t)).toBeNull();
  });

  it('returns error for remote_output CYCLE_COLOR without colors', () => {
    expect(validateAction({
      action: 'remote_output',
      remote_device: 'wled',
      output_id: 'strip_1',
      action_output: 'CYCLE_COLOR',
      colors: [],
    }, t)).toBe('event_form.validation_colors_required');
  });

  it('returns null for remote_output CYCLE_COLOR with colors', () => {
    expect(validateAction({
      action: 'remote_output',
      remote_device: 'wled',
      output_id: 'strip_1',
      action_output: 'CYCLE_COLOR',
      colors: [[255, 0, 0]],
    }, t)).toBeNull();
  });

  it('returns error for remote_output CYCLE_PRESET without presets', () => {
    expect(validateAction({
      action: 'remote_output',
      remote_device: 'wled',
      output_id: 'strip_1',
      action_output: 'CYCLE_PRESET',
      presets: [],
    }, t)).toBe('event_form.validation_presets_required');
  });

  // remote_cover
  it('returns error for remote_cover without remote_device', () => {
    expect(validateAction({ action: 'remote_cover', cover_id: 'blinds' }, t))
      .toBe('event_form.validation_remote_device_required');
  });

  it('returns error for remote_cover without cover_id', () => {
    expect(validateAction({ action: 'remote_cover', remote_device: 'esp_home' }, t))
      .toBe('event_form.validation_cover_id_required');
  });

  it('returns null for valid remote_cover action', () => {
    expect(validateAction({
      action: 'remote_cover',
      remote_device: 'esp_home',
      cover_id: 'blinds_01',
    }, t)).toBeNull();
  });

  // cover_over_mqtt
  it('returns error for cover_over_mqtt without boneio_id', () => {
    expect(validateAction({ action: 'cover_over_mqtt', boneio_cover: 'blind' }, t))
      .toBe('event_form.validation_boneio_id_required');
  });

  it('returns null for valid cover_over_mqtt action', () => {
    expect(validateAction({
      action: 'cover_over_mqtt',
      boneio_id: 'boneio_remote',
      boneio_cover: 'blind_01',
    }, t)).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// validateCondition
// ---------------------------------------------------------------------------

describe('validateCondition', () => {
  // --- missing type ---
  it('returns error when condition type is missing', () => {
    expect(validateCondition({}, t)).toBe('event_form.validation_condition_type_required');
  });

  it('returns error when condition is null', () => {
    expect(validateCondition(null, t)).toBe('event_form.validation_condition_type_required');
  });

  // --- time condition ---
  it('returns error for time condition without after or before', () => {
    expect(validateCondition({ type: 'time' }, t)).toBe('event_form.validation_condition_time_required');
  });

  it('returns error for time condition with empty after and before', () => {
    expect(validateCondition({ type: 'time', after: '', before: '' }, t)).toBe('event_form.validation_condition_time_required');
  });

  it('returns null for time condition with only after', () => {
    expect(validateCondition({ type: 'time', after: '05:00' }, t)).toBeNull();
  });

  it('returns null for time condition with only before', () => {
    expect(validateCondition({ type: 'time', before: '22:00' }, t)).toBeNull();
  });

  it('returns null for time condition with both after and before', () => {
    expect(validateCondition({ type: 'time', after: '05:00', before: '22:00' }, t)).toBeNull();
  });

  it('returns error for time condition with invalid format', () => {
    expect(validateCondition({ type: 'time', after: 'bad' }, t)).toBe('event_form.validation_condition_time_format');
  });

  // --- date condition ---
  it('returns error for date condition without after or before', () => {
    expect(validateCondition({ type: 'date' }, t)).toBe('event_form.validation_condition_date_required');
  });

  it('returns null for date condition with valid MM-DD', () => {
    expect(validateCondition({ type: 'date', after: '11-01', before: '03-31' }, t)).toBeNull();
  });

  it('returns error for date condition with invalid format', () => {
    expect(validateCondition({ type: 'date', after: '2026-01-15' }, t)).toBe('event_form.validation_condition_date_format');
  });

  // --- state condition ---
  it('returns error for state condition without entity', () => {
    expect(validateCondition({ type: 'state' }, t)).toBe('event_form.validation_condition_entity_required');
  });

  it('returns error for state condition without entity_id', () => {
    expect(validateCondition({ type: 'state', entity: 'binary_sensor' }, t)).toBe('event_form.validation_condition_entity_id_required');
  });

  it('returns error for state condition with empty entity_id', () => {
    expect(validateCondition({ type: 'state', entity: 'binary_sensor', entity_id: '' }, t)).toBe('event_form.validation_condition_entity_id_required');
  });

  it('returns error for state condition without state', () => {
    expect(validateCondition({ type: 'state', entity: 'binary_sensor', entity_id: 'motion' }, t)).toBe('event_form.validation_condition_state_required');
  });

  it('returns null for valid state condition', () => {
    expect(validateCondition({
      type: 'state', entity: 'binary_sensor', entity_id: 'motion', state: 'is_on',
    }, t)).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// validateAction — condition integration
// ---------------------------------------------------------------------------

describe('validateAction with conditions', () => {
  it('returns error for action with invalid single condition (empty entity_id)', () => {
    expect(validateAction({
      action: 'output',
      boneio_output: 'OUT_01',
      condition: { type: 'state', entity: 'binary_sensor', entity_id: '', state: 'is_off' },
    }, t)).toBe('event_form.validation_condition_entity_id_required');
  });

  it('returns null for action with valid single condition', () => {
    expect(validateAction({
      action: 'output',
      boneio_output: 'OUT_01',
      condition: { type: 'time', after: '05:00', before: '22:00' },
    }, t)).toBeNull();
  });

  it('returns error for action with invalid condition in conditions list', () => {
    expect(validateAction({
      action: 'output',
      boneio_output: 'OUT_01',
      conditions: {
        mode: 'and',
        list: [
          { type: 'time', after: '05:00', before: '22:00' },
          { type: 'state', entity: 'cover', entity_id: '', state: 'is_open' },
        ],
      },
    }, t)).toBe('event_form.validation_condition_entity_id_required');
  });

  it('returns null for action with valid conditions list', () => {
    expect(validateAction({
      action: 'output',
      boneio_output: 'OUT_01',
      conditions: {
        mode: 'and',
        list: [
          { type: 'time', after: '05:00', before: '22:00' },
          { type: 'state', entity: 'binary_sensor', entity_id: 'motion', state: 'is_on' },
        ],
      },
    }, t)).toBeNull();
  });

  it('returns null for action without any conditions', () => {
    expect(validateAction({
      action: 'output',
      boneio_output: 'OUT_01',
    }, t)).toBeNull();
  });

  it('preserves conditions in cleanActionFields when switching action type', () => {
    const prior = {
      action: 'output',
      boneio_output: 'OUT_01',
      condition: { type: 'time', after: '05:00', before: '22:00' },
    };
    const result = cleanActionFields('mqtt', prior);
    expect(result.condition).toEqual({ type: 'time', after: '05:00', before: '22:00' });
  });
});

// ---------------------------------------------------------------------------
// coverSupportsTilt
// ---------------------------------------------------------------------------

describe('coverSupportsTilt', () => {
  it('returns false for null/undefined cover', () => {
    expect(coverSupportsTilt(null)).toBe(false);
    expect(coverSupportsTilt(undefined)).toBe(false);
  });

  it('returns true when supports_tilt is true (ESPHome style)', () => {
    expect(coverSupportsTilt({ id: 'c1', supports_tilt: true })).toBe(true);
  });

  it('returns false when supports_tilt is false (ESPHome style)', () => {
    expect(coverSupportsTilt({ id: 'c1', supports_tilt: false })).toBe(false);
  });

  it('returns true when kind is venetian (BoneIO discovery)', () => {
    expect(coverSupportsTilt({ id: 'c1', kind: 'venetian' })).toBe(true);
  });

  it('returns false when kind is time (BoneIO discovery)', () => {
    expect(coverSupportsTilt({ id: 'c1', kind: 'time' })).toBe(false);
  });

  it('supports_tilt takes precedence over kind', () => {
    // If both present, supports_tilt wins
    expect(coverSupportsTilt({ id: 'c1', supports_tilt: true, kind: 'time' })).toBe(true);
    expect(coverSupportsTilt({ id: 'c1', supports_tilt: false, kind: 'venetian' })).toBe(false);
  });

  it('returns false when no tilt info is available (unknown cover)', () => {
    expect(coverSupportsTilt({ id: 'c1', name: 'My Cover' })).toBe(false);
  });

  it('returns false for empty object', () => {
    expect(coverSupportsTilt({})).toBe(false);
  });

  it('handles supports_tilt with truthy non-boolean values', () => {
    expect(coverSupportsTilt({ id: 'c1', supports_tilt: 1 })).toBe(true);
    expect(coverSupportsTilt({ id: 'c1', supports_tilt: 0 })).toBe(false);
  });
});

// ---------------------------------------------------------------------------
// filterCoverActionsByTilt
// ---------------------------------------------------------------------------

const ALL_COVER_ACTIONS = ['TOGGLE', 'OPEN', 'CLOSE', 'STOP', 'TOGGLE_OPEN', 'TOGGLE_CLOSE', 'SMART_TOGGLE', 'TILT', 'TILT_OPEN', 'TILT_CLOSE'];
const NON_TILT_ACTIONS = ALL_COVER_ACTIONS.filter(a => !TILT_ACTIONS.includes(a));

describe('filterCoverActionsByTilt', () => {
  it('returns all actions when no cover is selected (null)', () => {
    expect(filterCoverActionsByTilt(ALL_COVER_ACTIONS, null)).toEqual(ALL_COVER_ACTIONS);
  });

  it('returns all actions when no cover is selected (undefined)', () => {
    expect(filterCoverActionsByTilt(ALL_COVER_ACTIONS, undefined)).toEqual(ALL_COVER_ACTIONS);
  });

  it('returns all actions for venetian cover (supports_tilt=true)', () => {
    const venetian = { id: 'blind1', supports_tilt: true };
    expect(filterCoverActionsByTilt(ALL_COVER_ACTIONS, venetian)).toEqual(ALL_COVER_ACTIONS);
  });

  it('filters tilt actions for time-based cover (supports_tilt=false)', () => {
    const timeBased = { id: 'roller1', supports_tilt: false };
    const result = filterCoverActionsByTilt(ALL_COVER_ACTIONS, timeBased);
    expect(result).toEqual(NON_TILT_ACTIONS);
    expect(result).not.toContain('TILT');
    expect(result).not.toContain('TILT_OPEN');
    expect(result).not.toContain('TILT_CLOSE');
  });

  it('filters tilt actions when kind=time (BoneIO discovery)', () => {
    const timeBased = { id: 'roller1', kind: 'time' };
    const result = filterCoverActionsByTilt(ALL_COVER_ACTIONS, timeBased);
    expect(result).not.toContain('TILT');
    expect(result).toContain('TOGGLE');
    expect(result).toContain('OPEN');
    expect(result).toContain('CLOSE');
  });

  it('shows all actions when kind=venetian (BoneIO discovery)', () => {
    const venetian = { id: 'blind1', kind: 'venetian' };
    expect(filterCoverActionsByTilt(ALL_COVER_ACTIONS, venetian)).toEqual(ALL_COVER_ACTIONS);
  });

  it('filters tilt actions for unknown cover (no tilt info)', () => {
    const unknown = { id: 'cover_x', name: 'Unknown Cover' };
    const result = filterCoverActionsByTilt(ALL_COVER_ACTIONS, unknown);
    expect(result).toEqual(NON_TILT_ACTIONS);
  });

  it('preserves order of non-tilt actions', () => {
    const timeBased = { id: 'r1', supports_tilt: false };
    const result = filterCoverActionsByTilt(ALL_COVER_ACTIONS, timeBased);
    const expectedOrder = ['TOGGLE', 'OPEN', 'CLOSE', 'STOP', 'TOGGLE_OPEN', 'TOGGLE_CLOSE', 'SMART_TOGGLE'];
    expect(result).toEqual(expectedOrder);
  });

  it('handles empty action list', () => {
    const cover = { id: 'c1', supports_tilt: false };
    expect(filterCoverActionsByTilt([], cover)).toEqual([]);
  });

  it('handles action list with only tilt actions', () => {
    const cover = { id: 'c1', supports_tilt: false };
    expect(filterCoverActionsByTilt(['TILT', 'TILT_OPEN', 'TILT_CLOSE'], cover)).toEqual([]);
  });

  it('returns all actions with only tilt actions for venetian cover', () => {
    const cover = { id: 'c1', supports_tilt: true };
    expect(filterCoverActionsByTilt(['TILT', 'TILT_OPEN', 'TILT_CLOSE'], cover)).toEqual(['TILT', 'TILT_OPEN', 'TILT_CLOSE']);
  });
});

// ---------------------------------------------------------------------------
// TILT_ACTIONS constant
// ---------------------------------------------------------------------------

describe('TILT_ACTIONS', () => {
  it('holds every tilt command', () => {
    expect(TILT_ACTIONS).toEqual(['TILT', 'TILT_OPEN', 'TILT_CLOSE', 'TILT_STEP_OPEN', 'TILT_STEP_CLOSE']);
  });
});

// ---------------------------------------------------------------------------
// SET_POSITION
// ---------------------------------------------------------------------------

describe('SET_POSITION', () => {
  it('requires a position', () => {
    const base = { action: 'cover', boneio_cover: 'blind_01', action_cover: 'SET_POSITION' } as const;
    expect(validateAction(base, t)).toBe('event_form.validation_position_required');
    expect(validateAction({ ...base, data: { position: '' } }, t)).toBe('event_form.validation_position_required');
    expect(validateAction({ ...base, data: { position: 0 } }, t)).toBeNull();
  });

  it('is hidden only when discovery says the cover cannot be positioned', () => {
    const opts = ['OPEN', 'SET_POSITION'];
    expect(filterCoverActionsByPosition(opts, { id: 'c1', supports_position: false })).toEqual(['OPEN']);
    expect(filterCoverActionsByPosition(opts, { id: 'c1', supports_position: true })).toEqual(opts);
    expect(filterCoverActionsByPosition(opts, { id: 'c1' })).toEqual(opts);
    expect(filterCoverActionsByPosition(opts, undefined)).toEqual(opts);
  });
});

describe('coverDataForAction', () => {
  it('keeps the step from one step command to the other', () => {
    expect(coverDataForAction({ tilt_step: 15 }, 'TILT_STEP_CLOSE')).toEqual({ tilt_step: 15 });
    expect(coverDataForAction({ tilt_step: 15 }, 'TILT_OPEN')).toBeUndefined();
  });

  it('keeps only the key the new action reads', () => {
    const data = { position: 40, tilt_position: 20, always_open_till: 60 };
    expect(coverDataForAction(data, 'SET_POSITION')).toEqual({ position: 40 });
    expect(coverDataForAction(data, 'TILT')).toEqual({ tilt_position: 20 });
    expect(coverDataForAction(data, 'SMART_TOGGLE')).toEqual({ always_open_till: 60 });
  });

  it('drops everything for actions without data', () => {
    expect(coverDataForAction({ position: 40 }, 'OPEN')).toBeUndefined();
    expect(coverDataForAction({ tilt_position: 20 }, 'SET_POSITION')).toBeUndefined();
    expect(coverDataForAction(undefined, 'TILT')).toBeUndefined();
  });
});

describe('applyActionUpdate', () => {
  it('sets a single field without touching the rest', () => {
    const before = { action: 'output', boneio_output: 'out_01' };
    const after = applyActionUpdate(before, 'action_output', 'ON');
    expect(after).toEqual({ action: 'output', boneio_output: 'out_01', action_output: 'ON' });
    expect(before).not.toHaveProperty('action_output');
  });

  it('applies every field of a __batch at once', () => {
    // How the condition editor swaps between the single and multiple forms:
    // one update, never a render where both are set.
    const before: Record<string, unknown> = { condition: { type: 'time' } };
    const after = applyActionUpdate(before, '__batch', {
      conditions: { mode: 'and', list: [{ type: 'time' }, { type: 'date' }] },
      condition: undefined,
    });
    expect(after).not.toHaveProperty('condition');
    expect(after.conditions).toEqual({ mode: 'and', list: [{ type: 'time' }, { type: 'date' }] });
  });

  it('removes a key set to undefined rather than storing a null', () => {
    const after = applyActionUpdate({ delay: '2min', action: 'output' }, 'delay', undefined);
    expect(after).not.toHaveProperty('delay');
    expect(after.action).toBe('output');
  });

  it('never writes the sentinel itself', () => {
    // The regression this guards: treating __batch as a field name stored a
    // junk key and dropped the update, so "Add condition" did nothing.
    const after = applyActionUpdate({} as Record<string, unknown>, '__batch', {
      condition: { type: 'sun' },
    });
    expect(after).not.toHaveProperty('__batch');
    expect(after.condition).toEqual({ type: 'sun' });
  });
});

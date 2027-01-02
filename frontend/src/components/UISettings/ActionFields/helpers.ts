import { convertTimeperiodToMilliseconds } from '../helpers/configSchemaUtils';
import type { CoverEntity, OutputEntity } from '@/types/config';
import { withGroupPlatform } from '../helpers/coverUtils';
import { findZigbeeTarget, type ZigbeeBridge } from '../helpers/zigbeeEntries';
import type { ActionCondition, ActionDef, ActionInput, CoverActionData, PickerCover, RemoteCoverEntity, RemoteDevice, RemoteOutputEntity } from './types';

/** What a remote light takes besides the command, as boneio/const.py LIGHT_FIELDS. */
export const LIGHT_FIELDS = [
  'brightness', 'brightness_step', 'color_temp', 'rgb', 'transition',
  'effect', 'palette', 'effect_speed', 'effect_intensity',
  'colors', 'presets',
];

/** The melodies a buzzer plays, as boneio/const.py MELODIES. */
export const MELODIES = ['click', 'confirm', 'error', 'doorbell', 'entry', 'warning', 'fanfare', 'sos'] as const;

/** Whether an `output` entry is the buzzer, by its kind or by its terminal. */
export const isBuzzer = (output: OutputEntity): boolean =>
  !output.device_id && (output.kind === 'buzzer' || output.boneio_output?.toLowerCase() === 'buzzer');

/** "Melody SOS": what an action with a melody does. */
export const melodyLabel = (melody: string, t: (key: string) => string): string =>
  `${t('actions.melody')} ${formatActionLabel(`melody_${melody}`, t)}`;

/** The text for a melody the controller did not play. */
export const melodyRefusedKey = (err: unknown): string => {
  const { status, data } = (err as { response?: { status?: number; data?: { detail?: { code?: string } } } })?.response ?? {};
  const code = status === 404 ? 'gone' : data?.detail?.code;
  return code && ['on', 'interlock', 'gone'].includes(code) ? `actions.melody_refused_${code}` : 'actions.melody_failed';
};

/**
 * The id the controller registers a remote_outputs entry under: its own, or
 * the device and its output joined, as boneio/core/manager/manager.py builds it.
 */
export const remoteOutputId = (entry: { id?: string; device_id?: string; output_id?: string }): string =>
  entry.id?.trim() || (entry.device_id && entry.output_id ? `${entry.device_id}_${entry.output_id}`.replace(/-/g, '_') : '');

/**
 * Fields allowed per action type. When switching action type,
 * only these fields (plus 'action') are preserved.
 */
const ALLOWED_FIELDS_BY_ACTION: Record<string, string[]> = {
  output: ['boneio_output', 'action_output', 'melody', ...LIGHT_FIELDS],
  cover: ['boneio_cover', 'action_cover', 'data', 'restore_tilt'],
  mqtt: ['topic', 'action_mqtt_msg'],
  virtual_switch: ['boneio_virtual_switch', 'action_output'],
};

/** Fields shared across all action types (always preserved). */
const SHARED_FIELDS = ['action', 'min_duration', 'max_duration', 'repeat', 'repeat_interval', 'condition', 'conditions', 'delay', 'delay_cancel_on', 'probability'];

/** Every field an action of some type may have. */
export const ACTION_FIELDS: ReadonlySet<string> = new Set([...SHARED_FIELDS, ...Object.values(ALLOWED_FIELDS_BY_ACTION).flat()]);

/**
 * Returns a clean action object containing only fields valid for the given action type.
 * Used when user switches action type to prevent stale fields from the previous type.
 * @param newActionType - The new action type string
 * @param currentAction - The current action object (may contain fields from old type)
 * @returns New action object with only valid fields
 */
export const cleanActionFields = (newActionType: string, currentAction: ActionInput = {}): Record<string, unknown> => {
  const allowed = ALLOWED_FIELDS_BY_ACTION[newActionType.toLowerCase()] || [];
  const keepSet = new Set([...SHARED_FIELDS, ...allowed]);

  // Copied key by key, whatever the fields hold, so read as a plain record.
  const source = currentAction as Record<string, unknown>;
  const cleaned: Record<string, unknown> = { action: newActionType };
  for (const key of Object.keys(source)) {
    if (key !== 'action' && keepSet.has(key) && source[key] !== undefined) {
      cleaned[key] = source[key];
    }
  }
  return cleaned;
};

/**
 * Formats an action option string into a human-readable label.
 * E.g. 'BRIGHTNESS_UP_CYCLE' -> 'Brightness Up Cycle'
 * @param option - The action option string (e.g. 'TOGGLE', 'BRIGHTNESS_UP_CYCLE')
 * @param t - Optional translation function for i18n support
 * @returns Formatted/translated label string
 */
export const formatActionLabel = (option: string, t?: (key: string) => string): string => {
  if (t) {
    const key = `actions.${option.toLowerCase()}`;
    const translated = t(key);
    // If translation key is found (not returned as-is), use it
    if (translated !== key) return translated;
  }
  return option.split('_').map(word => word.charAt(0) + word.slice(1).toLowerCase()).join(' ');
};

/**
 * Validates a single condition and returns an error message if invalid.
 * @param condition - The condition object to validate
 * @param t - Translation function
 * @returns Error message string or null if valid
 */
export const validateCondition = (
  condition: Partial<ActionCondition> | null | undefined,
  t: (key: string) => string,
): string | null => {
  if (!condition || !condition.type) {
    return t('event_form.validation_condition_type_required');
  }

  if (condition.type === 'time') {
    if (!condition.after && !condition.before) {
      return t('event_form.validation_condition_time_required');
    }
    // Validate HH:MM format
    const timeRegex = /^\d{1,2}:\d{2}(:\d{2})?$/;
    if (condition.after && !timeRegex.test(condition.after)) {
      return t('event_form.validation_condition_time_format');
    }
    if (condition.before && !timeRegex.test(condition.before)) {
      return t('event_form.validation_condition_time_format');
    }
  }

  if (condition.type === 'date') {
    if (!condition.after && !condition.before) {
      return t('event_form.validation_condition_date_required');
    }
    // Validate MM-DD format
    const dateRegex = /^\d{2}-\d{2}$/;
    if (condition.after && !dateRegex.test(condition.after)) {
      return t('event_form.validation_condition_date_format');
    }
    if (condition.before && !dateRegex.test(condition.before)) {
      return t('event_form.validation_condition_date_format');
    }
  }

  if (condition.type === 'sun') {
    const hasWindow = Boolean(condition.after || condition.before);
    const hasPhase = Boolean(condition.phase);
    const hasElevation = condition.above !== undefined || condition.below !== undefined;
    const chosen = [hasWindow, hasPhase, hasElevation].filter(Boolean).length;

    if (chosen === 0) {
      return t('event_form.validation_condition_sun_empty');
    }
    if (chosen > 1) {
      // The backend refuses a mixture too; catching it here means the message
      // arrives while the fields are still on screen.
      return t('event_form.validation_condition_sun_mixed');
    }
    if (hasElevation && condition.above !== undefined && condition.below !== undefined
        && condition.above >= condition.below) {
      return t('event_form.validation_condition_sun_range');
    }
    for (const bound of ['above', 'below'] as const) {
      const value = condition[bound];
      if (value !== undefined && (isNaN(value) || Math.abs(value) > 90)) {
        return t('event_form.validation_condition_sun_degrees');
      }
    }
  }

  if (condition.type === 'state') {
    if (!condition.entity) {
      return t('event_form.validation_condition_entity_required');
    }
    if (!condition.entity_id) {
      return t('event_form.validation_condition_entity_id_required');
    }
    if (!condition.state) {
      return t('event_form.validation_condition_state_required');
    }
  }

  return null;
};

/**
 * Validates an action and returns an error message if invalid.
 * @param action - The action object to validate
 * @param t - Translation function
 * @returns Error message string or null if valid
 */
export const validateAction = (input: ActionInput, t: (key: string) => string): string | null => {
  const action = input as ActionDef;
  if (!action.action) return t('event_form.validation_action_type_required');
  
  const actionType = action.action.toLowerCase();
  
  if (actionType === 'output') {
    if (!action.boneio_output) return t('event_form.validation_output_required');
    if (action.action_output === 'CYCLE_COLOR' && (!action.colors || action.colors.length === 0)) {
      return t('event_form.validation_colors_required');
    }
    if (action.action_output === 'CYCLE_PRESET' && (!action.presets || action.presets.length === 0)) {
      return t('event_form.validation_presets_required');
    }
  }
  
  if (actionType === 'cover') {
    if (!action.boneio_cover) return t('event_form.validation_cover_required');
  }
  
  // TILT action requires tilt_position, SET_POSITION requires position
  if (['cover', 'esphome_cover'].includes(actionType)) {
    const coverAction = action.action_cover || action.action_esphome_cover;
    if (coverAction === 'TILT' && (action.data?.tilt_position === undefined || action.data?.tilt_position === null || action.data?.tilt_position === '')) {
      return t('event_form.validation_tilt_position_required');
    }
    if (coverAction === 'SET_POSITION' && (action.data?.position === undefined || action.data?.position === null || action.data?.position === '')) {
      return t('event_form.validation_position_required');
    }
  }
  
  if (actionType === 'mqtt') {
    if (!action.topic) return t('event_form.validation_topic_required');
  }
  
  // Transition must not exceed repeat_interval when repeat is enabled
  if (action.repeat && action.transition) {
    const transitionMs = convertTimeperiodToMilliseconds(action.transition);
    const repeatMs = convertTimeperiodToMilliseconds(action.repeat_interval || '800ms');
    if (transitionMs > repeatMs) {
      return t('event_form.validation_transition_exceeds_repeat');
    }
  }

  // Validate conditions
  if (action.condition) {
    const err = validateCondition(action.condition, t);
    if (err) return err;
  }
  if (action.conditions?.list) {
    for (const cond of action.conditions.list) {
      const err = validateCondition(cond, t);
      if (err) return err;
    }
  }
  
  return null;
};

/**
 * Converts RGB array to hex color string.
 * @param rgb - Array of [r, g, b] values (0-255)
 * @returns Hex color string like '#ffffff'
 */
export const rgbToHex = (rgb: number[]): string => {
  if (!rgb || rgb.length < 3) return '#ffffff';
  return '#' + rgb.slice(0, 3).map(c => c.toString(16).padStart(2, '0')).join('');
};

/**
 * Converts hex color string to RGB array.
 * @param hex - Hex color string like '#ffffff' or 'ffffff'
 * @returns Array of [r, g, b] values (0-255)
 */
export const hexToRgb = (hex: string): number[] => {
  const result = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(hex);
  return result ? [
    parseInt(result[1], 16),
    parseInt(result[2], 16),
    parseInt(result[3], 16)
  ] : [255, 255, 255];
};

// ---------------------------------------------------------------------------
// Remote Cover Tilt Support Utilities
// ---------------------------------------------------------------------------

/** Tilt-related cover actions that only apply to covers with tilt support. */
export const TILT_ACTIONS = ['TILT', 'TILT_OPEN', 'TILT_CLOSE', 'TILT_STEP_OPEN', 'TILT_STEP_CLOSE'];

/**
 * Determines if a cover supports tilt based on discovery data.
 * Checks supports_tilt flag first, then falls back to kind field.
 * Returns false when tilt support is unknown (safe default).
 * @param cover - Cover object from remote device (ESPHome or MQTT)
 * @returns true if the cover supports tilt control
 */
export const coverSupportsTilt = (cover: object | null | undefined): boolean => {
  if (!cover) return false;
  // Both ESPHome and MQTT covers may provide supports_tilt from discovery
  if ('supports_tilt' in cover) return !!cover.supports_tilt;
  // Fallback: check 'kind' field from BoneIO discovery
  if ('kind' in cover) return cover.kind === 'venetian';
  // Unknown — hide tilt by default (safer UX)
  return false;
};

/** The `data` key each parameterised cover action reads. */
const COVER_DATA_KEY_BY_ACTION: Record<string, keyof CoverActionData> = {
  SET_POSITION: 'position',
  TILT: 'tilt_position',
  TILT_STEP_OPEN: 'tilt_step',
  TILT_STEP_CLOSE: 'tilt_step',
  SMART_TOGGLE: 'always_open_till',
};

/**
 * The cover action's `data` after switching to `newAction`: keeps only the
 * key that action reads, so a position typed for SET_POSITION does not ride
 * along on OPEN (remote covers read `position` ahead of the action name).
 * @returns The pruned data, or undefined when nothing is left
 */
export const coverDataForAction = (
  data: CoverActionData | undefined,
  newAction: string,
): CoverActionData | undefined => {
  const key = COVER_DATA_KEY_BY_ACTION[newAction];
  if (!data || !key || data[key] === undefined) return undefined;
  return { [key]: data[key] };
};

/**
 * Removes SET_POSITION when discovery says the cover cannot be positioned.
 * Unknown support keeps it: over MQTT and CAN nothing tells, and a boneIO
 * cover takes a position. ESPHome, Zigbee and another controller over its API
 * say whether theirs does.
 * @param actionOptions - Cover action option strings
 * @param selectedCover - Currently selected cover object (or null/undefined)
 * @returns Filtered list of action options
 */
export const filterCoverActionsByPosition = (
  actionOptions: string[],
  selectedCover: object | null | undefined,
): string[] => {
  if (selectedCover && 'supports_position' in selectedCover && selectedCover.supports_position === false) {
    return actionOptions.filter(opt => opt !== 'SET_POSITION');
  }
  return actionOptions;
};

/**
 * Filters cover action options based on tilt support.
 * Removes the TILT_ACTIONS when cover does not support tilt.
 * @param actionOptions - Full list of cover action option strings
 * @param selectedCover - Currently selected cover object (or null/undefined)
 * @returns Filtered list of action options
 */
export const filterCoverActionsByTilt = (
  actionOptions: string[],
  selectedCover: object | null | undefined,
): string[] => {
  // If no cover selected yet, show all options
  if (!selectedCover) return actionOptions;
  if (coverSupportsTilt(selectedCover)) return actionOptions;
  return actionOptions.filter(opt => !TILT_ACTIONS.includes(opt));
};


/**
 * Apply one `onUpdate(field, value)` from a shared editor to an object.
 *
 * `__batch` is a sentinel the condition and action editors use to set several
 * fields at once — it is how they swap between `condition` and `conditions`
 * without a render in between where both are set. A consumer that treats it as
 * an ordinary field name writes a junk `__batch` key and silently drops the
 * update, which is what "Add condition" did in the schedules page until this
 * became shared code rather than something each form re-implemented.
 *
 * An `undefined` value removes the key rather than storing it, so a cleared
 * field does not end up in the YAML as a null.
 *
 * @param target - The object being edited. Not mutated.
 * @param field - Field name, or `__batch`.
 * @param value - The new value, or an object of them for `__batch`.
 * @returns A new object with the change applied.
 */
export const applyActionUpdate = <T extends Record<string, unknown>>(
  target: T,
  field: string,
  value: unknown,
): T => {
  const next: Record<string, unknown> = { ...target };
  const changes =
    field === '__batch' ? (value as Record<string, unknown>) : { [field]: value };
  for (const [key, entry] of Object.entries(changes)) {
    if (entry === undefined) delete next[key];
    else next[key] = entry;
  }
  return next as T;
};

/**
 * Gets all entities (switches, lights, segments) from a remote device.
 */
export const getDeviceEntities = (device: RemoteDevice | undefined): RemoteOutputEntity[] => {
  if (!device) return [];
  
  const isEspHome = device.protocol === 'esphome_api';
  const isWled = device.protocol === 'wled';
  
  if (isEspHome) {
    const switches = (device.esphome_api?.switches || []).map((s) => ({ ...s, _type: 'switch' as const }));
    const lights = (device.esphome_api?.lights || []).map((l) => ({ ...l, _type: 'light' as const }));
    return [...switches, ...lights];
  } else if (device.protocol === 'can' || device.protocol === 'boneio_api') {
    return device._can_outputs || [];
  } else if (isWled) {
    return [
      { id: 'main', name: 'All LEDs', _type: 'wled_main' as const },
      ...(device.wled?.segments || []).map((s) => ({ 
        ...s, 
        id: String(s.id),
        name: s.name || `Segment ${s.id}`,
        _type: 'wled_segment' as const,
      }))
    ];
  } else {
    return device.mqtt?.outputs || [];
  }
};

/**
 * Gets the covers a remote device exposes.
 */
export const getDeviceCovers = (device: RemoteDevice | undefined): RemoteCoverEntity[] => {
  if (!device) return [];
  if (device.protocol === 'can' || device.protocol === 'boneio_api') {
    // A CAN slave says `tilt`, a controller over its API `supports_tilt`.
    return (device._can_covers || []).map((c) => ({
      id: c.id,
      name: c.name,
      supports_tilt: c.supports_tilt ?? c.tilt,
      ...(c.supports_position === undefined ? {} : { supports_position: c.supports_position }),
    }));
  }
  return device.protocol === 'esphome_api'
    ? (device.esphome_api?.covers || [])
    : (device.mqtt?.covers || []);
};

/**
 * An MQTT device that is neither a boneIO Black nor ESPHome, with no outputs
 * listed in its entry: each output names the topics it is switched on.
 */
export const hasOwnTopics = (device: RemoteDevice): boolean =>
  device.protocol === 'mqtt' && device.device_type === 'generic' && !device.mqtt?.outputs?.length;

/**
 * A device the remote output form offers: one with outputs to pick from, or
 * with MQTT topics of its own, where the output is typed in. A
 * Zigbee bridge and another controller over its API list their own live, the
 * latter perhaps nothing until it connects, which the form says.
 */
export const remoteDeviceHasOutputs = (device: RemoteDevice): boolean => {
  if (hasOwnTopics(device)) return true;
  // WLED devices always have at least "main" output
  if (device.protocol === 'wled' || device.protocol === 'zigbee2mqtt' || device.protocol === 'boneio_api') return true;
  // A CAN slave: what was read from it.
  if (device.protocol === 'can') {
    return getDeviceEntities(device).length > 0 || getDeviceCovers(device).length > 0;
  }
  const sw = device.esphome_api?.switches || device.mqtt?.outputs || [];
  const li = device.esphome_api?.lights || [];
  const cv = device.esphome_api?.covers || [];
  return sw.length > 0 || li.length > 0 || cv.length > 0;
};

/**
 * A device the remote input form offers: one with inputs to pick from (a Zigbee
 * bridge and a controller over its API list their own live), or on MQTT, where
 * the input's id is typed in.
 */
export const remoteDeviceHasInputs = (device: RemoteDevice): boolean => {
  if (['can', 'zigbee2mqtt', 'mqtt', 'boneio_api'].includes(device.protocol || '')) return true;
  const bs = device.esphome_api?.binary_sensors || device.esphome_api?._discovered_binary_sensors;
  return !!bs && bs.length > 0;
};

/**
 * What to say of a list read from another controller while it is not
 * connected: that it is an older one, or that there is none yet. Null while
 * it is connected, or when nothing is known of the link.
 */
export const listNoteKey = (device: RemoteDevice | undefined, known: unknown[]): string | null => {
  if (device?.protocol !== 'boneio_api' || !device._link || device._link === 'connected') return null;
  return known.length > 0 ? 'remote_devices.list_stored' : 'remote_devices.list_empty';
};

/** Whether that controller does not have it: only a list that was read can tell. */
export const missingThere = (device: RemoteDevice | undefined, known: { id: string }[], id: string | undefined): boolean =>
  device?.protocol === 'boneio_api' && !!id && (known.length > 0 || device._link === 'connected') && !known.some((k) => k.id === id);

/** Whether a remote input is a button of another controller, which detects its clicks and sends them. */
export const isRemoteButton = (devices: RemoteDevice[], entry: { device_id?: unknown; input_id?: unknown }): boolean =>
  devices.find((d) => d.id === entry.device_id && d.protocol === 'boneio_api')
    ?._inputs?.find((i) => i.id === entry.input_id)?.mode === 'event';

/** The name for an entry after picking another item: that item's, unless the person typed one. */
export const nameAfterPick = (name: string | undefined, before: { name?: string } | undefined, picked: { name?: string } | undefined) =>
  !name || name === before?.name ? picked?.name : name;

/**
 * `covers` with each group's platform resolved over its members on other
 * devices too, so it is named the same here as in the action picker.
 */
export const resolveGroupPlatforms = <T extends CoverEntity>(
  covers: T[],
  outputs: OutputEntity[],
  devices: RemoteDevice[],
  zigbeeBridges: ZigbeeBridge[] = [],
): T[] =>
  withGroupPlatform([...covers, ...(remoteCoverEntities(outputs, devices, zigbeeBridges) as T[])]).slice(0, covers.length);

/**
 * The remote_outputs entries that are covers, as the cover picker lists them:
 * under their registered id, venetian when their device reports tilt. A
 * Zigbee cover reports tilt and positioning as features of its live entity.
 */
export const remoteCoverEntities = (
  outputs: OutputEntity[],
  devices: RemoteDevice[],
  zigbeeBridges: ZigbeeBridge[] = [],
): PickerCover[] =>
  outputs
    .filter((o) => !!o.device_id && o.output_type?.toLowerCase() === 'cover' && !!remoteOutputId(o))
    .map((o) => {
      const device = devices.find((d) => d.id === o.device_id);
      const zigbee = findZigbeeTarget(zigbeeBridges, o.device_id, o.output_id)?.entity;
      const reported = zigbee
        ? { supports_tilt: !!zigbee.features?.includes('tilt'), supports_position: !!zigbee.features?.includes('position') }
        : getDeviceCovers(device).find((c) => c.id === o.output_id);
      const cover: PickerCover = {
        id: remoteOutputId(o),
        name: o.name,
        area: o.area,
        platform: coverSupportsTilt(reported) ? 'venetian' : 'time_based',
        protocol: device?.protocol,
      };
      if (reported && 'supports_position' in reported) cover.supports_position = reported.supports_position !== false;
      return cover;
    });

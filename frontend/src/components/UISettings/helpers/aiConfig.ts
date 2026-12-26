import type {
  Action,
  AreaEntity,
  BinarySensorEntity,
  CoverEntity,
  EventEntity,
  OutputEntity,
  RemoteDeviceEntity,
} from '@/types/config';
import type { JsonSchema } from '@/types/jsonSchema';
import type { OutputGroupRecord } from '../ActionFields/types';
import { normalizeOutputs } from './outputUtils';
import { normalizeCovers } from './coverUtils';
import { ACTION_FIELDS, MELODIES, isBuzzer, remoteCoverEntities, validateAction } from '../ActionFields/helpers';

export type AiEntityType = 'event' | 'binary_sensor';

type TranslationFn = (key: string) => string;

type SupportedEntity = EventEntity | BinarySensorEntity;

/** A configured input as the table holds it: remote inputs carry `input_id`, merged lists a `_type`. */
type ConfiguredInput = SupportedEntity & { input_id?: string; _type?: string };

type SupportedActionSlot =
  | 'single'
  | 'double'
  | 'triple'
  | 'long'
  | 'double_then_long'
  | 'single_then_long'
  | 'double_then_single'
  | 'pressed'
  | 'released';

interface BuildAiConfigPromptParams<T extends SupportedEntity> {
  entityType: AiEntityType;
  data: T;
  schema?: JsonSchema;
  allOutputs?: OutputEntity[];
  allOutputGroups?: OutputGroupRecord[];
  allCovers?: CoverEntity[];
  allAreas?: AreaEntity[];
  allRemoteDevices?: RemoteDeviceEntity[];
  /** All currently configured inputs (events + binary sensors) so AI knows what's already in use. */
  allConfiguredInputs?: ConfiguredInput[];
  actionTypeOptions: string[];
  actionOutputOptions: string[];
  actionCoverOptions: string[];
}

/** The entity lists only go into the prompt; the controller checks targets. */
interface ApplyAiConfigResponseParams<T extends SupportedEntity>
  extends Omit<
    BuildAiConfigPromptParams<T>,
    'allOutputs' | 'allOutputGroups' | 'allCovers' | 'allAreas' | 'allRemoteDevices' | 'allConfiguredInputs'
  > {
  responseText: string;
  t: TranslationFn;
}

interface ApplyAiConfigResponseResult<T extends SupportedEntity> {
  data?: T;
  errors: string[];
}

interface RemoteOutputOption {
  id: string;
  name?: string;
  type?: string;
}

interface RemoteCoverOption {
  id: string;
  name?: string;
}

interface ParsedAiResponse {
  version?: number;
  entity_type?: string;
  apply_to?: string;
  changes?: Record<string, unknown>;
}

const BONEIO_BLACK_DOCS_URL = 'https://boneio.eu/docs/black';

const EVENT_ALLOWED_FIELDS = new Set([
  'name',
  'boneio_input',
  'area',
  'bounce_time',
  'show_in_ha',
  'inverted',
  'device_class',
  'double_click_duration',
  'long_press_duration',
  'sequence_window_duration',
  'sequence_mode',
  'enable_triple_click',
  'long_press_mqtt_mode',
  'max_long_press_duration',
  'mqtt_sequences',
  'actions',
]);

const BINARY_SENSOR_ALLOWED_FIELDS = new Set([
  'name',
  'boneio_input',
  'area',
  'bounce_time',
  'show_in_ha',
  'inverted',
  'device_class',
  'initial_send',
  'kind',
  'actions',
]);

/** `pin` is the old name of an action's target. */
const ACTION_ALLOWED_FIELDS = new Set([...ACTION_FIELDS, 'pin']);

/**
 * Returns the list of action slots supported by a specific entity type.
 */
function getAllowedActionSlots(entityType: AiEntityType): SupportedActionSlot[] {
  if (entityType === 'event') {
    return ['single', 'double', 'triple', 'long', 'double_then_long', 'single_then_long', 'double_then_single'];
  }

  return ['pressed', 'released'];
}

/**
 * Returns the list of top-level fields that AI is allowed to change.
 */
function getAllowedFields(entityType: AiEntityType): Set<string> {
  return entityType === 'event' ? EVENT_ALLOWED_FIELDS : BINARY_SENSOR_ALLOWED_FIELDS;
}

/**
 * Builds a stable help URL for the current WebUI instance.
 */
function getWebUiHelpUrl(): string {
  if (typeof window === 'undefined') {
    return '/help';
  }

  return `${window.location.origin}/help`;
}

/**
 * Returns local outputs and output groups in a normalized shape for AI context.
 */
function getLocalOutputOptions(allOutputs: OutputEntity[] = [], allOutputGroups: OutputGroupRecord[] = [], allAreas: AreaEntity[] = []) {
  const areaMap = new Map(allAreas.map((area) => [area.id, area.name]));
  // A remote cover is offered with the covers.
  const notCovers = allOutputs.filter((o) => !(o.device_id && o.output_type?.toLowerCase() === 'cover'));
  const outputs = normalizeOutputs(notCovers as Array<OutputEntity & { boneio_output?: string }>).map((output) => ({
    id: output.id,
    name: output.name || output.id,
    output_type: output.kind || 'switch',
    plays_melodies: isBuzzer(output) || undefined,
    area: output.area,
    area_name: output.area ? areaMap.get(output.area) || output.area : undefined,
    kind: 'output',
  }));
  const groups = (allOutputGroups || [])
    .filter((group): group is OutputGroupRecord & { id: string; name?: string; area?: string } =>
      Boolean(group && typeof group === 'object' && group.id))
    .map((group) => ({
      id: group.id,
      name: group.name || group.id,
      area: group.area,
      area_name: group.area ? areaMap.get(group.area) || group.area : undefined,
      kind: 'group',
    }));

  return [...outputs, ...groups];
}

/**
 * Returns local covers in a normalized shape for AI context.
 */
function getLocalCoverOptions(allCovers: CoverEntity[] = [], allAreas: AreaEntity[] = []) {
  const areaMap = new Map(allAreas.map((area) => [area.id, area.name]));

  return normalizeCovers(allCovers).map((cover) => ({
    id: cover.id,
    name: cover.name || cover.id,
    area: cover.area,
    area_name: cover.area ? areaMap.get(cover.area) || cover.area : undefined,
  }));
}

/**
 * Returns available remote outputs/entities for a given remote device.
 */
function getRemoteOutputOptions(device: RemoteDeviceEntity): RemoteOutputOption[] {
  if (device.protocol === 'esphome_api') {
    const switches = (device.esphome_api?.switches || []).map((entity) => ({
      id: entity.id,
      name: entity.name || entity.id,
      type: 'switch',
    }));
    const lights = (device.esphome_api?.lights || []).map((entity) => ({
      id: entity.id,
      name: entity.name || entity.id,
      type: 'light',
    }));

    return [...switches, ...lights];
  }

  if (device.protocol === 'wled') {
    const segments = (device.wled?.segments || []).map((segment) => ({
      id: String(segment.id),
      name: segment.name || `Segment ${segment.id}`,
      type: 'wled_segment',
    }));

    return [{ id: 'main', name: 'All LEDs', type: 'wled_main' }, ...segments];
  }

  return (device.mqtt?.outputs || []).map((entity) => ({
    id: entity.id,
    name: entity.name || entity.id,
    type: 'mqtt_output',
  }));
}

/**
 * Returns available remote covers for a given remote device.
 */
function getRemoteCoverOptions(device: RemoteDeviceEntity): RemoteCoverOption[] {
  if (device.protocol === 'esphome_api') {
    return (device.esphome_api?.covers || []).map((entity) => ({
      id: entity.id,
      name: entity.name || entity.id,
    }));
  }

  return (device.mqtt?.covers || []).map((entity) => ({
    id: entity.id,
    name: entity.name || entity.id,
  }));
}

/**
 * Returns available remote binary sensors (inputs) for a given remote device.
 */
function getRemoteBinarySensorOptions(device: RemoteDeviceEntity): { id: string; name?: string }[] {
  const configured = device.esphome_api?.binary_sensors || [];
  const discovered = device.esphome_api?._discovered_binary_sensors || [];

  // Merge configured + discovered, deduplicating by ID
  const seen = new Set<string>();
  const result: { id: string; name?: string }[] = [];

  for (const sensor of [...configured, ...discovered]) {
    if (!seen.has(sensor.id)) {
      seen.add(sensor.id);
      result.push({ id: sensor.id, name: sensor.name || sensor.id });
    }
  }

  return result;
}

/**
 * Builds the structured context sent to an external AI assistant.
 */
export function buildAiConfigContext<T extends SupportedEntity>({
  entityType,
  data,
  schema,
  allOutputs = [],
  allOutputGroups = [],
  allCovers = [],
  allAreas = [],
  allRemoteDevices = [],
  allConfiguredInputs = [],
  actionTypeOptions,
  actionOutputOptions,
  actionCoverOptions,
}: BuildAiConfigPromptParams<T>) {
  // Build a compact summary of already-configured inputs so AI knows
  // which pins are in use and what they do (prevents overwriting).
  const configuredInputsSummary = allConfiguredInputs
    .filter((input) => input.boneio_input || input.input_id)
    .map((input) => {
      const actions = input.actions || {};
      const actionSummary: Record<string, string[]> = {};
      for (const [slot, slotActions] of Object.entries(actions)) {
        if (Array.isArray(slotActions) && slotActions.length > 0) {
          actionSummary[slot] = slotActions.map((a) => {
            if (a.action === 'output') return `output:${a.boneio_output || '?'} ${a.action_output || (a.melody ? 'ON' : 'TOGGLE')}${a.melody ? ` melody:${a.melody}` : ''}`;
            if (a.action === 'cover') return `cover:${a.boneio_cover || '?'} ${a.action_cover || 'TOGGLE'}`;
            if (a.action === 'mqtt') return `mqtt:${a.topic || '?'}`;
            return a.action || '?';
          });
        }
      }
      return {
        input: input.boneio_input || input.input_id,
        name: input.name,
        mode: input._type || entityType,
        area: input.area,
        actions: Object.keys(actionSummary).length > 0 ? actionSummary : undefined,
      };
    });

  return {
    version: 1,
    entity_type: entityType,
    mode: 'edit_current_form',
    documentation_url: BONEIO_BLACK_DOCS_URL,
    webui_help_url: getWebUiHelpUrl(),
    current_entity: data,
    available_inputs: schema?.items?.properties?.boneio_input?.enum || [],
    configured_inputs: configuredInputsSummary,
    allowed_action_slots: getAllowedActionSlots(entityType),
    available_action_types: actionTypeOptions,
    action_output_options: actionOutputOptions,
    action_cover_options: actionCoverOptions,
    melody_options: [...MELODIES],
    available_outputs: getLocalOutputOptions(allOutputs, allOutputGroups, allAreas),
    available_covers: getLocalCoverOptions([...allCovers, ...remoteCoverEntities(allOutputs, allRemoteDevices)], allAreas),
    available_areas: allAreas.map((area) => ({ id: area.id, name: area.name })),
    available_remote_devices: allRemoteDevices.map((device) => ({
      id: device.id,
      name: device.name || device.id,
      protocol: device.protocol || 'mqtt',
      outputs: getRemoteOutputOptions(device),
      covers: getRemoteCoverOptions(device),
      binary_sensors: getRemoteBinarySensorOptions(device),
    })),
  };
}

/**
 * Builds the final prompt text that the user can paste into an external AI chat.
 */
export function buildAiConfigPrompt<T extends SupportedEntity>(params: BuildAiConfigPromptParams<T>): string {
  const context = buildAiConfigContext(params);

  return [
    'You are helping configure boneIO Black WebUI.',
    'Use only values from the provided JSON context.',
    'Do not invent IDs, action types, click types, outputs, covers, or remote devices.',
    'Return only valid JSON with no markdown, no explanations, and no code fences.',
    'The JSON response must have this shape:',
    '{"version":1,"entity_type":"event|binary_sensor","apply_to":"current_form","changes":{...}}',
    'Only include fields that should be changed.',
    'For actions, use the exact field names expected by boneIO, e.g. action, boneio_output, action_output, boneio_cover, action_cover.',
    'When clearing an optional scalar field, use null. When clearing actions for a slot, use an empty array.',
    '',
    'Output types and action guidance:',
    '- Each output in available_outputs has an output_type field: "light" or "switch".',
    '- For "switch" outputs: use action_output values like TOGGLE, ON, OFF.',
    '- For "light" outputs: you can also use BRIGHTNESS_UP, BRIGHTNESS_DOWN, BRIGHTNESS_UP_CYCLE, BRIGHTNESS_DOWN_CYCLE, SET_BRIGHTNESS, CYCLE_COLOR, CYCLE_PRESET.',
    '- An output with plays_melodies is the buzzer: with action_output ON and melody set to one of melody_options it plays that once instead of staying on.',
    '- Use the action_output_options list from the context to see all valid values.',
    '',
    'Remote devices:',
    '- available_remote_devices lists devices connected via ESPHome API, WLED, or MQTT.',
    '- Each remote device has outputs, covers, and binary_sensors arrays.',
    '- A remote output or cover is controlled through its entry in available_outputs or available_covers, like a local one:',
    '  action: "output", boneio_output: "<id>" or action: "cover", boneio_cover: "<id>". A remote device output with no such entry cannot be controlled yet.',
    '- Remote device binary_sensors are available as inputs for remote input configuration.',
    '',
    'Context JSON:',
    JSON.stringify(context, null, 2),
  ].join('\n');
}

/**
 * Parses the raw AI response and extracts a JSON object.
 */
function parseAiResponse(responseText: string): ParsedAiResponse {
  const trimmed = responseText.trim();
  const fencedMatch = trimmed.match(/^```(?:json)?\s*([\s\S]*?)\s*```$/i);
  const normalized = fencedMatch ? fencedMatch[1].trim() : trimmed;

  return JSON.parse(normalized) as ParsedAiResponse;
}

/**
 * Returns a copy of an action with unknown keys removed.
 */
function sanitizeActionObject(action: object): Action {
  const sanitizedEntries = Object.entries(action).filter(([key]) => ACTION_ALLOWED_FIELDS.has(key));

  return Object.fromEntries(sanitizedEntries) as Action;
}

/**
 * Validates and normalizes a single AI-generated action.
 */
function validateAndNormalizeAction(
  action: Record<string, unknown>,
  actionIndex: number,
  slot: string,
  actionTypeOptions: string[],
  actionOutputOptions: string[],
  actionCoverOptions: string[],
  t: TranslationFn,
): { action?: Action; errors: string[] } {
  const errors: string[] = [];

  if (!action || typeof action !== 'object' || Array.isArray(action)) {
    return { errors: [`${slot}[${actionIndex + 1}]: ${t('event_form.ai_invalid_action_object')}`] };
  }

  const sanitized = sanitizeActionObject(action);
  const normalizedActionType = typeof sanitized.action === 'string' ? sanitized.action.toLowerCase() : '';
  const allowedActionTypes = new Set(actionTypeOptions.map((option) => option.toLowerCase()));

  if (!normalizedActionType || !allowedActionTypes.has(normalizedActionType)) {
    return { errors: [`${slot}[${actionIndex + 1}]: ${t('event_form.ai_invalid_action_type')}`] };
  }

  sanitized.action = normalizedActionType as Action['action'];

  if (sanitized.action_output !== undefined) {
    const actionOutput = String(sanitized.action_output).toUpperCase();
    if (!actionOutputOptions.includes(actionOutput)) {
      errors.push(`${slot}[${actionIndex + 1}]: ${t('event_form.ai_invalid_output_action')}`);
    }
    sanitized.action_output = actionOutput as Action['action_output'];
  }

  if (sanitized.action_cover !== undefined) {
    const actionCover = String(sanitized.action_cover).toUpperCase();
    if (!actionCoverOptions.includes(actionCover)) {
      errors.push(`${slot}[${actionIndex + 1}]: ${t('event_form.ai_invalid_cover_action')}`);
    }
    sanitized.action_cover = actionCover as Action['action_cover'];
  }

  if (sanitized.melody !== undefined && !(MELODIES as readonly unknown[]).includes(sanitized.melody)) {
    errors.push(`${slot}[${actionIndex + 1}]: ${t('event_form.ai_invalid_melody')}`);
  }

  // Whether the outputs, covers and remote devices it names exist is the
  // controller's to say: AiConfigAssistant asks it before applying.

  const validationError = validateAction(sanitized, t);
  if (validationError) {
    errors.push(`${slot}[${actionIndex + 1}]: ${validationError}`);
  }

  if (errors.length > 0) {
    return { errors };
  }

  return { action: sanitized, errors: [] };
}

/**
 * Applies a validated AI JSON patch to the current form data.
 */
export function applyAiConfigResponse<T extends SupportedEntity>({
  entityType,
  data,
  responseText,
  schema,
  actionTypeOptions,
  actionOutputOptions,
  actionCoverOptions,
  t,
}: ApplyAiConfigResponseParams<T>): ApplyAiConfigResponseResult<T> {
  let parsed: ParsedAiResponse;

  try {
    parsed = parseAiResponse(responseText);
  } catch {
    return { errors: [t('event_form.ai_invalid_json')] };
  }

  if (parsed.version !== undefined && parsed.version !== 1) {
    return { errors: [t('event_form.ai_unsupported_version')] };
  }

  if (parsed.entity_type && parsed.entity_type !== entityType) {
    return { errors: [t('event_form.ai_wrong_entity_type')] };
  }

  if (parsed.apply_to && parsed.apply_to !== 'current_form') {
    return { errors: [t('event_form.ai_invalid_apply_target')] };
  }

  if (!parsed.changes || typeof parsed.changes !== 'object' || Array.isArray(parsed.changes)) {
    return { errors: [t('event_form.ai_missing_changes')] };
  }

  const allowedFields = getAllowedFields(entityType);
  const allowedInputs = new Set<string>((schema?.items?.properties?.boneio_input?.enum as string[] | undefined) || []);
  const nextData: Record<string, unknown> = { ...data };
  const errors: string[] = [];

  for (const key of Object.keys(parsed.changes)) {
    if (!allowedFields.has(key)) {
      errors.push(`${t('event_form.ai_unknown_field')}: ${key}`);
    }
  }

  if (errors.length > 0) {
    return { errors };
  }

  for (const [field, rawValue] of Object.entries(parsed.changes)) {
    if (field === 'actions') {
      if (!rawValue || typeof rawValue !== 'object' || Array.isArray(rawValue)) {
        errors.push(t('event_form.ai_invalid_actions_shape'));
        continue;
      }

      const allowedSlots = new Set(getAllowedActionSlots(entityType));
      const nextActions: Record<string, Action[] | undefined> = { ...(data.actions || {}) };

      for (const [slot, slotValue] of Object.entries(rawValue)) {
        if (!allowedSlots.has(slot as SupportedActionSlot)) {
          errors.push(`${t('event_form.ai_unknown_action_slot')}: ${slot}`);
          continue;
        }

        if (!Array.isArray(slotValue)) {
          errors.push(`${slot}: ${t('event_form.ai_action_slot_must_be_array')}`);
          continue;
        }

        const normalizedActions: Action[] = [];
        slotValue.forEach((action, index) => {
          const result = validateAndNormalizeAction(
            action,
            index,
            slot,
            actionTypeOptions,
            actionOutputOptions,
            actionCoverOptions,
            t,
          );

          if (result.errors.length > 0) {
            errors.push(...result.errors);
            return;
          }

          if (result.action) {
            normalizedActions.push(result.action);
          }
        });

        nextActions[slot] = normalizedActions;
      }

      nextData.actions = nextActions;
      continue;
    }

    if (field === 'mqtt_sequences') {
      if (entityType !== 'event') {
        errors.push(t('event_form.ai_field_not_supported'));
        continue;
      }

      if (!rawValue || typeof rawValue !== 'object' || Array.isArray(rawValue)) {
        errors.push(t('event_form.ai_invalid_mqtt_sequences'));
        continue;
      }

      const nextSequences = { ...((data as EventEntity).mqtt_sequences || {}) };
      for (const [sequenceKey, sequenceValue] of Object.entries(rawValue)) {
        if (!['double_then_long', 'single_then_long', 'double_then_single'].includes(sequenceKey)) {
          errors.push(`${t('event_form.ai_unknown_sequence_key')}: ${sequenceKey}`);
          continue;
        }
        if (typeof sequenceValue !== 'boolean') {
          errors.push(`${sequenceKey}: ${t('event_form.ai_boolean_required')}`);
          continue;
        }
        nextSequences[sequenceKey as keyof typeof nextSequences] = sequenceValue;
      }

      nextData.mqtt_sequences = nextSequences;
      continue;
    }

    if (field === 'boneio_input') {
      if (rawValue !== null && typeof rawValue !== 'string') {
        errors.push(`${field}: ${t('event_form.ai_string_required')}`);
        continue;
      }
      if (typeof rawValue === 'string' && allowedInputs.size > 0 && !allowedInputs.has(rawValue)) {
        errors.push(t('event_form.ai_unknown_input'));
        continue;
      }
      nextData[field] = rawValue === null ? undefined : rawValue;
      continue;
    }

    if (['show_in_ha', 'inverted', 'enable_triple_click', 'initial_send'].includes(field)) {
      if (rawValue !== null && typeof rawValue !== 'boolean') {
        errors.push(`${field}: ${t('event_form.ai_boolean_required')}`);
        continue;
      }
      nextData[field] = rawValue === null ? undefined : rawValue;
      continue;
    }

    if (field === 'name' || field === 'area' || field === 'device_class' || field === 'sequence_mode' || field === 'long_press_mqtt_mode' || field === 'kind') {
      if (rawValue !== null && typeof rawValue !== 'string') {
        errors.push(`${field}: ${t('event_form.ai_string_required')}`);
        continue;
      }
      nextData[field] = rawValue === null ? undefined : rawValue;
      continue;
    }

    if (field === 'bounce_time' || field === 'double_click_duration' || field === 'long_press_duration' || field === 'sequence_window_duration' || field === 'max_long_press_duration') {
      const isValidScalar = rawValue === null || typeof rawValue === 'string' || typeof rawValue === 'number';
      if (!isValidScalar) {
        errors.push(`${field}: ${t('event_form.ai_scalar_required')}`);
        continue;
      }
      nextData[field] = rawValue === null ? undefined : rawValue;
      continue;
    }

    nextData[field] = rawValue;
  }

  if (errors.length > 0) {
    return { errors };
  }

  return { data: nextData as T, errors: [] };
}

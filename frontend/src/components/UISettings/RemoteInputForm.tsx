/**
 * RemoteInputForm — dedicated form for editing remote (ESPHome) binary sensor inputs.
 *
 * Reuses the same layout, ActionFields, AreaSelect, TabsBox and InputTypeSwitcher
 * as BinarySensorForm / EventForm but omits GPIO-specific fields:
 *   - boneio_input (replaced by read-only sensor ID)
 *   - bounce_time  (not applicable to remote inputs)
 *   - initial_send (not applicable)
 *
 * The show_in_ha toggle defaults to OFF and uses remote-specific labels.
 */
import React, { useState } from 'react';
import { FaPlus } from 'react-icons/fa';
import { useTranslation } from '@/hooks/useTranslation';
import { canInputOptions } from '@/components/canNodes';
import { useZigbeeBridges } from '@/api/zigbee';
import { zigbeeInputOptions } from './helpers/zigbeeEntries';
import { isRemoteButton, listNoteKey, missingThere, nameAfterPick, remoteDeviceHasInputs } from './ActionFields/helpers';
import { protocolLabel } from './helpers/remoteProtocols';
import { NoticeCallout } from './ui';
import ActionFields, { validateAction, cleanActionFields } from './ActionFields';
import AiConfigAssistant from './AiConfigAssistant';
import AreaSelect from './widgets/AreaSelect';
import SettingsToggleGroup from './widgets/SettingsToggleGroup';
import { TabsBox } from '@/components/ui/tabs-box';
import SimpleTimePeriodInput from './widgets/SimpleTimePeriodInput';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import type {
  AreaEntity,
  OutputEntity,
  CoverEntity,
  BinarySensorEntity,
  RemoteDeviceEntity,
  EventEntity,
  Action,
} from '@/types/config';
import type { JsonSchema } from '@/types/jsonSchema';
import type { ActionDef, ActionInput, OutputGroupRecord } from './ActionFields/types';

/* ------------------------------------------------------------------ */
/*  Device class options — same as BinarySensorForm                    */
/* ------------------------------------------------------------------ */
const DEFAULT_DEVICE_CLASSES = [
  'battery', 'battery_charging', 'carbon_monoxide', 'cold', 'connectivity',
  'door', 'garage_door', 'gas', 'heat', 'light', 'lock', 'moisture',
  'motion', 'moving', 'occupancy', 'opening', 'plug', 'power', 'presence',
  'problem', 'running', 'safety', 'smoke', 'sound', 'tamper', 'vibration', 'window',
];

/* ------------------------------------------------------------------ */
/*  Props                                                              */
/* ------------------------------------------------------------------ */
/** A remote input entry: the binary_sensor / event fields plus where its state comes from. */
export type RemoteInputData = BinarySensorEntity & Omit<EventEntity, keyof BinarySensorEntity> & {
  /** Remote device (from remote_devices) the input lives on. */
  device_id?: string;
  /** Protocol of that device (mqtt, esphome_api, ...). */
  remote_source?: string;
  /** Input ID on the remote device. */
  input_id?: string;
  /** MQTT state topic override (mqtt devices only). */
  topic?: string;
  /** JSON field holding the state; dots go deeper, a number indexes a list (mqtt only). */
  value_key?: string;
  /** The device's word for on; alone, anything else is off (mqtt only). */
  payload_on?: string;
  /** The device's word for off; alone, anything else is on (mqtt only). */
  payload_off?: string;
  /** 'event' for event mode; absent means binary_sensor. */
  mode?: string;
  _type?: 'binary_sensor' | 'event';
};

interface RemoteInputFormProps {
  data: RemoteInputData;
  onChange: (data: RemoteInputData) => void;
  onSave: () => void;
  onCancel: () => void;
  isNew: boolean;
  schema?: JsonSchema;
  allOutputs?: OutputEntity[];
  allOutputGroups?: OutputGroupRecord[];
  allCovers?: CoverEntity[];
  allAreas?: AreaEntity[];
  allRemoteDevices?: RemoteDeviceEntity[];
  allBinarySensors?: BinarySensorEntity[];
  /** Remote inputs for condition entity picker */
  allRemoteInputs?: Array<Record<string, unknown>>;
  /** Virtual switches — flags with no hardware, usable in conditions. */
  allVirtualSwitches?: Array<Record<string, unknown>>;
  onValidationChange?: (hasErrors: boolean) => void;
  attemptedSubmit?: boolean;
  savedOutputs?: OutputEntity[];
  savedOutputGroups?: OutputGroupRecord[];
  savedCovers?: CoverEntity[];
  /** Optional initial tab (e.g., 'single', 'double', 'long', 'pressed'). */
  initialTab?: 'basic' | 'single' | 'double' | 'triple' | 'long' | 'sequences' | 'advanced' | 'pressed' | 'released';
}

/* ------------------------------------------------------------------ */
/*  Component                                                          */
/* ------------------------------------------------------------------ */
const RemoteInputForm: React.FC<RemoteInputFormProps> = ({
  data,
  onChange,
  schema,
  allOutputs = [],
  allOutputGroups = [],
  allCovers = [],
  allAreas = [],
  allRemoteDevices = [],
  allBinarySensors = [],
  allRemoteInputs = [],
  allVirtualSwitches = [],
  onValidationChange,
  attemptedSubmit = false,
  savedOutputs,
  savedOutputGroups,
  savedCovers,
  initialTab,
}) => {
  const { t } = useTranslation();
  const zigbeeBridges = useZigbeeBridges();

  // A device on CAN detects clicks itself: an Edge Input 4 with fixed
  // timings, a slave Black with its own settings. No timings or sequences here.
  const isCan = data.remote_source === 'can';
  // No device_type is the schema default, boneio_black.
  const remoteDevice = allRemoteDevices.find((d) => d.id === data.device_id);
  const canBlack = isCan && !!remoteDevice && remoteDevice.device_type !== 'edge_input4';
  // Another controller over its API lists its inputs. A button there detects its
  // clicks itself; from a sensor there, in event mode, they are detected here.
  const isController = data.remote_source === 'boneio_api';
  const controllerInputs = (isController && remoteDevice?._inputs) || [];
  const isButton = isRemoteButton(allRemoteDevices, data);
  // That controller runs the actions it has for this input itself, whatever is set here.
  const onOtherBlack = isController || canBlack
    || (data.remote_source === 'mqtt' && !!remoteDevice && (remoteDevice.device_type ?? 'boneio_black') === 'boneio_black');
  const listNote = listNoteKey(remoteDevice, controllerInputs);
  const isMissing = isController && missingThere(remoteDevice, controllerInputs, data.input_id);
  // An action that goes on while the button is held needs that controller to keep telling of the hold.
  const holdsOn = isButton && ['long', 'double_then_long', 'single_then_long'].some((type) =>
    (data.actions?.[type] as ActionInput[] | undefined)?.some((action) => {
      const a = action as ActionDef;
      return !!a.repeat || !!a.min_duration || /^BRIGHTNESS_(UP|DOWN)/.test(a.action_output ?? '');
    }));
  // Where the controller listens when no topic is given: a boneIO Black
  // publishes under boneio/<id>, any other device under its bare id.
  const mqttPrefix = (remoteDevice?.device_type ?? 'boneio_black') === 'boneio_black' ? `boneio/${data.device_id}` : data.device_id;

  // Determine mode from data (binary_sensor vs event)
  const mode: 'binary_sensor' | 'event' =
    data.mode === 'event' || data._type === 'event' ? 'event' : 'binary_sensor';

  // State for active tab — differs per mode
  const [bsTab, setBsTab] = useState<'basic' | 'pressed' | 'released'>(
    initialTab === 'pressed' || initialTab === 'released' ? initialTab : 'basic'
  );
  const [evTab, setEvTab] = useState<
    'basic' | 'single' | 'double' | 'triple' | 'long' | 'sequences' | 'advanced'
  >(
    initialTab && ['single', 'double', 'triple', 'long', 'sequences', 'advanced'].includes(initialTab)
      ? initialTab as 'single' | 'double' | 'triple' | 'long' | 'sequences' | 'advanced'
      : 'basic'
  );

  /* ---------- schema-derived enums ---------- */
  const deviceClassOptions =
    (schema?.items?.properties?.device_class?.enum as string[] | undefined) || DEFAULT_DEVICE_CLASSES;
  const rawActionTypeOptions =
    (schema?.items?.properties?.actions?.properties?.single?.items?.properties?.action?.enum as string[] | undefined) ||
    (schema?.items?.properties?.actions?.properties?.pressed?.items?.properties?.action?.enum as string[] | undefined) || [
      'mqtt', 'output', 'cover',
    ];
  // Deduplicate: schema may provide both uppercase and lowercase variants
  const actionTypeOptions = [...new Set(rawActionTypeOptions.map((o: string) => o.toLowerCase()))] as string[];
  const actionOutputOptions =
    (schema?.items?.properties?.actions?.properties?.single?.items?.properties?.action_output?.enum as string[] | undefined) ||
    (schema?.items?.properties?.actions?.properties?.pressed?.items?.properties?.action_output?.enum as string[] | undefined) || [
      'TOGGLE', 'ON', 'OFF', 'BRIGHTNESS_UP', 'BRIGHTNESS_DOWN', 'BRIGHTNESS_UP_CYCLE', 'BRIGHTNESS_DOWN_CYCLE', 'SET_BRIGHTNESS', 'CYCLE_COLOR', 'CYCLE_PRESET',
    ];
  const actionCoverOptions =
    (schema?.items?.properties?.actions?.properties?.single?.items?.properties?.action_cover?.enum as string[] | undefined) ||
    (schema?.items?.properties?.actions?.properties?.pressed?.items?.properties?.action_cover?.enum as string[] | undefined) || [
      'TOGGLE', 'OPEN', 'CLOSE', 'STOP', 'TOGGLE_OPEN', 'TOGGLE_CLOSE', 'SMART_TOGGLE', 'SET_POSITION', 'TILT', 'TILT_OPEN', 'TILT_CLOSE', 'TILT_STEP_OPEN', 'TILT_STEP_CLOSE',
    ];

  /* ---------- field helpers ---------- */
  const updateField = (field: string, value: unknown) => {
    onChange({ ...data, [field]: value });
  };

  /* ---------- action CRUD (shared for both modes) ---------- */
  const updateAction = (type: string, index: number, field: string, value: unknown) => {
    const actions = { ...data.actions };
    if (!actions[type]) actions[type] = [];
    const updated: ActionInput[] = [...actions[type]];

    if (field === 'action') {
      updated[index] = cleanActionFields(value as string, updated[index]);
    } else if (field === '__batch') {
      const cur: Record<string, unknown> = { ...updated[index] };
      for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
        if (v === undefined) delete cur[k];
        else cur[k] = v;
      }
      updated[index] = cur;
    } else if (field === 'boneio_output' || field === 'boneio_cover') {
      const { pin, ...rest } = updated[index] || {};
      updated[index] = { ...rest, [field]: value };
    } else {
      updated[index] = { ...updated[index], [field]: value };
    }

    // The edited entries are raw records; they carry the Action fields the editor writes.
    actions[type] = updated as Action[];
    onChange({ ...data, actions });
  };

  const addAction = (type: string) => {
    const actions = { ...data.actions };
    if (!actions[type]) actions[type] = [];
    actions[type] = [...actions[type], { action: 'output' }];
    onChange({ ...data, actions });
  };

  const removeAction = (type: string, index: number) => {
    const actions = { ...data.actions };
    if (!actions[type]) return;
    actions[type] = actions[type].filter((_: Action, i: number) => i !== index);
    onChange({ ...data, actions });
  };

  const updateMqttSequence = (seqType: string, enabled: boolean) => {
    onChange({ ...data, mqtt_sequences: { ...data.mqtt_sequences, [seqType]: enabled } });
  };

  /* ---------- validation ---------- */
  const getValidationErrors = (): string[] => {
    const errors: string[] = [];
    const actionTypes =
      mode === 'event'
        ? ['single', 'double', 'triple', 'long', 'double_then_long', 'single_then_long', 'double_then_single']
        : ['pressed', 'released'];

    actionTypes.forEach((type) => {
      const acts = data.actions?.[type] || [];
      acts.forEach((action: Action, idx: number) => {
        const err = validateAction(action, t);
        if (err) errors.push(`${type} action ${idx + 1}: ${err}`);
      });
    });
    return errors;
  };

  const validationErrors = getValidationErrors();
  React.useEffect(() => {
    onValidationChange?.(validationErrors.length > 0);
  }, [validationErrors.length, onValidationChange]);

  /* ---------- render a single ActionFields row ---------- */
  const renderActionRow = (action: Action, type: string, index: number) => (
    <ActionFields
      key={index}
      action={action}
      index={index}
      onUpdate={(field, value) => updateAction(type, index, field, value)}
      onRemove={() => removeAction(type, index)}
      allOutputs={allOutputs}
      allOutputGroups={allOutputGroups}
      allCovers={allCovers}
      allAreas={allAreas}
      allRemoteDevices={allRemoteDevices}
      actionTypeOptions={actionTypeOptions}
      actionOutputOptions={actionOutputOptions}
      actionCoverOptions={actionCoverOptions}
      showValidation={attemptedSubmit}
      savedOutputs={savedOutputs}
      savedOutputGroups={savedOutputGroups}
      savedCovers={savedCovers}
      clickType={type as 'pressed' | 'released' | 'single' | 'double' | 'triple' | 'long' | 'double_then_long' | 'single_then_long' | 'double_then_single'}
      allBinarySensors={allBinarySensors}
      allRemoteInputs={allRemoteInputs}
      allVirtualSwitches={allVirtualSwitches}
      excludeEntityId={data.id}
      inputSource={data.remote_source}
      preferredArea={data.area}
    />
  );

  /* ---------- helper: action tab panel ---------- */
  const actionTabContent = (type: string, labelKey: string, emptyKey: string) => (
    <div className="space-y-4">
      <div className="flex justify-between items-center">
        <h3 className="text-lg font-semibold">{t(labelKey)}</h3>
        <button type="button" onClick={() => addAction(type)} className="btn btn-primary btn-sm">
          <FaPlus className="mr-2" />
          {t('inputs.add_action')}
        </button>
      </div>
      {data.actions?.[type]?.length
        ? data.actions[type].map((a: Action, i: number) => renderActionRow(a, type, i))
        : (
          <div className="text-center py-8 text-base-content/60">
            <p>{t(emptyKey)}</p>
            <p className="text-sm">{t('inputs.click_add_action')}</p>
          </div>
        )}
    </div>
  );

  /* ================================================================ */
  /*  BASIC SETTINGS panel — shared across both modes                  */
  /* ================================================================ */
  const basicSettings = (
    <div className="space-y-4">
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {/* Display Name */}
        <div className="form-control">
          <label className="label">
            <span className="label-text font-medium">{t('outputs.display_name')}</span>
          </label>
          <input
            type="text"
            className="input w-full"
            placeholder={t('sensors.binary_sensor_name_placeholder')}
            value={data.name || ''}
            onChange={(e) => updateField('name', e.target.value)}
          />
          <label className="label">
            <span className="label-text-alt">{t('common.optional')}</span>
          </label>
        </div>

        {/* Custom Input ID */}
        <div className="form-control">
          <label className="label">
            <span className="label-text font-medium">{t('inputs.custom_input_id')}</span>
          </label>
          <input
            type="text"
            className="input w-full"
            placeholder={t('inputs.custom_input_id_placeholder')}
            value={data.id || ''}
            onChange={(e) => updateField('id', e.target.value)}
          />
          <label className="label">
            <span className="label-text-alt">{t('inputs.custom_input_id_hint')}</span>
          </label>
        </div>

        {/* Remote Device (device_id) — only devices with binary sensors */}
        <div className="form-control">
          <label className="label">
            <span className="label-text font-medium">{t('remote_devices.device')}</span>
          </label>
          <Select
            value={data.device_id || '_none_'}
            onValueChange={(v) => {
              const deviceId = v === '_none_' ? '' : v;
              const device = allRemoteDevices.find(d => d.id === deviceId);
              // Auto-set remote_source from device protocol
              const protocol = device?.protocol || 'esphome_api';
              onChange({ ...data, device_id: deviceId, input_id: '', remote_source: protocol });
            }}
          >
            <SelectTrigger className="w-full">
              <SelectValue placeholder={t('remote_devices.select_device')} />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="_none_">{t('remote_devices.select_device')}</SelectItem>
              {allRemoteDevices
                .filter(remoteDeviceHasInputs)
                .map((device) => {
                  return (
                    <SelectItem key={device.id} value={device.id}>
                      {device.name || device.id}{device.protocol ? ` (${protocolLabel(device.protocol)})` : ''}
                    </SelectItem>
                  );
                })}
            </SelectContent>
          </Select>
          {attemptedSubmit && !data.device_id && (
            <label className="label">
              <span className="label-text-alt text-error">{t('validation.required')}</span>
            </label>
          )}
        </div>

        {/* Input/Sensor ID (input_id) — dropdown from selected device's binary sensors */}
        <div className="form-control">
          <label className="label">
            <span className="label-text font-medium">{t('inputs.device_input')}</span>
          </label>
          {(() => {
            const selectedDevice = allRemoteDevices.find(d => d.id === data.device_id);
            const availableInputs: Array<{ id: string; name?: string }> =
              selectedDevice?.protocol === 'can'
                ? canInputOptions(selectedDevice?.device_type)
                : selectedDevice?.protocol === 'zigbee2mqtt'
                ? zigbeeInputOptions(zigbeeBridges.filter((b) => b.id === selectedDevice.id))
                : isController
                ? controllerInputs
                : selectedDevice?.esphome_api?.binary_sensors ||
                  selectedDevice?.esphome_api?._discovered_binary_sensors ||
                  [];

            // An MQTT device announces nothing, so there is no list to pick
            // from — the id is whatever the publisher calls it, and for a
            // boneIO peer it also decides the default topic.
            if (data.remote_source === 'mqtt') {
              return (
                <input
                  type="text"
                  className="input input-bordered w-full font-mono"
                  placeholder="in_01"
                  value={data.input_id || ''}
                  onChange={(e) => updateField('input_id', e.target.value)}
                  disabled={!data.device_id}
                  spellCheck={false}
                />
              );
            }

            return (
              <Select
                value={data.input_id || '_none_'}
                onValueChange={(v) => {
                  const inputId = v === '_none_' ? '' : v;
                  // A Zigbee button press is an event; a Zigbee sensor a binary sensor.
                  if (data.remote_source === 'zigbee2mqtt') {
                    onChange({ ...data, input_id: inputId, mode: inputId.includes('/action/') ? 'event' : undefined });
                  } else if (isController) {
                    const picked = controllerInputs.find((i) => i.id === inputId);
                    onChange({
                      ...data,
                      input_id: inputId,
                      mode: picked?.mode === 'event' ? 'event' : undefined,
                      name: nameAfterPick(data.name, controllerInputs.find((i) => i.id === data.input_id), picked),
                    });
                  } else {
                    updateField('input_id', inputId);
                  }
                }}
                disabled={!data.device_id}
              >
                <SelectTrigger className="w-full">
                  <SelectValue placeholder={
                    data.device_id
                      ? t('remote_devices.select_device_first')
                      : t('remote_devices.select_device')
                  } />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="_none_">{t('inputs.select_input')}</SelectItem>
                  {/* The saved one stays, whatever the other controller says now. */}
                  {isController && data.input_id && !controllerInputs.some((i) => i.id === data.input_id) && (
                    <SelectItem value={data.input_id}>
                      {isMissing ? t('remote_devices.item_missing', { id: data.input_id }) : data.input_id}
                    </SelectItem>
                  )}
                  {availableInputs.map((input) => (
                    <SelectItem key={input.id} value={input.id}>
                      {input.name ? `${input.name} (${input.id})` : input.id}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            );
          })()}
          {(listNote || isMissing) && (
            <NoticeCallout
              variant={isMissing ? 'warning' : 'info'}
              className="mt-2"
              message={
                <>
                  {isMissing && <p>{t('remote_devices.item_missing_note', { id: data.input_id! })}</p>}
                  {listNote && <p>{t(listNote)}</p>}
                </>
              }
            />
          )}
          {isButton && mode !== 'event' && (
            <NoticeCallout variant="warning" className="mt-2" message={t('inputs.remote_button_note')} />
          )}
          {onOtherBlack && data.input_id && (
            <p className="text-xs text-base-content/60 mt-2">{t('inputs.remote_own_actions')}</p>
          )}
          {attemptedSubmit && !data.input_id && (
            <label className="label">
              <span className="label-text-alt text-error">{t('validation.required')}</span>
            </label>
          )}
        </div>

        {/* Topic — mqtt only. Left empty it defaults to where a boneIO
            publishes its own inputs, which is the common case. */}
        {data.remote_source === 'mqtt' && (
          <div className="form-control">
            <label className="label">
              <span className="label-text font-medium">{t('inputs.mqtt_topic')}</span>
            </label>
            <input
              type="text"
              className="input input-bordered w-full font-mono"
              placeholder={
                data.device_id && data.input_id
                  ? `${mqttPrefix}/input/${data.input_id}`
                  : 'boneio/blk_xxx/input/in_01'
              }
              value={data.topic || ''}
              onChange={(e) => updateField('topic', e.target.value || undefined)}
              spellCheck={false}
            />
            <label className="label">
              <span className="label-text-alt opacity-60">{t('inputs.mqtt_topic_hint')}</span>
            </label>
          </div>
        )}

        {/* Where the state sits in a JSON message, and the device's own words for on and off. */}
        {data.remote_source === 'mqtt' && (
          <div className="form-control">
            <label className="label" htmlFor="remote-input-value-key">
              <span className="label-text font-medium">{t('inputs.mqtt_value_key')}</span>
            </label>
            <input
              id="remote-input-value-key"
              type="text"
              className="input input-bordered w-full font-mono"
              placeholder="val"
              value={data.value_key || ''}
              onChange={(e) => updateField('value_key', e.target.value || undefined)}
              spellCheck={false}
            />
            <label className="label">
              <span className="label-text-alt opacity-60">{t('inputs.mqtt_value_key_hint')}</span>
            </label>
          </div>
        )}
        {data.remote_source === 'mqtt' && (
          <div className="form-control md:col-span-2">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {(['payload_on', 'payload_off'] as const).map((field) => (
                <div key={field}>
                  <label className="label" htmlFor={`remote-input-${field}`}>
                    <span className="label-text font-medium">{t(`inputs.mqtt_${field}`)}</span>
                  </label>
                  <input
                    id={`remote-input-${field}`}
                    type="text"
                    className="input input-bordered w-full font-mono"
                    value={data[field] || ''}
                    onChange={(e) => updateField(field, e.target.value || undefined)}
                    spellCheck={false}
                  />
                </div>
              ))}
            </div>
            <label className="label">
              <span className="label-text-alt opacity-60">{t('inputs.mqtt_payload_hint')}</span>
            </label>
          </div>
        )}

        {/* Area */}
        <AreaSelect
          value={data.area}
          onChange={(v) => updateField('area', v)}
          areas={allAreas}
        />

        {/* Device class */}
        <div className="form-control">
          <label className="label">
            <span className="label-text font-medium">{t('inputs.device_class')}</span>
          </label>
          <Select
            value={data.device_class || '_none_'}
            onValueChange={(v) => updateField('device_class', v === '_none_' ? '' : v)}
          >
            <SelectTrigger className="w-full">
              <SelectValue placeholder={t('inputs.none')} />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="_none_">{t('inputs.none')}</SelectItem>
              {deviceClassOptions.map((dc: string) => (
                <SelectItem key={dc} value={dc}>
                  {dc.split('_').map((w: string) => w.charAt(0).toUpperCase() + w.slice(1)).join(' ')}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>

      {/* ---- Options ---- */}
      <div className="divider">{t('settings.options')}</div>

      <SettingsToggleGroup
        items={[
          {
            key: 'show_in_ha',
            label: t('inputs.forward_to_ha'),
            description: t('inputs.forward_to_ha_hint'),
            checked: data.show_in_ha === true,
            onChange: (checked) => updateField('show_in_ha', checked),
          },
          // A button of another controller sends clicks, not a state to invert.
          ...(isButton ? [] : [{
            key: 'inverted',
            label: t('inputs.inverted'),
            description: t('inputs.inverted_hint'),
            checked: data.inverted === true,
            onChange: (checked: boolean) => updateField('inverted', checked),
          }]),
        ]}
      />
    </div>
  );

  /* ================================================================ */
  /*  MODE: binary_sensor — tabs: Basic | Pressed | Released           */
  /* ================================================================ */
  if (mode === 'binary_sensor') {
    return (
      <div className="space-y-4">
        {/* Validation errors */}
        {attemptedSubmit && validationErrors.length > 0 && (
          <div className="alert alert-error sticky top-0 z-10">
            <ul className="list-disc list-inside">
              {validationErrors.map((e, i) => <li key={i}>{e}</li>)}
            </ul>
          </div>
        )}

        <AiConfigAssistant
          entityType="binary_sensor"
          section="remote_inputs"
          data={data}
          schema={schema}
          allOutputs={allOutputs}
          allOutputGroups={allOutputGroups}
          allCovers={allCovers}
          allAreas={allAreas}
          allRemoteDevices={allRemoteDevices}
          actionTypeOptions={actionTypeOptions}
          actionOutputOptions={actionOutputOptions}
          actionCoverOptions={actionCoverOptions}
          onApply={onChange}
        />

        <TabsBox
          name="remote_bs_tabs"
          activeTab={bsTab}
          onTabChange={(id) => setBsTab(id as typeof bsTab)}
          tabs={[
            { id: 'basic', label: t('settings.basic_settings'), content: basicSettings },
            {
              id: 'pressed',
              label: t('inputs.pressed_actions'),
              badge: data.actions?.pressed?.length || undefined,
              content: actionTabContent('pressed', 'inputs.pressed_actions', 'inputs.no_pressed_actions'),
            },
            {
              id: 'released',
              label: t('inputs.released_actions'),
              badge: data.actions?.released?.length || undefined,
              content: actionTabContent('released', 'inputs.released_actions', 'inputs.no_released_actions'),
            },
          ]}
        />
      </div>
    );
  }

  /* ================================================================ */
  /*  MODE: event — tabs: Basic | Single | Double | Triple | Long |    */
  /*                       Sequences | Advanced                        */
  /* ================================================================ */
  return (
    <div className="space-y-4">
      {attemptedSubmit && validationErrors.length > 0 && (
        <div className="alert alert-error sticky top-0 z-10">
          <ul className="list-disc list-inside">
            {validationErrors.map((e, i) => <li key={i}>{e}</li>)}
          </ul>
        </div>
      )}

      <AiConfigAssistant
        entityType="event"
        section="remote_inputs"
        data={data}
        schema={schema}
        allOutputs={allOutputs}
        allOutputGroups={allOutputGroups}
        allCovers={allCovers}
        allAreas={allAreas}
        allRemoteDevices={allRemoteDevices}
        actionTypeOptions={actionTypeOptions}
        actionOutputOptions={actionOutputOptions}
        actionCoverOptions={actionCoverOptions}
        onApply={onChange}
      />

      {/* DaisyUI Tabs */}
      <div role="tablist" className="tabs tabs-box">
        {(['basic', 'single', 'double', 'triple', 'long', 'sequences', 'advanced'] as const)
          .filter((tabId) => !(isCan && tabId === 'sequences'))
          .map(
          (tabId) => {
            let label = '';
            if (tabId === 'basic') label = t('settings.basic_settings');
            else if (tabId === 'advanced') label = t('settings.advanced_settings');
            else if (tabId === 'sequences') {
              const seqCount =
                (data.actions?.double_then_long?.length || 0) +
                (data.actions?.single_then_long?.length || 0) +
                (data.actions?.double_then_single?.length || 0);
              label = `${t('event_form.sequences')}${seqCount ? ` (${seqCount})` : ''}`;
            } else {
              const count = data.actions?.[tabId]?.length || 0;
              const translationKey =
                tabId === 'single' ? 'event_form.single_click'
                : tabId === 'double' ? 'event_form.double_click'
                : tabId === 'triple' ? 'event_form.triple_click'
                : 'event_form.long_click';
              label = `${t(translationKey)}${count ? ` (${count})` : ''}`;
            }
            return (
              <input
                key={tabId}
                type="radio"
                name="remote_event_tabs"
                role="tab"
                className="tab"
                aria-label={label}
                checked={evTab === tabId}
                onChange={() => setEvTab(tabId)}
              />
            );
          },
        )}
      </div>

      <div className="border border-base-300 rounded-b-box rounded-tr-box bg-base-100 p-4">
        {evTab === 'basic' && basicSettings}

        {evTab === 'single' && actionTabContent('single', 'event_form.single_click', 'inputs.no_pressed_actions')}
        {evTab === 'double' && actionTabContent('double', 'event_form.double_click', 'inputs.no_pressed_actions')}
        {evTab === 'triple' && actionTabContent('triple', 'event_form.triple_click', 'inputs.no_pressed_actions')}
        {holdsOn && (evTab === 'long' || evTab === 'sequences') && (
          <NoticeCallout variant="info" className="mb-4" message={t('inputs.remote_hold_hint')} />
        )}
        {evTab === 'long' && actionTabContent('long', 'event_form.long_click', 'inputs.no_pressed_actions')}

        {/* Sequences tab */}
        {evTab === 'sequences' && (
          <div className="space-y-6">
            {(['double_then_long', 'single_then_long', 'double_then_single'] as const).map((seqType) => {
              const seqEnabled = data.mqtt_sequences?.[seqType] !== false;
              const labelKey =
                seqType === 'double_then_long' ? 'event_form.double_then_long'
                : seqType === 'single_then_long' ? 'event_form.single_then_long'
                : 'event_form.double_then_single';
              return (
                <div key={seqType} className="space-y-3">
                  <div className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      className="toggle toggle-sm toggle-primary"
                      checked={seqEnabled}
                      onChange={(e) => updateMqttSequence(seqType, e.target.checked)}
                    />
                    <h4 className="text-base font-semibold">{t(labelKey)}</h4>
                    {!!data.actions?.[seqType]?.length && (
                      <span className="badge badge-sm">{data.actions[seqType].length}</span>
                    )}
                  </div>
                  {seqEnabled && actionTabContent(seqType, labelKey, 'inputs.no_pressed_actions')}
                </div>
              );
            })}
          </div>
        )}

        {/* Advanced tab */}
        {evTab === 'advanced' && isButton && (
          <p className="text-sm text-base-content/70">{t('inputs.remote_button_timings')}</p>
        )}
        {evTab === 'advanced' && !isButton && (
          <div className="space-y-4">
            <h3 className="text-lg font-semibold">{t('settings.advanced_settings')}</h3>

            {isCan && (
              <p className="text-sm text-base-content/70">
                {t(canBlack ? 'can.black_timing_note' : 'can.module_timing_note')}
              </p>
            )}

            {!isCan && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {/* Double click window */}
              <div className="form-control">
              <SimpleTimePeriodInput
                  label={t('event_form.double_click_duration')}
                  value={data.double_click_duration || '220ms'}
                  onChange={(v) => updateField('double_click_duration', v)}
                  maximum={2000}
                  minimum={50}
                  allowedUnits={['ms', 's']}
                />
                <label className="label">
                  <span className="label-text-alt">{t('event_form.double_click_duration_hint')} ({t('common.default')}: 220ms)</span>
                </label>
              </div>

              {/* Long press threshold */}
              <div className="form-control">
                <SimpleTimePeriodInput
                  label={t('event_form.long_press_duration')}
                  value={data.long_press_duration || '400ms'}
                  onChange={(v) => updateField('long_press_duration', v)}
                  maximum={5000}
                  minimum={100}
                  allowedUnits={['ms', 's']}
                />
                <label className="label">
                  <span className="label-text-alt">{t('event_form.long_press_duration_hint')} ({t('common.default')}: 400ms)</span>
                </label>
              </div>

              {/* Sequence window */}
              <div className="form-control">
                <SimpleTimePeriodInput
                  label={t('event_form.sequence_window_duration')}
                  value={data.sequence_window_duration || '500ms'}
                  onChange={(v) => updateField('sequence_window_duration', v)}
                  maximum={5000}
                  minimum={100}
                  allowedUnits={['ms', 's']}
                />
                <label className="label">
                  <span className="label-text-alt">{t('event_form.sequence_window_duration_hint')} ({t('common.default')}: 500ms)</span>
                </label>
              </div>

              {/* Sequence mode */}
              <div className="form-control">
                <label className="label">
                  <span className="label-text font-medium">{t('event_form.sequence_mode')}</span>
                </label>
                <Select
                  value={data.sequence_mode || 'exclusive'}
                  onValueChange={(v) => updateField('sequence_mode', v)}
                >
                  <SelectTrigger className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="exclusive">{t('event_form.sequence_mode_exclusive')}</SelectItem>
                    <SelectItem value="immediate">{t('event_form.sequence_mode_immediate')}</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
            )}

            {/* Enable triple click */}
            <SettingsToggleGroup
              items={[
                {
                  key: 'enable_triple_click',
                  label: t('event_form.enable_triple_click'),
                  description: t('event_form.enable_triple_click_hint'),
                  checked: data.enable_triple_click === true,
                  onChange: (checked) => updateField('enable_triple_click', checked),
                },
              ]}
            />

            {/* Long press MQTT mode - a module sends one long press, never periodic */}
            {!isCan && (<>
            <div className="form-control">
              <label className="label">
                <span className="label-text font-medium">{t('event_form.long_press_mqtt_mode')}</span>
              </label>
              <Select
                value={data.long_press_mqtt_mode || 'single'}
                onValueChange={(v) => updateField('long_press_mqtt_mode', v)}
              >
                <SelectTrigger className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="single">{t('event_form.long_press_mqtt_single')}</SelectItem>
                  <SelectItem value="periodic">{t('event_form.long_press_mqtt_periodic')}</SelectItem>
                </SelectContent>
              </Select>
              <label className="label">
                <span className="label-text-alt">
                  {data.long_press_mqtt_mode === 'periodic'
                    ? t('event_form.long_press_mqtt_periodic_hint')
                    : t('event_form.long_press_mqtt_single_hint')}
                </span>
              </label>
            </div>

            {/* Max long press duration */}
            <div className="form-control">
              <SimpleTimePeriodInput
                label={t('event_form.max_long_press_duration')}
                value={data.max_long_press_duration || '30s'}
                onChange={(v) => updateField('max_long_press_duration', v)}
                maximum={30000}
                minimum={1000}
                allowedUnits={['s']}
              />
              <label className="label">
                <span className="label-text-alt">{t('event_form.max_long_press_duration_hint')} ({t('common.default')}: 30s)</span>
              </label>
            </div>
            </>)}

            {/* Restore defaults */}
            <div className="mt-4">
              <button
                type="button"
                className="btn btn-sm btn-outline"
                onClick={() => {
                  updateField('double_click_duration', '220ms');
                  updateField('long_press_duration', '400ms');
                  updateField('sequence_window_duration', '500ms');
                  updateField('max_long_press_duration', '30s');
                }}
              >
                {t('event_form.restore_defaults')}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};

export default RemoteInputForm;

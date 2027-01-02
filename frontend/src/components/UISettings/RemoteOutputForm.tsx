import { NoticeCallout } from './ui';
/**
 * RemoteOutputForm — dedicated form for editing remote output entries.
 *
 * Lets the user:
 *   1. Pick a remote device (only devices with switches or lights)
 *   2. Pick an output (switch/light) from that device
 *   3. Set output_type (switch, light, valve, cover)
 *   4. Set on_disconnect policy (ignore, turn_off)
 *   5. Optionally set name, id, area, show_in_ha
 *   6. Momentary turn on/off, adjustable duration (Advanced)
 *   7. Shared interlock groups with local outputs (Advanced)
 */
import React, { useState, useEffect } from 'react';
import { useTranslation } from '@/hooks/useTranslation';
import axios from '@/api/axios';
import AreaSelect from './widgets/AreaSelect';
import SettingsToggleGroup from './widgets/SettingsToggleGroup';
import SimpleTimePeriodInput from './widgets/SimpleTimePeriodInput';
import { sanitizeId } from './helpers/idValidation';
import { TabsBox } from '@/components/ui/tabs-box';
import { useZigbeeBridges } from '@/api/zigbee';
import {
  coverSupportsTilt, getDeviceCovers, getDeviceEntities, listNoteKey, hasOwnTopics, missingThere, nameAfterPick,
  remoteDeviceHasOutputs,
} from './ActionFields/helpers';
import { protocolLabel } from './helpers/remoteProtocols';
import { coverTypeBadge } from './helpers/outputPicker';
import { COVER_KINDS, OUTPUT_KINDS, entityLabel, outputCandidates } from './helpers/zigbeeEntries';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import type {
  AreaEntity,
  RemoteDeviceEntity,
} from '@/types/config';

/* ------------------------------------------------------------------ */
/*  Types                                                              */
/* ------------------------------------------------------------------ */

/** Output type variants supported by remote outputs. */
type RemoteOutputType = 'switch' | 'light' | 'valve' | 'cover';

/** What an output on a device with MQTT topics of its own is switched and read with. */
const TOPIC_FIELDS = ['command_topic', 'topic', 'payload_on', 'payload_off', 'availability_topic'] as const;
const TOPIC_EXAMPLES: Record<typeof TOPIC_FIELDS[number], string> = {
  command_topic: 'n64/c4/cmd/out/1', topic: 'n64/c4/out1', payload_on: 'ON', payload_off: 'OFF', availability_topic: 'n64/c4/stat',
};

/** Data shape for a single remote_outputs[] entry. */
interface RemoteOutputFormData {
  /** Custom entity ID (optional — auto-generated if absent). */
  id?: string;
  /** Display name. */
  name?: string;
  /** Remote device identifier. */
  device_id?: string;
  /** Entity on the remote device (switch/light/cover object_id). */
  output_id?: string;
  /** Output category. */
  output_type?: RemoteOutputType;
  /** Protocol of the remote source (esphome_api, wled, mqtt). */
  remote_source?: string;
  /** Where the output takes commands, for a device with MQTT topics of its own. */
  command_topic?: string;
  /** Where that device tells the output's state. */
  topic?: string;
  /** The device's word for on, sent and read. */
  payload_on?: string;
  /** The device's word for off, sent and read. */
  payload_off?: string;
  /** Where the device says online and offline. */
  availability_topic?: string;
  /** What to do when the remote device disconnects. */
  on_disconnect?: 'ignore' | 'turn_off';
  /** Area assignment. */
  area?: string;
  /** Whether to expose in Home Assistant. */
  show_in_ha?: boolean;
  /** Momentary turn-on duration (e.g. "500ms"). */
  momentary_turn_on?: string;
  /** Momentary turn-off duration. */
  momentary_turn_off?: string;
  /** Enable adjustable duration slider in HA. */
  adjustable_duration?: boolean;
  /** Default duration for adjustable duration. */
  duration_default?: string;
  /** Minimum duration. */
  duration_min?: string;
  /** Maximum duration. */
  duration_max?: string;
  /** Duration unit for HA display. */
  duration_unit?: 's' | 'min';
  /** Interlock group name or array. */
  interlock_group?: string | string[];
  /** Whether to enforce interlock strictly. */
  enforce_interlock?: boolean;
}

/** Minimal JSON-schema shape passed from the backend (output_type enum). */
interface RemoteOutputFormSchema {
  items?: {
    properties?: {
      output_type?: {
        enum?: string[];
      };
    };
  };
}

/* ------------------------------------------------------------------ */
/*  Props                                                              */
/* ------------------------------------------------------------------ */
interface RemoteOutputFormProps {
  data: RemoteOutputFormData;
  onChange: (data: RemoteOutputFormData) => void;
  isNew: boolean;
  schema?: RemoteOutputFormSchema;
  allAreas?: AreaEntity[];
  allRemoteDevices?: RemoteDeviceEntity[];
  existingItems?: RemoteOutputFormData[];
  editingIndex?: number | null;
  onValidationChange?: (hasErrors: boolean) => void;
  attemptedSubmit?: boolean;
  interlockGroups?: string[];
  onInterlockGroupCreated?: (groupName: string) => void;
}

/* ------------------------------------------------------------------ */
/*  Component                                                          */
/* ------------------------------------------------------------------ */
const RemoteOutputForm: React.FC<RemoteOutputFormProps> = ({
  data,
  onChange,
  isNew,
  allAreas = [],
  allRemoteDevices = [],
  existingItems = [],
  editingIndex = null,
  onValidationChange,
  attemptedSubmit = false,
  interlockGroups = [],
  onInterlockGroupCreated,
}) => {
  const { t } = useTranslation();
  const [activeTab, setActiveTab] = useState<'basic' | 'advanced'>('basic');
  const [newInterlockGroup, setNewInterlockGroup] = useState('');

  /* ---------- field helpers ---------- */
  const updateField = <K extends keyof RemoteOutputFormData>(field: K, value: RemoteOutputFormData[K]) => {
    const newData = { ...data, [field]: value };

    // When enabling adjustable_duration, clear static momentary (mutual exclusion)
    if (field === 'adjustable_duration' && value) {
      delete newData.momentary_turn_on;
      delete newData.momentary_turn_off;
    }

    // When disabling adjustable_duration, clean up related fields
    if (field === 'adjustable_duration' && !value) {
      delete newData.duration_default;
      delete newData.duration_min;
      delete newData.duration_max;
      delete newData.duration_unit;
    }

    // When setting momentary_turn_on, disable adjustable_duration (mutual exclusion)
    if (field === 'momentary_turn_on' && value) {
      delete newData.adjustable_duration;
      delete newData.duration_default;
      delete newData.duration_min;
      delete newData.duration_max;
      delete newData.duration_unit;
    }

    onChange(newData);
  };

  /* ---------- validation ---------- */
  const getValidationErrors = (): string[] => {
    const errors: string[] = [];
    if (!data.device_id) errors.push(t('validation.required') + ': ' + t('remote_devices.device'));
    if (!data.output_id) errors.push(t('validation.required') + ': ' + t('remote_outputs.output_entity'));
    if (!data.command_topic && (data.topic || data.payload_on || data.payload_off || data.availability_topic)) {
      errors.push(t('validation.required') + ': ' + t('remote_outputs.command_topic'));
    }
    return errors;
  };

  const validationErrors = getValidationErrors();
  React.useEffect(() => {
    onValidationChange?.(validationErrors.length > 0);
  }, [validationErrors.length, onValidationChange]);

  /* ---------- WLED cache fetch ---------- */
  interface WledCacheSegment {
    id: number | string;
    name?: string;
    len?: number;
  }
  interface WledCacheData {
    segments?: WledCacheSegment[];
    effects?: { id: number; name: string }[];
    palettes?: { id: number; name: string }[];
  }
  const [wledCache, setWledCache] = useState<Record<string, WledCacheData>>({});

  useEffect(() => {
    // Fetch WLED cache for all WLED devices once
    const wledDevices = allRemoteDevices.filter(d => d.protocol === 'wled');
    if (wledDevices.length === 0) return;

    let cancelled = false;
    axios.get<Record<string, WledCacheData>>('/api/remote-devices/wled_info')
      .then(res => { if (!cancelled) setWledCache(res.data); })
      .catch(() => { /* WLED cache not available — segments stay empty */ });
    return () => { cancelled = true; };
  }, [allRemoteDevices]);

  /* ---------- device output lists ---------- */
  const selectedDevice = allRemoteDevices.find(d => d.id === data.device_id);
  const isWledDevice = selectedDevice?.protocol === 'wled';
  const esphomeApi = selectedDevice?.esphome_api;

  // A Zigbee bridge lists what it has live; its entities are picked from that,
  // except those another entry already drives (this one's own stays).
  const zigbeeBridges = useZigbeeBridges();
  const zigbeeTargets = selectedDevice?.protocol === 'zigbee2mqtt'
    ? outputCandidates(
      zigbeeBridges.filter((b) => b.id === selectedDevice.id),
      [...OUTPUT_KINDS, ...COVER_KINDS],
      existingItems.filter((_, i) => i !== editingIndex),
    )
    : [];
  const zigbeeOf = (kinds: string[]) => zigbeeTargets
    .filter((z) => kinds.includes(z.entity.kind))
    .map((z) => ({
      id: z.entity.key,
      name: `${z.device.friendly_name} · ${entityLabel(z.entity)}`,
      supports_brightness: !!z.entity.features?.includes('brightness'),
      supports_tilt: !!z.entity.features?.includes('tilt'),
    }));

  // A CAN slave and another controller over its API list what was read from them.
  const isLive = selectedDevice?.protocol === 'can' || selectedDevice?.protocol === 'boneio_api';
  const liveOutputs = (isLive ? getDeviceEntities(selectedDevice as Parameters<typeof getDeviceEntities>[0]) : []) as Array<{
    id: string; name?: string; type?: string; supports_brightness?: boolean;
  }>;
  const isLiveLight = (o: { type?: string }) => o.type === 'light' || o.type === 'led';

  // ESPHome / MQTT / Zigbee / live switches & lights
  const availableSwitches: Array<{ id: string; name?: string; type?: string }> =
    isWledDevice ? [] : isLive ? liveOutputs.filter((o) => !isLiveLight(o))
      : (esphomeApi?.switches || selectedDevice?.mqtt?.outputs || zigbeeOf(['switch', 'climate']));
  const availableLights: Array<{ id: string; name?: string; supports_brightness?: boolean }> =
    isWledDevice ? [] : isLive ? liveOutputs.filter(isLiveLight) : (esphomeApi?.lights || zigbeeOf(['light']));

  // ESPHome / Zigbee / live covers
  const availableCovers: Array<{ id: string; name?: string }> =
    isWledDevice ? [] : isLive ? getDeviceCovers(selectedDevice as Parameters<typeof getDeviceCovers>[0])
      : (esphomeApi?.covers || zigbeeOf(['cover']));

  // WLED segments + "main" (whole device)
  // Segments come from config YAML (wled.segments) OR from the fetched WLED cache.
  const wledConfig = selectedDevice?.wled;
  const cachedSegments = data.device_id ? wledCache[data.device_id]?.segments : undefined;
  const mergedSegments = wledConfig?.segments ?? cachedSegments ?? [];
  const wledSegments: Array<{ id: string; name: string; supports_brightness: boolean }> =
    isWledDevice
      ? [
          { id: 'main', name: t('remote_outputs.wled_main'), supports_brightness: true },
          ...mergedSegments.map((seg) => ({
            id: String(seg.id),
            name: seg.name || `${t('remote_outputs.wled_segment')} ${seg.id}${seg.len ? ` (${seg.len} LEDs)` : ''}`,
            supports_brightness: true,
          })),
        ]
      : [];

  const allAvailableOutputs = [
    ...availableSwitches.map(s => ({ ...s, _type: 'switch' as const })),
    ...availableLights.map(l => ({ ...l, _type: 'light' as const })),
    ...availableCovers.map(c => ({ ...c, _type: 'cover' as const })),
    ...wledSegments.map(w => ({ ...w, _type: 'light' as const })),
  ];

  const isValve = (output?: object) => !!output && 'type' in output && output.type === 'valve';
  const isCoverType = data.output_type === 'cover';
  const isController = selectedDevice?.protocol === 'boneio_api';
  const listNote = listNoteKey(selectedDevice, allAvailableOutputs);
  const isMissing = missingThere(selectedDevice, allAvailableOutputs, data.output_id);

  /* ---------- selected output capabilities ---------- */
  // A cover and an output of one device may share an id, so covers are their own options.
  const optionValue = (id: string, cover: boolean) => (cover ? `cover:${id}` : id);
  const selectedOutput = allAvailableOutputs.find(o => o.id === data.output_id && (o._type === 'cover') === isCoverType)
    ?? allAvailableOutputs.find(o => o.id === data.output_id);
  // A cover entity can only be a cover, and only a cover entity can be one.
  const isCoverEntity = selectedOutput?._type === 'cover';
  const isLightEntity = selectedOutput?._type === 'light';
  const selectedLight = isLightEntity
    ? [...availableLights, ...wledSegments].find(l => l.id === data.output_id)
    : null;
  const supportsBrightness = !!selectedLight?.supports_brightness;
  // Lights with brightness cannot be degraded to plain switch
  const outputTypeLocked = (isLightEntity && supportsBrightness) || isWledDevice;

  /* ---------- devices with outputs ---------- */
  const devicesWithOutputs = allRemoteDevices.filter((d) => remoteDeviceHasOutputs(d) || d.id === data.device_id);
  // A device with topics of its own lists nothing to pick from: its output and topics are typed in.
  const typesTopics = !!data.command_topic || (!!selectedDevice && hasOwnTopics(selectedDevice));

  return (
    <div className="space-y-4">
      {/* Validation errors */}
      {attemptedSubmit && validationErrors.length > 0 && (
        <NoticeCallout
          variant="error"
          className="sticky top-0 z-10 bg-base-100"
          message={
            <ul className="list-disc list-inside">
              {validationErrors.map((e, i) => <li key={i}>{e}</li>)}
            </ul>
          }
        />
      )}

      <TabsBox
        name="remote_output_tabs"
        activeTab={activeTab}
        onTabChange={(tabId) => setActiveTab(tabId as 'basic' | 'advanced')}
        tabs={[
          {
            id: 'basic',
            label: t('settings.basic_settings'),
            content: (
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
                      placeholder={t('remote_outputs.name_placeholder')}
                      value={data.name || ''}
                      onChange={(e) => updateField('name', e.target.value)}
                    />
                    <label className="label">
                      <span className="label-text-alt">{t('common.optional')}</span>
                    </label>
                  </div>

                  {/* Custom Output ID */}
                  <div className="form-control">
                    <label className="label">
                      <span className="label-text font-medium">{t('remote_outputs.custom_output_id')}</span>
                    </label>
                    <input
                      type="text"
                      className="input w-full"
                      placeholder={t('remote_outputs.custom_output_id_placeholder')}
                      value={data.id || ''}
                      onChange={(e) => updateField('id', sanitizeId(e.target.value))}
                    />
                    <label className="label">
                      <span className="label-text-alt">{t('remote_outputs.custom_output_id_hint')}</span>
                    </label>
                  </div>

                  {/* Remote Device (device_id) — only devices with switches/lights */}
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
                        const next = { ...data, device_id: deviceId, output_id: '', remote_source: protocol };
                        // Topics are those of the device before.
                        TOPIC_FIELDS.forEach((field) => delete next[field]);
                        onChange(next);
                      }}
                    >
                      <SelectTrigger className="w-full">
                        <SelectValue placeholder={t('remote_devices.select_device')} />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="_none_">{t('remote_devices.select_device')}</SelectItem>
                        {devicesWithOutputs.map((device) => {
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

                  {/* Output Entity (output_id) — dropdown from selected device's switches/lights */}
                  <div className="form-control">
                    <label className="label">
                      <span className="label-text font-medium">{t('remote_outputs.output_entity')}</span>
                    </label>
                    {typesTopics ? (
                      <input
                        type="text"
                        aria-label={t('remote_outputs.output_entity')}
                        className="input w-full font-mono"
                        placeholder="out1"
                        value={data.output_id || ''}
                        onChange={(e) => updateField('output_id', e.target.value)}
                        spellCheck={false}
                      />
                    ) : (
                      <Select
                        value={data.output_id ? optionValue(data.output_id, selectedOutput?._type === 'cover') : '_none_'}
                        onValueChange={(v) => {
                          // Auto-detect output type from source
                          const found = allAvailableOutputs.find(o => optionValue(o.id, o._type === 'cover') === v);
                          const outputId = v === '_none_' ? '' : found?.id ?? v;
                          const autoType = found?._type === 'cover'
                            ? 'cover'
                            : found?._type === 'light'
                              ? 'light'
                              // Another controller over its API says what each of its outputs is; over
                              // MQTT or CAN a valve it reports makes a new entry one, and no other changes.
                              : found && (isController || (isNew && (isValve(found) || isValve(selectedOutput))))
                                ? (isValve(found) ? 'valve' : 'switch')
                              : data.output_type && data.output_type !== 'cover'
                                ? data.output_type
                                : 'switch';
                          onChange({
                            ...data,
                            output_id: outputId,
                            output_type: autoType,
                            ...(isController && { name: nameAfterPick(data.name, selectedOutput, found) }),
                          });
                        }}
                        disabled={!data.device_id}
                      >
                        <SelectTrigger className="w-full">
                          <SelectValue placeholder={
                            data.device_id
                              ? t('remote_outputs.select_output')
                              : t('remote_devices.select_device')
                          } />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="_none_">{t('remote_outputs.select_output')}</SelectItem>
                          {/* The saved one stays, whatever the other controller says now. */}
                          {isController && data.output_id && !selectedOutput && (
                            <SelectItem value={data.output_id}>
                              {isMissing ? t('remote_devices.item_missing', { id: data.output_id }) : data.output_id}
                            </SelectItem>
                          )}
                          {availableSwitches.length > 0 && (
                            <>
                              <SelectItem value="_header_switches" disabled>
                                ⚡ {t('remote_outputs.switches_header')}
                              </SelectItem>
                              {availableSwitches.map((sw) => (
                                <SelectItem key={`sw_${sw.id}`} value={sw.id}>
                                  🔌 {sw.name ? `${sw.name} (${sw.id})` : sw.id}
                                </SelectItem>
                              ))}
                            </>
                          )}
                          {availableLights.length > 0 && (
                            <>
                              <SelectItem value="_header_lights" disabled>
                                💡 {t('remote_outputs.lights_header')}
                              </SelectItem>
                              {availableLights.map((li) => (
                                <SelectItem key={`li_${li.id}`} value={li.id}>
                                  💡 {li.name ? `${li.name} (${li.id})` : li.id}
                                </SelectItem>
                              ))}
                            </>
                          )}
                          {availableCovers.length > 0 && (
                            <>
                              <SelectItem value="_header_covers" disabled>
                                🪟 {t('outputs.categories.covers')}
                              </SelectItem>
                              {availableCovers.map((cv) => (
                                <SelectItem key={`cv_${cv.id}`} value={optionValue(cv.id, true)}>
                                  🪟 {cv.name ? `${cv.name} (${cv.id})` : cv.id} · {coverTypeBadge(t, coverSupportsTilt(cv)).badge}
                                </SelectItem>
                              ))}
                            </>
                          )}
                          {wledSegments.length > 0 && (
                            <>
                              <SelectItem value="_header_wled" disabled>
                                🌈 {t('remote_outputs.wled_segments_header')}
                              </SelectItem>
                              {wledSegments.map((seg) => (
                                <SelectItem key={`wled_${seg.id}`} value={seg.id}>
                                  {seg.id === 'main' ? '🎨' : '🌈'} {seg.name}
                                </SelectItem>
                              ))}
                            </>
                          )}
                        </SelectContent>
                      </Select>
                    )}
                    {(listNote || isMissing) && (
                      <NoticeCallout
                        variant={isMissing ? 'warning' : 'info'}
                        className="mt-2"
                        message={
                          <>
                            {isMissing && <p>{t('remote_devices.item_missing_note', { id: data.output_id! })}</p>}
                            {listNote && <p>{t(listNote)}</p>}
                          </>
                        }
                      />
                    )}
                    {attemptedSubmit && !data.output_id && (
                      <label className="label">
                        <span className="label-text-alt text-error">{t('validation.required')}</span>
                      </label>
                    )}
                  </div>

                  {typesTopics && (
                    <div className="md:col-span-2 grid grid-cols-1 md:grid-cols-2 gap-4">
                      {TOPIC_FIELDS.map((field) => (
                        <div key={field} className={`form-control ${field === 'availability_topic' ? 'md:col-span-2' : ''}`}>
                          <label className="label" htmlFor={`remote-output-${field}`}>
                            <span className="label-text font-medium">{t(`remote_outputs.${field}`)}</span>
                          </label>
                          <input
                            id={`remote-output-${field}`}
                            type="text"
                            className="input w-full font-mono"
                            placeholder={TOPIC_EXAMPLES[field]}
                            value={data[field] ?? ''}
                            onChange={(e) => updateField(field, e.target.value || undefined)}
                            spellCheck={false}
                          />
                          <label className="label">
                            <span className="label-text-alt">{t(`remote_outputs.${field}_hint`)}</span>
                          </label>
                        </div>
                      ))}
                    </div>
                  )}

                  {/* Output Type */}
                  <div className="form-control">
                    <label className="label">
                      <span className="label-text font-medium">{t('remote_outputs.output_type')}</span>
                    </label>
                    <Select
                      value={data.output_type || 'switch'}
                      onValueChange={(v) => updateField('output_type', v as RemoteOutputType)}
                    >
                      <SelectTrigger className="w-full">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="switch" disabled={outputTypeLocked || isCoverEntity}>{t('outputs.categories.switches')}</SelectItem>
                        <SelectItem value="light" disabled={isCoverEntity}>{t('outputs.categories.lights')}</SelectItem>
                        <SelectItem value="valve" disabled={outputTypeLocked || isCoverEntity}>{t('outputs.categories.valves')}</SelectItem>
                        <SelectItem value="cover" disabled={!!selectedOutput && !isCoverEntity}>{t('covers.title')}</SelectItem>
                      </SelectContent>
                    </Select>
                    <label className="label">
                      <span className="label-text-alt">
                        {outputTypeLocked
                          ? t('remote_outputs.output_type_locked_hint')
                          : t('remote_outputs.output_type_hint')}
                      </span>
                    </label>
                  </div>

                  {/* On Disconnect */}
                  <div className="form-control">
                    <label className="label">
                      <span className="label-text font-medium">{t('remote_outputs.on_disconnect')}</span>
                    </label>
                    <Select
                      value={data.on_disconnect || 'ignore'}
                      onValueChange={(v) => updateField('on_disconnect', v as RemoteOutputFormData['on_disconnect'])}
                    >
                      <SelectTrigger className="w-full">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="ignore">{t('remote_outputs.on_disconnect_ignore')}</SelectItem>
                        <SelectItem value="turn_off">{t('remote_outputs.on_disconnect_turn_off')}</SelectItem>
                      </SelectContent>
                    </Select>
                    <label className="label">
                      <span className="label-text-alt">{t('remote_outputs.on_disconnect_hint')}</span>
                    </label>
                  </div>

                  {/* Area */}
                  <AreaSelect
                    value={data.area}
                    onChange={(v) => updateField('area', v)}
                    areas={allAreas}
                  />
                </div>

                {/* ---- Options ---- */}
                <div className="divider">{t('settings.options')}</div>

                <SettingsToggleGroup
                  items={[
                    {
                      key: 'show_in_ha',
                      label: t('inputs.forward_to_ha'),
                      description: t('remote_outputs.forward_to_ha_hint'),
                      checked: data.show_in_ha === true,
                      onChange: (checked) => updateField('show_in_ha', checked),
                    },
                  ]}
                />
              </div>
            ),
          },
          ...(!isCoverType ? [{
            id: 'advanced',
            label: t('settings.advanced_settings'),
            content: (
              <div className="space-y-4">
                {/* --- Momentary Turn On/Off --- */}
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  {/* Momentary Turn On */}
                  <SimpleTimePeriodInput
                    value={data.momentary_turn_on || ''}
                    onChange={(value: string) => {
                      const isZero = /^0+(ms|s|sec|min|h|hours?)?$/i.test(value.trim());
                      updateField('momentary_turn_on', isZero ? undefined : (value || undefined));
                    }}
                    label={t('outputs.momentary_turn_on')}
                    required={false}
                    minimum={0}
                  />

                  {/* Momentary Turn Off */}
                  <SimpleTimePeriodInput
                    value={data.momentary_turn_off || ''}
                    onChange={(value: string) => {
                      const isZero = /^0+(ms|s|sec|min|h|hours?)?$/i.test(value.trim());
                      updateField('momentary_turn_off', isZero ? undefined : (value || undefined));
                    }}
                    label={t('outputs.momentary_turn_off')}
                    required={false}
                    minimum={0}
                  />
                </div>

                {isController && (data.momentary_turn_on || data.momentary_turn_off) && (
                  <NoticeCallout variant="warning" message={t('remote_outputs.momentary_api_hint')} />
                )}

                <NoticeCallout
                  variant="info"
                  title={t('outputs.momentary_actions_title')}
                  message={
                    <>
                      <p>{t('outputs.momentary_actions_desc1')}</p>
                      <p>{t('outputs.momentary_actions_desc2')}</p>
                      <p>{t('outputs.momentary_actions_desc3')}</p>
                    </>
                  }
                />

                {/* --- Adjustable Duration --- */}
                <div className="divider">{t('outputs.divider_adjustable_duration')}</div>

                  <div className="space-y-2">
                    <SettingsToggleGroup
                      items={[
                        {
                          key: 'adjustable_duration',
                          label: t('outputs.adjustable_duration_label'),
                          description: t('outputs.adjustable_duration_desc'),
                          checked: data.adjustable_duration === true,
                          onChange: () => updateField('adjustable_duration', !data.adjustable_duration),
                          disabled: !!data.momentary_turn_on,
                        },
                      ]}
                    />
                    {data.momentary_turn_on && (
                      <p className="text-xs text-warning px-1">
                        {t('outputs.adjustable_duration_conflict')}
                      </p>
                    )}
                  </div>


                  {data.adjustable_duration && (
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4 pl-2 border-l-2 border-primary/30">
                      {/* Duration Default */}
                      <SimpleTimePeriodInput
                        value={data.duration_default || '60s'}
                        onChange={(value: string) => updateField('duration_default', value || undefined)}
                        label={t('outputs.duration_default')}
                        required={false}
                        minimum={1000}
                        allowedUnits={['s', 'min', 'h']}
                        unitlessNumberUnit="s"
                      />

                      {/* Duration Min */}
                      <SimpleTimePeriodInput
                        value={data.duration_min || '1s'}
                        onChange={(value: string) => updateField('duration_min', value || undefined)}
                        label={t('outputs.duration_min')}
                        required={false}
                        minimum={1000}
                        allowedUnits={['s', 'min', 'h']}
                        unitlessNumberUnit="s"
                      />

                      {/* Duration Max */}
                      <SimpleTimePeriodInput
                        value={data.duration_max || '1h'}
                        onChange={(value: string) => updateField('duration_max', value || undefined)}
                        label={t('outputs.duration_max')}
                        required={false}
                        minimum={1000}
                        allowedUnits={['s', 'min', 'h']}
                        unitlessNumberUnit="s"
                      />

                      {/* Duration Unit for HA */}
                      <div className="form-control">
                        <label className="label">
                          <span className="label-text font-medium">{t('outputs.duration_unit')}</span>
                        </label>
                        <select
                          className="select select-bordered w-full min-h-12"
                          value={data.duration_unit || 's'}
                          onChange={(e) => updateField('duration_unit', e.target.value as RemoteOutputFormData['duration_unit'])}
                        >
                          <option value="s">{t('outputs.duration_unit_seconds')}</option>
                          <option value="min">{t('outputs.duration_unit_minutes')}</option>
                        </select>
                        <label className="label">
                          <span className="label-text-alt text-base-content/70">{t('outputs.duration_unit_hint')}</span>
                        </label>
                      </div>
                    </div>
                  )}

                <NoticeCallout
                  variant="info"
                  title={t('outputs.adjustable_duration_info_title')}
                  message={
                    <>
                      <p>{t('outputs.adjustable_duration_info_desc1')}</p>
                      <p>{t('outputs.adjustable_duration_info_desc2')}</p>
                    </>
                  }
                />

                {/* --- Interlock --- */}
                <div className="divider">{t('outputs.divider_interlock')}</div>

                {/* Normalize interlock_group: schema default is [], could be string or array */}
                {(() => {
                  const rawGroup = data.interlock_group;
                  const interlockValue: string | undefined =
                    Array.isArray(rawGroup)
                      ? (rawGroup.length > 0 ? rawGroup[0] : undefined)
                      : (rawGroup || undefined);

                  return (
                    <>
                <div className="grid grid-cols-1 gap-4">
                  {/* Current Interlock Group */}
                  <div className="form-control">
                    <label className="label">
                      <span className="label-text font-medium">{t('outputs.interlock_group_label')}</span>
                    </label>
                    <Select
                      value={interlockValue || '_none_'}
                      onValueChange={(value) => updateField('interlock_group', value === '_none_' ? undefined : value)}
                    >
                      <SelectTrigger className="w-full">
                        <SelectValue placeholder={t('outputs.interlock_group_placeholder')} />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="_none_">{t('outputs.interlock_group_none')}</SelectItem>
                        {interlockGroups.map((group) => (
                          <SelectItem key={group} value={group}>
                            {group}
                          </SelectItem>
                        ))}
                        {/* Show current value if it's not in the list (new group) */}
                        {interlockValue && !interlockGroups.includes(interlockValue) && (
                          <SelectItem value={interlockValue}>
                            {interlockValue} ({t('outputs.interlock_group_new')})
                          </SelectItem>
                        )}
                      </SelectContent>
                    </Select>
                    <label className="label">
                      <span className="label-text-alt whitespace-normal wrap-break-word">
                        {t('remote_outputs.interlock_hint')}
                      </span>
                    </label>
                  </div>

                  {/* Add New Interlock Group */}
                  <div className="form-control">
                    <label className="label">
                      <span className="label-text font-medium">{t('outputs.create_new_group')}</span>
                    </label>
                    <div className="flex gap-2">
                      <input
                        type="text"
                        className="input flex-1"
                        placeholder={t('outputs.enter_group_name')}
                        value={newInterlockGroup}
                        onChange={(e) => setNewInterlockGroup(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' && newInterlockGroup.trim()) {
                            const groupName = newInterlockGroup.trim();
                            updateField('interlock_group', groupName);
                            onInterlockGroupCreated?.(groupName);
                            setNewInterlockGroup('');
                          }
                        }}
                      />
                      <button
                        type="button"
                        className="btn btn-primary"
                        disabled={!newInterlockGroup.trim()}
                        onClick={() => {
                          if (newInterlockGroup.trim()) {
                            const groupName = newInterlockGroup.trim();
                            updateField('interlock_group', groupName);
                            onInterlockGroupCreated?.(groupName);
                            setNewInterlockGroup('');
                          }
                        }}
                      >
                        {t('outputs.add_button')}
                      </button>
                    </div>
                    <label className="label">
                      <span className="label-text-alt whitespace-normal wrap-break-word">
                        {t('outputs.create_group_hint')}
                      </span>
                    </label>
                  </div>
                </div>

                {/* Enforce Interlock — visible when interlock_group is set */}
                {interlockValue && (
                  <SettingsToggleGroup
                    items={[
                      {
                        key: 'enforce_interlock',
                        label: t('remote_outputs.enforce_interlock'),
                        description: t('remote_outputs.enforce_interlock_hint'),
                        checked: data.enforce_interlock === true,
                        onChange: (checked) => updateField('enforce_interlock', checked),
                      },
                    ]}
                  />
                )}

                <NoticeCallout
                  variant="info"
                  title={t('outputs.software_interlock_title')}
                  message={
                    <>
                      <p>{t('remote_outputs.interlock_shared_desc')}</p>
                    </>
                  }
                />
                    </>
                  );
                })()}
              </div>
            ),
          }] : []),
        ]}
      />
    </div>
  );
};

export default RemoteOutputForm;

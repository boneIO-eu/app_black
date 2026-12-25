import { NoticeCallout } from './ui';
import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import SimpleTimePeriodInput from './widgets/SimpleTimePeriodInput';
import AreaSelect from './widgets/AreaSelect';
import PinAvailabilityHint from './widgets/PinAvailabilityHint';
import SettingsToggleGroup from './widgets/SettingsToggleGroup';
import { sanitizeId } from './helpers/idValidation';
import { boardOutputs } from './helpers/boardOutputs';
import { normalizeCover } from './helpers/coverUtils';
import { useTranslation } from '@/hooks/useTranslation';
import { TabsBox } from '@/components/ui/tabs-box';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';

import type { AreaOption } from './widgets/AreaSelect';
import type { JsonSchema } from '@/types/jsonSchema';
import type { OutputEntity } from '@/types/config';
import { outputTypeBadge } from './helpers/outputPicker';

interface CoverEntity {
  id?: string;
  name?: string;
  pin?: string;
  open_relay?: string;
  close_relay?: string;
}

/** One `output` list item as edited here (other keys pass through untouched). */
interface OutputFormData extends OutputEntity {
  [key: string]: unknown;
  interlock_group?: string;
  adjustable_duration?: boolean;
  duration_default?: string;
  duration_min?: string;
  duration_max?: string;
  duration_unit?: string;
}

/** Per-field UI hints; only `ui:description` is read here. */
type OutputUiSchema = Record<string, { 'ui:description'?: string } | undefined>;

interface OutputFormProps {
  data: OutputFormData;
  onChange: (data: OutputFormData) => void;
  onSave: () => void;
  onCancel: () => void;
  isNew: boolean;
  schema?: JsonSchema;
  uiSchema?: OutputUiSchema;
  deviceType?: string;
  allOutputs?: OutputEntity[];
  editingIndex?: number | null;
  allAreas?: AreaOption[];
  interlockGroups?: string[];
  onInterlockGroupCreated?: (groupName: string) => void;
  allCovers?: CoverEntity[];
  /** The mcp23017 section: expanders an output can sit on. */
  expanders?: { id?: string }[];
}

/** Where an output's relay is: a board output, an MCP pin, or set up in YAML. */
type Source = 'board' | 'mcp' | 'yaml';

/** Keys that wire an output to a chip directly, cleared when it moves to a board output. */
const CHIP_KEYS = ['kind', 'mcp_id', 'pcf_id', 'pca_id', 'pin'] as const;

const MCP_PINS = Array.from({ length: 16 }, (_, i) => i);

/** Closes the output and opens the cover's form; not while the output has edits that would be lost. */
const OpenCoverButton: React.FC<{ coverId: string; unsaved: boolean; onOpen: () => void }> = ({ coverId, unsaved, onOpen }) => {
  const { t } = useTranslation();
  const navigate = useNavigate();
  return (
    <button
      type="button"
      className="btn btn-outline btn-sm"
      disabled={unsaved}
      title={unsaved ? t('outputs.open_cover_unsaved') : undefined}
      onClick={() => {
        onOpen();
        navigate(`/settings/cover?edit=${encodeURIComponent(coverId)}`);
      }}
    >
      {t('outputs.open_cover')}
    </button>
  );
};

const OutputForm: React.FC<OutputFormProps> = ({ 
  data, 
  onChange, 
  onCancel,
  schema,
  uiSchema,
  deviceType,
  allOutputs = [],
  allAreas = [],
  editingIndex,
  interlockGroups = [],
  onInterlockGroupCreated,
  allCovers = [],
  expanders = []
}) => {
  const { t } = useTranslation();
  const [activeTab, setActiveTab] = useState<'basic' | 'advanced'>('basic');
  const [newInterlockGroup, setNewInterlockGroup] = useState('');

  // The cover this output drives, by the id it is stored under: one being
  // typed must not lock the form.
  const stored = typeof editingIndex === 'number' ? allOutputs[editingIndex] : undefined;
  const storedId = (stored?.id || stored?.boneio_output)?.toLowerCase();
  const usedInCover = (storedId && allCovers.find((cover) =>
    [cover.open_relay, cover.close_relay].some((relay) => relay?.toLowerCase() === storedId))) || null;
  const isUsedInCover = usedInCover !== null;

  const allBoneioOutputs = boardOutputs(deviceType);
  
  // Filter out already used outputs (except current one)
  const usedOutputs = allOutputs
    .filter((output, index) => {
      // Skip current item being edited
      if (editingIndex !== null && index === editingIndex) {
        return false;
      }
      // For new items, just filter out any used outputs
      return output.boneio_output && output !== data;
    })
    .map(output => output.boneio_output);
  
  const availableOutputs = allBoneioOutputs.filter(output => !usedOutputs.includes(output));
  
  // If editing existing item, always include current output in options (even if it would be filtered)
  const currentOutput = data.boneio_output;
  const boneioOutputOptions = currentOutput
    ? [...new Set([currentOutput, ...availableOutputs])].sort()
    : availableOutputs;

  // A new output starts on the board when the board has outputs to give.
  const [chosenSource, setChosenSource] = useState<Source>(allBoneioOutputs.length > 0 ? 'board' : 'mcp');
  // boneio_output first: the loaded config carries the board's kind/pin on those too.
  const source: Source = data.boneio_output
    ? 'board'
    : data.kind === 'mcp' ? 'mcp' : data.kind ? 'yaml' : chosenSource;

  const expanderIds = [...new Set([
    ...expanders.map(e => e.id).filter((id): id is string => !!id),
    ...(data.mcp_id ? [data.mcp_id] : []),
  ])];
  // Any other output on this expander holds its pin, board-mapped ones included.
  const takenPins = new Set(
    allOutputs
      .filter((o, i) => !(editingIndex !== null && i === editingIndex) && o !== data)
      .filter(o => o.kind === 'mcp' && o.mcp_id === data.mcp_id && o.pin !== undefined && o.pin !== null)
      .map(o => Number(o.pin)),
  );
  const freePins = MCP_PINS.filter(p => !takenPins.has(p) || Number(data.pin) === p);

  const changeSource = (next: Source) => {
    setChosenSource(next);
    const newData = { ...data };
    if (next === 'board') {
      // A stale kind/pin would win over the board mapping and drive the wrong relay.
      CHIP_KEYS.forEach(k => delete newData[k]);
    } else {
      // A stale boneio_output fails to load if the board has no such output.
      delete newData.boneio_output;
      delete newData.pcf_id;
      delete newData.pca_id;
      newData.kind = 'mcp';
      // A board output carries its mapped mcp_id/pin; those are not this output's.
      if (source !== 'mcp') {
        delete newData.mcp_id;
        delete newData.pin;
      }
    }
    onChange(newData);
  };

  const chipLabel = () => {
    const chip = data.mcp_id || data.pcf_id || data.pca_id;
    return [data.kind, chip, data.pin !== undefined ? `pin ${data.pin}` : undefined].filter(Boolean).join(' ');
  };

  const outputTypeOptions = (schema?.items?.properties?.output_type?.enum as string[] | undefined) || [];

  const updateField = (field: string, value: unknown) => {
    const newData = { ...data, [field]: value };
    
    // When changing to cover type, clear incompatible fields
    if (field === 'output_type' && value === 'cover') {
      delete newData.momentary_turn_on;
      delete newData.momentary_turn_off;
      delete newData.interlock_group;
      delete newData.area;
      delete newData.restore_state;
      delete newData.adjustable_duration;
      delete newData.duration_default;
      delete newData.duration_min;
      delete newData.duration_max;
      delete newData.duration_unit;
    }
    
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

  const toggleRestoreState = () => {
    updateField('restore_state', !data.restore_state);
  };


  const getFieldDescription = (fieldName: string) => {
    return uiSchema?.[fieldName]?.['ui:description'] || '';
  };

  const hardwareFields = source === 'yaml' ? (
    <div className="form-control md:col-span-2">
      <NoticeCallout variant="info" message={t('outputs.yaml_only_source', { source: chipLabel() })} />
    </div>
  ) : (
    <>
      <div className="form-control">
        <label className="label">
          <span className="label-text font-medium">{t('outputs.source')}</span>
        </label>
        <Select value={source} onValueChange={(v) => changeSource(v as Source)} disabled={isUsedInCover}>
          <SelectTrigger className={`w-full ${isUsedInCover ? 'opacity-50 cursor-not-allowed' : ''}`}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {(allBoneioOutputs.length > 0 || source === 'board') && (
              <SelectItem value="board">{t('outputs.source_board')}</SelectItem>
            )}
            <SelectItem value="mcp">{t('outputs.source_mcp')}</SelectItem>
          </SelectContent>
        </Select>
        {allBoneioOutputs.length === 0 && !deviceType && (
          <label className="label">
            <span className="label-text-alt whitespace-normal wrap-break-word">{t('outputs.no_device_type')}</span>
          </label>
        )}
      </div>

      {source === 'board' ? (
        <div className="form-control">
          <label className="label">
            <span className="label-text font-medium">{t('outputs.boneio_output')}</span>
          </label>
          <Select
            value={data.boneio_output || ''}
            onValueChange={(value) => updateField('boneio_output', value)}
            disabled={isUsedInCover}
          >
            <SelectTrigger className={`w-full uppercase ${!data.boneio_output && boneioOutputOptions.length === 0 ? 'border-warning' : ''} ${isUsedInCover ? 'opacity-50 cursor-not-allowed' : ''}`}>
              <SelectValue placeholder={t('outputs.select_output')} />
            </SelectTrigger>
            <SelectContent>
              {boneioOutputOptions.map((output: string) => (
                <SelectItem key={output} value={output}>
                  {output}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <label className="label">
            <span className="label-text-alt whitespace-normal wrap-break-word">{getFieldDescription('boneio_output')}</span>
          </label>
          <PinAvailabilityHint
            available={availableOutputs}
            total={allBoneioOutputs.length}
            current={data.boneio_output}
            allUsedMessage={t('outputs.all_outputs_used')}
          />
        </div>
      ) : (
        <div className="form-control">
          <label className="label">
            <span className="label-text font-medium">{t('outputs.expander')} / {t('outputs.expander_pin')}</span>
          </label>
          <div className="grid grid-cols-2 gap-2">
            <Select
              value={data.mcp_id || ''}
              onValueChange={(value) => onChange({ ...data, kind: 'mcp', mcp_id: value, pin: undefined })}
              disabled={isUsedInCover || expanderIds.length === 0}
            >
              <SelectTrigger className={`w-full ${!data.mcp_id ? 'border-warning' : ''}`}>
                <SelectValue placeholder={t('outputs.select_expander')} />
              </SelectTrigger>
              <SelectContent>
                {expanderIds.map(id => (
                  <SelectItem key={id} value={id}>{id}</SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Select
              value={data.pin !== undefined && data.pin !== null ? String(data.pin) : ''}
              onValueChange={(value) => updateField('pin', Number(value))}
              disabled={isUsedInCover || !data.mcp_id}
            >
              <SelectTrigger className={`w-full ${data.mcp_id && (data.pin === undefined || data.pin === null) ? 'border-warning' : ''}`}>
                <SelectValue placeholder={t('outputs.select_pin')} />
              </SelectTrigger>
              <SelectContent>
                {freePins.map(p => (
                  <SelectItem key={p} value={String(p)}>{p}</SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <label className="label">
            <span className="label-text-alt whitespace-normal wrap-break-word">
              {expanderIds.length === 0
                ? t('outputs.no_expanders')
                : data.mcp_id && freePins.length === 0
                  ? t('outputs.all_pins_used')
                  : t('outputs.expander_fields_required')}
            </span>
          </label>
        </div>
      )}
    </>
  );

  return (
    <div className="space-y-4">
      {/* Warning alert when output is used in a cover */}
      {usedInCover && (
        <NoticeCallout
          variant="warning"
          title={t('outputs.used_in_cover_title')}
          message={
            <>
              {t('outputs.used_in_cover_message')}{' '}
              <strong>{usedInCover.name || usedInCover.id || usedInCover.pin || usedInCover.open_relay || 'unknown'}</strong>
            </>
          }
          action={
            <OpenCoverButton
              coverId={normalizeCover(usedInCover).id}
              unsaved={JSON.stringify(data) !== JSON.stringify(stored)}
              onOpen={onCancel}
            />
          }
        />
      )}

      {/* Tabs - show only basic for cover type, both for others */}
      {data.output_type === 'cover' ? (
        // Cover type - only basic settings, no tabs needed
        <div className="space-y-4">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {hardwareFields}

            {/* Output Type */}
            <div className="form-control">
              <label className="label">
                <span className="label-text font-medium">{t('outputs.output_type')}</span>
              </label>
              <Select
                value={data.output_type || 'none'}
                onValueChange={(value) => updateField('output_type', value)}
                disabled={isUsedInCover}
              >
                <SelectTrigger className={`w-full ${isUsedInCover ? 'opacity-50 cursor-not-allowed' : ''}`}>
                  <SelectValue placeholder={t('outputs.select_type')} />
                </SelectTrigger>
                <SelectContent>
                  {outputTypeOptions.map((type: string) => (
                    <SelectItem key={type} value={type}>
                      {outputTypeBadge(t, type)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <label className="label">
                <span className="label-text-alt whitespace-normal wrap-break-word">{getFieldDescription('output_type')}</span>
              </label>
            </div>

            {/* Display Name */}
            <div className="form-control">
              <label className="label">
                <span className="label-text font-medium">{t('outputs.display_name')}</span>
              </label>
              <input
                type="text"
                className="input input-bordered w-full"
                placeholder={t('sensors.output_name_placeholder')}
                value={data.name || ''}
                onChange={(e) => updateField('name', e.target.value)}
              />
              <label className="label">
                <span className="label-text-alt whitespace-normal wrap-break-word">{t('common.optional')}</span>
              </label>
            </div>

            {/* Custom ID (optional override) */}
            <div className="form-control">
              <label className="label">
                <span className="label-text font-medium">{t('outputs.custom_id')}</span>
              </label>
              <input
                type="text"
                className={`input input-bordered w-full ${isUsedInCover ? 'opacity-50 cursor-not-allowed' : ''}`}
                placeholder={data.boneio_output || t('sensors.id_hint')}
                value={data.id || ''}
                onChange={(e) => updateField('id', sanitizeId(e.target.value))}
                disabled={isUsedInCover}
              />
              <label className="label">
                <span className="label-text-alt whitespace-normal wrap-break-word">{t('outputs.auto_sanitized')}</span>
              </label>
            </div>
          </div>
        </div>
      ) : (
        // Non-cover type - show tabs
        <TabsBox
          name="output_tabs"
          activeTab={activeTab}
          onTabChange={(tabId) => setActiveTab(tabId as 'basic' | 'advanced')}
          tabs={[
            {
              id: 'basic',
              label: t('settings.basic_settings'),
              content: (
                <div className="space-y-4">
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    {hardwareFields}

            {/* Output Type */}
                    <div className="form-control">
                      <label className="label">
                        <span className="label-text font-medium">{t('outputs.output_type')}</span>
                      </label>
                      <Select
                        value={data.output_type || 'none'}
                        onValueChange={(value) => updateField('output_type', value)}
                        disabled={isUsedInCover}
                      >
                        <SelectTrigger className={`w-full ${isUsedInCover ? 'opacity-50 cursor-not-allowed' : ''}`}>
                          <SelectValue placeholder={t('outputs.select_type')} />
                        </SelectTrigger>
                        <SelectContent>
                          {outputTypeOptions.map((type: string) => (
                            <SelectItem key={type} value={type}>
                              {outputTypeBadge(t, type)}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                      <label className="label">
                        <span className="label-text-alt whitespace-normal wrap-break-word">{getFieldDescription('output_type')}</span>
                      </label>
                    </div>

                    {/* Display Name */}
                    <div className="form-control">
                      <label className="label">
                        <span className="label-text font-medium">{t('outputs.display_name')}</span>
                      </label>
                      <input
                        type="text"
                        className="input input-bordered w-full"
                        placeholder={t('sensors.output_name_placeholder')}
                        value={data.name || ''}
                        onChange={(e) => updateField('name', e.target.value)}
                      />
                      <label className="label">
                        <span className="label-text-alt whitespace-normal wrap-break-word">{t('common.optional')}</span>
                      </label>
                    </div>

                    {/* Custom ID (optional override) */}
                    <div className="form-control">
                      <label className="label">
                        <span className="label-text font-medium">{t('outputs.custom_id')}</span>
                      </label>
                      <input
                        type="text"
                        className={`input input-bordered w-full ${isUsedInCover ? 'opacity-50 cursor-not-allowed' : ''}`}
                        placeholder={data.boneio_output || t('sensors.id_hint')}
                        value={data.id || ''}
                        onChange={(e) => updateField('id', sanitizeId(e.target.value))}
                        disabled={isUsedInCover}
                      />
                      <label className="label">
                        <span className="label-text-alt whitespace-normal wrap-break-word">{t('outputs.auto_sanitized')}</span>
                      </label>
                    </div>

                    {/* Area / Room */}
                    <AreaSelect
                      value={data.area}
                      onChange={(v) => updateField('area', v)}
                      areas={allAreas}
                    />
                  </div>

                  {/* Restore State */}
                  <div className="divider">{t('outputs.divider_options')}</div>

                  <SettingsToggleGroup
                    items={[
                      {
                        key: 'restore_state',
                        label: t('outputs.restore_state'),
                        description: getFieldDescription('restore_state'),
                        checked: data.restore_state === true,
                        onChange: () => toggleRestoreState(),
                      },
                    ]}
                  />
                </div>
              ),
            },
            {
              id: 'advanced',
              label: t('settings.advanced_settings'),
              content: (
                <div className="space-y-4">
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    {/* Momentary Turn On */}
                    <SimpleTimePeriodInput
                      value={data.momentary_turn_on || ''}
                      onChange={(value: string) => {
                        // Treat zero values ("0s", "0ms", etc.) as clearing the field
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

                  {/* Adjustable Duration */}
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
                          onChange={(e) => updateField('duration_unit', e.target.value)}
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

                  <div className="divider">{t('outputs.divider_interlock')}</div>

                  <div className="grid grid-cols-1 gap-4">
                    {/* Current Interlock Group */}
                    <div className="form-control">
                      <label className="label">
                        <span className="label-text font-medium">{t('outputs.interlock_group_label')}</span>
                      </label>
                      <Select
                        value={data.interlock_group || '_none_'}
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
                          {data.interlock_group && !interlockGroups.includes(data.interlock_group) && (
                            <SelectItem value={data.interlock_group}>
                              {data.interlock_group} ({t('outputs.interlock_group_new')})
                            </SelectItem>
                          )}
                        </SelectContent>
                      </Select>
                      <label className="label">
                        <span className="label-text-alt whitespace-normal wrap-break-word">
                          {t('outputs.interlock_description')}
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
                          className="input input-bordered flex-1"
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

                  <NoticeCallout
                    variant="info"
                    title={t('outputs.software_interlock_title')}
                    message={
                      <>
                      <p>{t('outputs.software_interlock_desc1')}</p>
                        <p>{t('outputs.software_interlock_desc2')}</p>
                      </>
                    }
                  />
                </div>
              ),
            },
          ]}
        />
      )}
    </div>
  );
};

export default OutputForm;

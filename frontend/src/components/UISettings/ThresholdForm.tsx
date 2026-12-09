import React, { useEffect, useMemo, useState } from 'react';
import axios from '@/api/axios';
import { NumericInput } from '@/components/ui/NumericInput';
import { useTranslation } from '../../hooks/useTranslation';
import ActionRowList from './ActionFields/ActionRowList';
import SearchableEntityPicker from './SearchableEntityPicker';
import AreaSelect from './widgets/AreaSelect';
import { CardSection, FormField, MoreOptions } from './ui';
import { slugifyId } from './helpers/slugifyId';
import { ACTION_COVER_OPTIONS, ACTION_OUTPUT_OPTIONS, ACTION_TYPE_OPTIONS } from './ActionFields/options';
import type { EntityItem } from './EntitySelectDropdown';
import type { ActionEntry } from './helpers/virtualSwitchEdges';
import type { CoverEntity, OutputEntity, BinarySensorEntity } from '@/types/config';
import type { RemoteDevice } from './ActionFields/types';

type Bound = number | '' | undefined;

/** One `threshold` entry as edited here. */
export interface ThresholdEntry {
  [key: string]: unknown;
  id?: string;
  name?: string;
  sensor_id?: string;
  above?: Bound;
  below?: Bound;
  hysteresis?: Bound;
  show_in_ha?: boolean;
  area?: string;
  actions?: { pressed?: ActionEntry[]; released?: ActionEntry[] };
}

interface ThresholdFormProps {
  data: ThresholdEntry;
  onChange: (data: ThresholdEntry) => void;
  allOutputs?: OutputEntity[];
  allOutputGroups?: Record<string, unknown>[];
  allCovers?: CoverEntity[];
  allAreas?: { id: string; name: string }[];
  allRemoteDevices?: RemoteDevice[];
  allBinarySensors?: BinarySensorEntity[];
  allRemoteInputs?: Record<string, unknown>[];
  allVirtualSwitches?: Record<string, unknown>[];
  savedOutputs?: OutputEntity[];
  savedOutputGroups?: Record<string, unknown>[];
  savedCovers?: CoverEntity[];
  existingItems?: ThresholdEntry[];
  editingIndex?: number | null;
  onValidationChange?: (hasErrors: boolean) => void;
  attemptedSubmit?: boolean;
}

/** How each list of `/api/sensors/loaded` is labelled in the picker. */
const SOURCE_BADGES: Record<string, string> = {
  dallas: '1-Wire', temp: 'I2C', modbus_temp: 'Modbus', ina219: 'INA', adc: 'ADC',
  system: 'System', sun: 'Sun', zigbee2mqtt: 'Zigbee',
};

const isSet = (v: Bound): v is number => typeof v === 'number';

/** What keeps this threshold from being saved; empty when nothing does. */
export function thresholdErrors(
  data: ThresholdEntry,
  t: (key: string) => string,
  otherIds: string[] = [],
): string[] {
  const errors: string[] = [];
  const id = data.id || slugifyId(data.name || '');
  if (!id) errors.push(t('threshold.error_name_required'));
  else if (otherIds.includes(id)) errors.push(t('threshold.error_id_duplicate'));
  if (!data.sensor_id) errors.push(t('threshold.error_sensor_required'));
  if (!isSet(data.above) && !isSet(data.below)) errors.push(t('threshold.error_bound_required'));
  if (isSet(data.above) && isSet(data.below) && data.below <= data.above) errors.push(t('threshold.error_band'));
  if (isSet(data.hysteresis) && data.hysteresis < 0) errors.push(t('threshold.error_hysteresis'));
  return errors;
}

/**
 * Editor for one threshold: a numeric sensor read as a binary input. The
 * actions are a binary sensor's — "crossed" runs when the value passes the
 * bound, "back" when it returns past the hysteresis.
 */
const ThresholdForm: React.FC<ThresholdFormProps> = ({
  data,
  onChange,
  allOutputs = [],
  allOutputGroups = [],
  allCovers = [],
  allAreas = [],
  allRemoteDevices = [],
  allBinarySensors = [],
  allRemoteInputs = [],
  allVirtualSwitches = [],
  savedOutputs,
  savedOutputGroups,
  savedCovers,
  existingItems = [],
  editingIndex = null,
  onValidationChange,
  attemptedSubmit = false,
}) => {
  const { t } = useTranslation();
  const [sensors, setSensors] = useState<EntityItem[]>([]);

  // The sensors running now, every source (Zigbee too, without an entry).
  useEffect(() => {
    let cancelled = false;
    axios.get<Record<string, Array<{ id?: string; name?: string; unit?: string; diagnostic?: boolean }>>>('/api/sensors/loaded')
      .then(({ data: loaded }) => {
        if (cancelled) return;
        const items: EntityItem[] = [];
        for (const [source, list] of Object.entries(loaded || {})) {
          if (source === 'threshold' || !Array.isArray(list)) continue;
          for (const s of list) {
            if (!s?.id || s.diagnostic) continue;
            items.push({
              id: s.id,
              name: `${s.name || s.id}${s.unit ? ` (${s.unit})` : ''}`,
              badge: SOURCE_BADGES[source] || source,
              badgeClass: 'badge-ghost',
            });
          }
        }
        setSensors(items);
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, []);

  // A sensor not reporting yet (a Zigbee bridge comes up after boneIO Black) stays pickable.
  const sensorItems = useMemo(() => {
    if (!data.sensor_id || sensors.some((s) => s.id === data.sensor_id)) return sensors;
    return [...sensors, { id: data.sensor_id, name: data.sensor_id, badge: t('common.unavailable'), badgeClass: 'badge-warning' }];
  }, [sensors, data.sensor_id, t]);

  const otherIds = existingItems
    .filter((_, i) => i !== editingIndex)
    .map((e) => e.id || slugifyId(e.name || ''));
  const errors = thresholdErrors(data, t, otherIds);

  useEffect(() => {
    onValidationChange?.(errors.length > 0);
  }, [errors.length, onValidationChange]);

  const update = (changes: Partial<ThresholdEntry>) => onChange({ ...data, ...changes });

  /**
   * A new threshold's id follows the name until it is given one of its own.
   * A saved one keeps its id: actions and conditions name it by that.
   */
  const setName = (name: string) => {
    if (editingIndex !== null && editingIndex !== undefined) {
      update({ name, id: data.id || slugifyId(data.name || '') });
      return;
    }
    const following = !data.id || data.id === slugifyId(data.name || '');
    update(following ? { name, id: slugifyId(name) } : { name });
  };

  const entities = {
    allOutputs, allOutputGroups, allCovers, allAreas, allRemoteDevices, allBinarySensors,
    allRemoteInputs, allVirtualSwitches, savedOutputs, savedOutputGroups, savedCovers,
  };
  const setActions = (edge: 'pressed' | 'released', next: ActionEntry[]) =>
    update({ actions: { ...data.actions, [edge]: next } });

  const bound = (field: 'above' | 'below' | 'hysteresis', label: string, help: string) => (
    <FormField label={label} help={help}>
      <NumericInput
        value={isSet(data[field]) ? (data[field] as number) : ''}
        decimal
        min={field === 'hysteresis' ? 0 : undefined}
        onChange={(v) => update({ [field]: v === '' ? undefined : v })}
      />
    </FormField>
  );

  return (
    <div className="space-y-4 py-2">
      {attemptedSubmit && errors.length > 0 && (
        <div className="alert alert-error">
          <ul className="list-disc list-inside text-sm">
            {errors.map((error) => <li key={error}>{error}</li>)}
          </ul>
        </div>
      )}

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <FormField label={t('common.name')} help={data.id ? `→ ${data.id}` : t('threshold.id_hint')}>
          <input
            type="text"
            className="input input-bordered w-full"
            value={data.name || ''}
            onChange={(e) => setName(e.target.value)}
          />
        </FormField>
        <FormField label={t('threshold.sensor')} help={t('threshold.sensor_hint')}>
          <SearchableEntityPicker
            value={data.sensor_id || ''}
            onChange={(sensor_id) => update({ sensor_id })}
            items={sensorItems}
            placeholder={t('threshold.select_sensor')}
            recentKey="threshold_sensors"
            nested
          />
          {/* Not every sensor is listed (Modbus readings other than temperature,
              energy meters' power): its id can be typed. */}
          <input
            type="text"
            className="input input-bordered input-sm w-full font-mono mt-2"
            aria-label={t('threshold.sensor_id')}
            placeholder={t('threshold.sensor_id')}
            value={data.sensor_id || ''}
            onChange={(e) => update({ sensor_id: e.target.value.trim() || undefined })}
            spellCheck={false}
          />
        </FormField>
        {bound('above', t('threshold.above'), t('threshold.above_hint'))}
        {bound('below', t('threshold.below'), t('threshold.below_hint'))}
        {bound('hysteresis', t('threshold.hysteresis'), t('threshold.hysteresis_hint'))}
      </div>

      {(['pressed', 'released'] as const).map((edge) => (
        <CardSection key={edge} title={t(`threshold.${edge}`)} description={t(`threshold.${edge}_hint`)} divided>
          <ActionRowList
            actions={data.actions?.[edge] || []}
            onChange={(next) => setActions(edge, next)}
            newAction={() => ({ action: 'output', action_output: edge === 'pressed' ? 'ON' : 'OFF' })}
            emptyText={t('threshold.no_actions')}
            entities={entities}
            actionTypeOptions={ACTION_TYPE_OPTIONS}
            actionOutputOptions={ACTION_OUTPUT_OPTIONS}
            actionCoverOptions={ACTION_COVER_OPTIONS}
            attemptedSubmit={attemptedSubmit}
            excludeEntityId={data.id}
            preferredArea={data.area}
          />
        </CardSection>
      ))}

      <MoreOptions label={t('common.more_options')} summary={data.show_in_ha ? 'Home Assistant' : t('threshold.not_in_ha')}>
        <label className="cursor-pointer flex items-center gap-2">
          <input
            type="checkbox"
            className="toggle toggle-sm"
            checked={data.show_in_ha === true}
            onChange={(e) => update({ show_in_ha: e.target.checked })}
          />
          <span className="text-sm">{t('threshold.show_in_ha')}</span>
        </label>
        {data.show_in_ha === true && (
          <FormField label={t('virtual_switch.area')} help={t('outputs.area_hint')}>
            <AreaSelect value={data.area || ''} areas={allAreas} onChange={(area) => update({ area })} hideLabel hideHint compact />
          </FormField>
        )}
      </MoreOptions>
    </div>
  );
};

export default ThresholdForm;

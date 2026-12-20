import React from 'react';
import AreaSelect from './widgets/AreaSelect';
import SettingsToggleGroup from './widgets/SettingsToggleGroup';
import SearchableMultiEntityPicker from './SearchableMultiEntityPicker';
import { sanitizeId } from './helpers/idValidation';
import { remoteCoverEntities } from './ActionFields/helpers';
import { normalizeCovers } from './helpers/coverUtils';
import { useRemoteOutputPicker } from './helpers/outputPicker';
import { COVER_KINDS } from './helpers/zigbeeEntries';
import { useZigbeeBridges } from '@/api/zigbee';
import { useTranslation } from '@/hooks/useTranslation';
import type { AreaEntity, CoverEntity, OutputEntity } from '@/types/config';
import type { RemoteDevice } from './ActionFields/types';

/** One `cover_group` list item as edited here (other keys pass through untouched). */
interface CoverGroupFormData {
  [key: string]: unknown;
  id?: string;
  name?: string;
  covers?: string[];
  area?: string;
  show_in_ha?: boolean;
}

interface CoverGroupFormProps {
  data: CoverGroupFormData;
  onChange: (data: CoverGroupFormData) => void;
  /** Local covers; entries that are groups themselves (they carry `covers`) are not offered. */
  allCovers?: (CoverEntity & { covers?: string[] })[];
  allOutputs?: OutputEntity[];
  allRemoteDevices?: RemoteDevice[];
  allAreas?: AreaEntity[];
}

const CoverGroupForm: React.FC<CoverGroupFormProps> = ({
  data,
  onChange,
  allCovers = [],
  allOutputs = [],
  allRemoteDevices = [],
  allAreas = [],
}) => {
  const { t } = useTranslation();

  const updateField = (field: string, value: unknown) => onChange({ ...data, [field]: value });
  const selected = Array.isArray(data.covers) ? data.covers : [];

  // Covers remote devices report with no remote_outputs entry yet, as the
  // action editor offers them: picking one makes the entry, written on save.
  const bridges = useZigbeeBridges();
  const picker = useRemoteOutputPicker(allOutputs, selected, allRemoteDevices, bridges, t, COVER_KINDS, ['cover']);

  // Local covers plus remote ones, under the ids actions use (cover_<open>_<close>
  // for a cover without its own id); never another group. Each says whether it
  // is a roller or a venetian blind, for whoever keeps the two apart.
  const local = normalizeCovers(allCovers.filter((c) => !Array.isArray(c.covers)));
  const remote = remoteCoverEntities(picker.outputs, allRemoteDevices, bridges);
  const availableCovers = [...local.map((c) => ({ ...c, remote: false })), ...remote.map((c) => ({ ...c, remote: true }))]
    .filter((c) => !!c.id)
    .map((c) => {
      const venetian = c.platform === 'venetian';
      return {
        id: c.id as string,
        name: c.name || (c.id as string),
        area: c.area || '',
        badge: `${c.remote ? '📡 ' : ''}${t(venetian ? 'covers.type_venetian' : 'covers.type_time_based')}`,
        badgeClass: venetian ? 'badge-accent' : 'badge-info',
      };
    })
    .sort((a, b) => a.id.localeCompare(b.id));
  // This group's own id too: it may not be in allCovers until it is added.
  const takenIds = [...normalizeCovers(allCovers).map((c) => c.id as string), data.id ?? ''].filter(Boolean);

  return (
    <div className="space-y-4">
      <div className="form-control">
        <label className="label">
          <span className="label-text font-medium">{t('groups.id')} *</span>
        </label>
        <input
          type="text"
          className="input w-full"
          value={data.id || ''}
          onChange={(e) => updateField('id', sanitizeId(e.target.value))}
          placeholder="e.g., blinds_south"
        />
        <p className="text-xs text-base-content/60 mt-1">{t('groups.id_hint')}</p>
      </div>

      <div className="form-control">
        <label className="label">
          <span className="label-text font-medium">{t('groups.name')}</span>
        </label>
        <input
          type="text"
          className="input w-full"
          value={data.name || ''}
          onChange={(e) => updateField('name', e.target.value)}
          placeholder="e.g., South Blinds"
        />
        <p className="text-xs text-base-content/60 mt-1">{t('groups.name_hint')}</p>
      </div>

      <div className="form-control">
        <SearchableMultiEntityPicker
          value={selected}
          onChange={(covers) => updateField('covers', covers.map((id) => picker.pick(id, takenIds)))}
          items={[...availableCovers, ...picker.items]}
          allAreas={allAreas}
          label={t('groups.member_covers')}
          placeholder={t('groups.select_covers')}
          required
          errorMessage={t('groups.at_least_two_covers')}
        />
        {selected.length === 1 && (
          <p className="text-xs text-error mt-1">{t('groups.at_least_two_covers')}</p>
        )}
      </div>

      <AreaSelect
        value={data.area}
        onChange={(v) => updateField('area', v)}
        areas={allAreas}
        hint={t('groups.area_hint')}
      />

      <SettingsToggleGroup
        items={[
          {
            key: 'show_in_ha',
            label: t('inputs.show_in_ha'),
            description: t('covers.show_in_ha_hint'),
            checked: data.show_in_ha !== false,
            onChange: (checked) => updateField('show_in_ha', checked),
          },
        ]}
      />
    </div>
  );
};

export default CoverGroupForm;

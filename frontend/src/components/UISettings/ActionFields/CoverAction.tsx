import React, { useMemo } from 'react';
import { NumericInput } from '@/components/ui/NumericInput';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { normalizeCovers } from '../helpers/coverUtils';
import SearchableEntityPicker from '../SearchableEntityPicker';
import type { EntityItem } from '../EntitySelectDropdown';
import type { CoverActionProps } from './types';
import { TILT_ACTIONS, coverDataForAction, filterCoverActionsByPosition, formatActionLabel } from './helpers';
import TiltStepField from './TiltStepField';
import { candidateId, entityLabel } from '../helpers/zigbeeEntries';
import { pickDeviceTarget, pickZigbeeTarget } from '../helpers/pendingRemoteOutputs';
import { deviceCandidateId } from '../helpers/deviceEntries';

/**
 * Cover Action component - handles local boneIO covers.
 * Uses SearchableEntityPicker for cover selection with search and area grouping.
 * Filters tilt-related actions based on the selected cover's platform.
 */
const CoverAction: React.FC<CoverActionProps> = ({
  action,
  onUpdate,
  t,
  allCovers,
  allAreas,
  actionCoverOptions,
  isCoverSaved,
  preferredArea,
  zigbeeCandidates = [],
  deviceCandidates = [],
  takenIds = [],
}) => {
  // Wrapper for onUpdate that removes deprecated 'pin' field
  const handleUpdate = (field: string, value: unknown) => {
    if (action.pin) {
      onUpdate('pin', undefined);
    }
    onUpdate(field, value);
  };

  /** Get short label for cover platform. */
  const getCoverPlatformBadge = (platform?: string): string | undefined => {
    if (platform === 'venetian') return t('covers.type_venetian');
    if (platform === 'time_based') return t('covers.type_time_based');
    return t('covers.type_time_based'); // default
  };

  /** Convert covers into EntityItem[] for the dropdown. */
  const coverItems: EntityItem[] = useMemo(() => {
    // Zigbee covers with no entry yet, under their device; picking one makes it.
    const zigbee = zigbeeCandidates.map((c): EntityItem => ({
      id: candidateId(c),
      name: entityLabel(c.entity),
      group: `${t('zigbee.from_remote_devices')} · ${c.device.friendly_name}`,
    }));
    // Covers other remote devices report with no entry yet, likewise.
    const fromDevices = deviceCandidates.map((c): EntityItem => ({
      id: deviceCandidateId(c),
      name: c.name,
      group: `${t('zigbee.from_remote_devices')} · ${c.device.name || c.device.id}`,
    }));
    return [...normalizeCovers(allCovers).map((cover): EntityItem => {
      const saved = isCoverSaved(cover.id);
      return {
        id: cover.id,
        name: cover.name || cover.id,
        area: cover.area,
        badge: getCoverPlatformBadge(cover.platform),
        badgeClass: cover.platform === 'venetian' ? 'badge-accent' : 'badge-info',
        disabled: !saved,
        disabledLabel: !saved ? t('common.unsaved') : undefined,
      };
    }), ...zigbee, ...fromDevices];
  }, [allCovers, isCoverSaved, zigbeeCandidates, deviceCandidates]);

  /** Find the selected cover to determine its platform. */
  const selectedCoverId = action.boneio_cover || action.pin || '';
  const selectedCover = useMemo(() => {
    return normalizeCovers(allCovers).find(c => c.id === selectedCoverId);
  }, [allCovers, selectedCoverId]);

  const isVenetian = selectedCover?.platform === 'venetian';

  /** Filter action options: tilt only for venetian covers, SET_POSITION unless the cover reports no positioning. */
  const filteredCoverOptions = useMemo(() => {
    const options = isVenetian ? actionCoverOptions : actionCoverOptions.filter(opt => !TILT_ACTIONS.includes(opt));
    return filterCoverActionsByPosition(options, selectedCover);
  }, [actionCoverOptions, isVenetian, selectedCover]);

  return (
    <>
      <div className="form-control mb-3">
        <label className="label">
          <span className="label-text font-medium">{t('event_form.cover')}</span>
        </label>
        <SearchableEntityPicker
          value={selectedCoverId}
          onChange={(picked: string) => {
            const candidate = zigbeeCandidates.find((c) => candidateId(c) === picked);
            const deviceCandidate = deviceCandidates.find((c) => deviceCandidateId(c) === picked);
            const value = candidate
              ? pickZigbeeTarget(candidate, takenIds)
              : deviceCandidate ? pickDeviceTarget(deviceCandidate, takenIds) : picked;
            handleUpdate('boneio_cover', value);
            // A command the new cover does not take (tilt, positioning) goes back to TOGGLE
            const newCover = normalizeCovers(allCovers).find(c => c.id === value);
            const unsupported = (newCover?.platform !== 'venetian' && TILT_ACTIONS.includes(action.action_cover || ''))
              || !filterCoverActionsByPosition([action.action_cover || ''], newCover).length;
            if (!!action.action_cover && unsupported) {
              onUpdate('action_cover', 'TOGGLE');
              onUpdate('data', undefined);
            }
          }}
          items={coverItems}
          allAreas={allAreas}
          placeholder={t('event_form.select_cover')}
          recentKey="covers"
          preferredArea={preferredArea}
        />
      </div>

      <div className="form-control mb-3">
        <label className="label">
          <span className="label-text font-medium">{t('event_form.cover_action')}</span>
        </label>
        <Select
          value={action.action_cover || 'TOGGLE'}
          onValueChange={(value) => {
            onUpdate('action_cover', value);
            // Keep only the data the new action reads (position, tilt, threshold)
            onUpdate('data', coverDataForAction(action.data, value));
          }}
        >
          <SelectTrigger className="w-full">
            <SelectValue placeholder="Select action..." />
          </SelectTrigger>
          <SelectContent>
            {filteredCoverOptions.map((option: string) => (
              <SelectItem key={option} value={option}>
                {formatActionLabel(option, t)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {/* Position input — required for SET_POSITION action */}
      {action.action_cover === 'SET_POSITION' && (
        <div className="form-control mb-3">
          <label className="label">
            <span className="label-text font-medium">{t('event_form.cover_position')} <span className="text-error">*</span></span>
          </label>
          <NumericInput
            className={(action.data?.position === undefined || action.data?.position === null || action.data?.position === '') ? 'input-error' : ''}
            min={0}
            max={100}
            placeholder="50"
            value={action.data?.position ?? ''}
            onChange={(v) => {
              const data = { ...(action.data || {}), position: v === '' ? undefined : v };
              onUpdate('data', data);
            }}
          />
          <label className="label">
            <span className="label-text-alt">{t('event_form.cover_position_hint')}</span>
          </label>
        </div>
      )}

      {/* Tilt position input — required for TILT action */}
      {action.action_cover === 'TILT' && (
        <div className="form-control mb-3">
          <label className="label">
            <span className="label-text font-medium">{t('event_form.tilt_position')} <span className="text-error">*</span></span>
          </label>
          <NumericInput
            className={(action.data?.tilt_position === undefined || action.data?.tilt_position === null || action.data?.tilt_position === '') ? 'input-error' : ''}
            min={0}
            max={100}
            placeholder="50"
            value={action.data?.tilt_position ?? ''}
            onChange={(v) => {
              const data = { ...(action.data || {}), tilt_position: v === '' ? undefined : v };
              onUpdate('data', data);
            }}
          />
          <label className="label">
            <span className="label-text-alt">{t('event_form.tilt_position_hint')}</span>
          </label>
        </div>
      )}

      {/* MQTT sends another boneIO Black only the action name, which then turns its own default step */}
      {(action.action_cover === 'TILT_STEP_OPEN' || action.action_cover === 'TILT_STEP_CLOSE')
        && selectedCover?.protocol !== 'mqtt' && (
        <TiltStepField data={action.data} onChange={(data) => onUpdate('data', data)} t={t} />
      )}

      {action.action_cover === 'SMART_TOGGLE' && (
        <div className="form-control mb-3">
          <label className="label">
            <span className="label-text font-medium">{t('event_form.always_open_till')}</span>
          </label>
          <NumericInput
            min={0}
            max={100}
            placeholder="50"
            value={action.data?.always_open_till ?? 50}
            onChange={(v) => {
              const data = { ...(action.data || {}), always_open_till: v === '' ? 50 : v };
              onUpdate('data', data);
            }}
          />
          <label className="label">
            <span className="label-text-alt">{t('event_form.always_open_till_hint')}</span>
          </label>
        </div>
      )}

      {/* Restore Tilt — only for venetian covers */}
      {isVenetian && (
        <div className="form-control mb-3">
          <label className="label cursor-pointer justify-start gap-4">
            <input
              type="checkbox"
              className="checkbox checkbox-sm"
              checked={action.restore_tilt || false}
              onChange={(e) => onUpdate('restore_tilt', e.target.checked || undefined)}
            />
            <div>
              <span className="label-text font-medium">{t('event_form.restore_tilt')}</span>
              <p className="text-sm text-base-content/70 mt-1">
                {t('event_form.restore_tilt_hint')}
              </p>
            </div>
          </label>
        </div>
      )}
    </>
  );
};

export default CoverAction;

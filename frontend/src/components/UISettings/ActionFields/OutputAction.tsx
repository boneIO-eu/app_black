import React, { useMemo } from 'react';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import SearchableEntityPicker from '../SearchableEntityPicker';
import type { EntityItem } from '../EntitySelectDropdown';
import type { OutputActionProps, OutputGroupEntity, OutputGroupRecord } from './types';
import type { OutputEntity } from '@/types/config';
import { LIGHT_FIELDS, formatActionLabel, remoteOutputId } from './helpers';
import RemoteOutputFields from './RemoteOutputFields';
import { OUTPUT_KINDS, candidateId, entityLabel, findZigbeeTarget, outputCandidates } from '../helpers/zigbeeEntries';
import { pickDeviceTarget, pickZigbeeTarget, usePendingRemoteOutputs } from '../helpers/pendingRemoteOutputs';
import { deviceCandidateId, deviceOutputCandidates } from '../helpers/deviceEntries';

/** Output actions supported by local light/switch outputs. */
const OUTPUT_ONLY_ACTIONS = ['TOGGLE', 'ON', 'OFF'];

/** An output group the picker can list: an object with an id. */
const isOutputGroup = (group: OutputGroupRecord): group is OutputGroupRecord & OutputGroupEntity =>
  !!group && typeof group === 'object' && !!group.id;

/** The id an output entry is reached by: its own, or a remote output's registered one. */
const outputId = (output: OutputEntity): string => output.id || output.boneio_output || remoteOutputId(output);

/**
 * Output Action component - local outputs, output groups and remote outputs.
 * Uses SearchableEntityPicker for output selection with search, area grouping and recent items.
 * A remote output takes the commands and light fields its device reports.
 */
const OutputAction: React.FC<OutputActionProps> = ({
  action,
  onUpdate,
  t,
  allOutputs,
  allOutputGroups,
  allAreas = [],
  actionOutputOptions,
  savedOutputs,
  savedOutputGroups,
  preferredArea,
  allRemoteDevices = [],
  zigbeeBridges = [],
}) => {
  const target = action.boneio_output || action.pin || '';
  // The entry this action picked, written by its save: an output like any
  // other. Picks no action holds any more stay candidates.
  const known = new Set(allOutputs.map(outputId));
  const pending = (usePendingRemoteOutputs() as OutputEntity[]).filter((p) => outputId(p) === target && !known.has(target));
  allOutputs = [...allOutputs, ...pending];
  if (savedOutputs) savedOutputs = [...savedOutputs, ...pending];
  const candidates = outputCandidates(zigbeeBridges, OUTPUT_KINDS, allOutputs);
  const deviceCandidates = deviceOutputCandidates(allRemoteDevices, ['switch', 'light'], allOutputs);

  const remoteEntry = allOutputs.find((o) => !!o.device_id && outputId(o) === target);

  /** A new target: drop the deprecated 'pin' and what only the old target took. */
  const selectTarget = (picked: string) => {
    const candidate = candidates.find((c) => candidateId(c) === picked);
    const deviceCandidate = deviceCandidates.find((c) => deviceCandidateId(c) === picked);
    const taken = [...allOutputs.map(outputId), ...allOutputGroups.filter(isOutputGroup).map((g) => g.id)];
    const value = candidate
      ? pickZigbeeTarget(candidate, taken)
      : deviceCandidate ? pickDeviceTarget(deviceCandidate, taken) : picked;
    const changes: Record<string, unknown> = { pin: undefined, boneio_output: value };
    for (const key of LIGHT_FIELDS) changes[key] = undefined;
    if (action.action_output && !OUTPUT_ONLY_ACTIONS.includes(action.action_output)) {
      changes.action_output = 'TOGGLE';
    }
    onUpdate('__batch', changes);
  };

  /**
   * Check if an output is saved (committed) by comparing with saved data.
   */
  const isOutputSaved = (id: string, isGroup: boolean): boolean => {
    if (isGroup) {
      if (!savedOutputGroups) return true;
      return savedOutputGroups.some((g) => g.id === id);
    }
    if (!savedOutputs) return true;
    return savedOutputs.some((o) => outputId(o) === id);
  };

  /** Get short label for output type, using i18n translations. */
  const getOutputTypeBadge = (outputType?: string): string | undefined => {
    if (!outputType || outputType === 'none') return undefined;
    return t(`outputs.output_types.${outputType}`) || outputType;
  };

  /** Get badge CSS class based on output type. */
  const getOutputBadgeClass = (outputType?: string): string => {
    switch (outputType) {
      case 'light': return 'badge-warning';
      case 'switch': return 'badge-info';
      case 'valve': return 'badge-accent';
      case 'button': return 'badge-secondary';
      default: return 'badge-ghost';
    }
  };

  /** Convert outputs + groups into EntityItem[] for the dropdown. */
  const outputItems: EntityItem[] = useMemo(() => {
    const outputs = allOutputs
      .filter((output: OutputEntity) => {
        const ot = output.output_type?.toLowerCase();
        return (
          output &&
          typeof output === 'object' &&
          ot !== 'cover' &&
          ot !== 'none' &&
          outputId(output)
        );
      })
      .map((output: OutputEntity): EntityItem => {
        const id = outputId(output);
        const saved = isOutputSaved(id, false);
        const outputType = output.output_type;
        return {
          id,
          name: output.name || id,
          area: output.area,
          badge: getOutputTypeBadge(outputType),
          badgeClass: getOutputBadgeClass(outputType),
          disabled: !saved,
          disabledLabel: !saved ? t('common.unsaved') : undefined,
        };
      });

    const groups = allOutputGroups
      .filter(isOutputGroup)
      .map((group): EntityItem => {
        const saved = isOutputSaved(group.id, true);
        return {
          id: group.id,
          name: group.name || group.id,
          area: group.area,
          badge: t('outputs.categories.groups'),
          badgeClass: 'badge-secondary',
          disabled: !saved,
          disabledLabel: !saved ? t('common.unsaved') : undefined,
        };
      });

    // Zigbee entities with no entry yet, under their device; picking one makes it.
    const zigbee = candidates.map((c): EntityItem => ({
      id: candidateId(c),
      name: entityLabel(c.entity),
      group: `${t('zigbee.from_remote_devices')} · ${c.device.friendly_name}`,
      badge: t(`zigbee.kinds.${c.entity.kind}`),
      badgeClass: 'badge-ghost',
    }));

    // Outputs other remote devices report with no entry yet, likewise.
    const fromDevices = deviceCandidates.map((c): EntityItem => ({
      id: deviceCandidateId(c),
      name: c.name,
      group: `${t('zigbee.from_remote_devices')} · ${c.device.name || c.device.id}`,
      badge: getOutputTypeBadge(c.kind),
      badgeClass: getOutputBadgeClass(c.kind),
    }));

    return [...outputs, ...groups, ...zigbee, ...fromDevices];
  }, [allOutputs, allOutputGroups, savedOutputs, savedOutputGroups, candidates, deviceCandidates]);

  return (
    <>
      <div className="form-control mb-3">
        <label className="label">
          <span className="label-text font-medium">{t('event_form.output')}</span>
        </label>
        <SearchableEntityPicker
          value={target}
          onChange={selectTarget}
          items={outputItems}
          allAreas={allAreas}
          placeholder={t('event_form.select_output')}
          recentKey="outputs"
          preferredArea={preferredArea}
        />
      </div>

      {remoteEntry ? (
        <RemoteOutputFields
          action={action}
          onUpdate={onUpdate}
          t={t}
          remoteDevice={allRemoteDevices.find((d) => d.id === remoteEntry.device_id)}
          entityId={remoteEntry.output_id || ''}
          actionOutputOptions={actionOutputOptions}
          zigbeeEntity={findZigbeeTarget(zigbeeBridges, remoteEntry.device_id, remoteEntry.output_id)?.entity}
        />
      ) : (
        <div className="form-control mb-3">
          <label className="label">
            <span className="label-text font-medium">{t('event_form.action_output')}</span>
          </label>
          <Select
            value={action.action_output || 'TOGGLE'}
            onValueChange={(value) => onUpdate('action_output', value)}
          >
            <SelectTrigger className="w-full">
              <SelectValue placeholder="Select action..." />
            </SelectTrigger>
            <SelectContent>
              {OUTPUT_ONLY_ACTIONS.map((option: string) => (
                <SelectItem key={option} value={option}>
                  {formatActionLabel(option, t)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      )}
    </>
  );
};

export default OutputAction;

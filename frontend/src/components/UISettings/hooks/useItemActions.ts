/**
 * useItemActions - Hook for finding and removing orphaned actions
 * when deleting outputs, covers, areas, or remote devices.
 */
import { useCallback } from 'react';
import { useTranslation } from '@/hooks/useTranslation';
import type {
  BinarySensorActions,
  BinarySensorEntity,
  CoverEntity,
  EventActions,
  EventEntity,
  OutputEntity,
} from '@/types/config';
import type { ConfigRecord } from '@/types/jsonSchema';
import type { OutputGroupRecord } from '../ActionFields/types';

type TargetingAction = { action?: string; pin?: string; boneio_output?: string; boneio_cover?: string };

/**
 * Whether an action drives the entry with this id. A cover and an output may
 * share one: a cover action means the cover, any other the output. `pin` is
 * the older name of either field.
 */
const targets = (action: TargetingAction, itemId: string, isCover: boolean): boolean =>
  isCover
    ? action.boneio_cover === itemId || (action.action === 'cover' && action.pin === itemId)
    : action.boneio_output === itemId || (action.action !== 'cover' && action.pin === itemId);

interface AffectedAction {
  type: string;
  name: string;
  actionType: string;
}

/** The fields of a group / sensor / modbus / virtual energy entry read here. */
type AreaItem = {
  id?: string;
  name?: string;
  area?: string;
  address?: string;
  model?: string;
};

interface UseItemActionsProps {
  allEvents: EventEntity[];
  allBinarySensors: BinarySensorEntity[];
  allOutputs: OutputEntity[];
  allOutputGroups: OutputGroupRecord[];
  allCovers: CoverEntity[];
  allSensors: ConfigRecord[];
  allModbusDevices: ConfigRecord[];
  allVirtualEnergySensors: ConfigRecord[];
  onUpdateEvents?: (newEvents: EventEntity[]) => void;
  onUpdateBinarySensors?: (newBinarySensors: BinarySensorEntity[]) => void;
}

/**
 * Hook providing action lookup and orphan cleanup for cross-section references.
 */
export function useItemActions({
  allEvents,
  allBinarySensors,
  allOutputs,
  allOutputGroups,
  allCovers,
  allSensors,
  allModbusDevices,
  allVirtualEnergySensors,
  onUpdateEvents,
  onUpdateBinarySensors,
}: UseItemActionsProps) {
  const { t } = useTranslation();

  /**
   * Find all items that use the given area ID.
   */
  const findItemsUsingArea = useCallback((areaId: string): AffectedAction[] => {
    const affected: AffectedAction[] = [];

    allOutputs.forEach((item) => {
      if (item.area === areaId) {
        affected.push({
          type: t('navigation.outputs'),
          name: item.id || item.name || item.boneio_output || t('array_table_widget.unknown'),
          actionType: item.boneio_output || ''
        });
      }
    });

    (allOutputGroups as AreaItem[]).forEach((item) => {
      if (item.area === areaId) {
        affected.push({
          type: t('outputs.output_group'),
          name: item.id || item.name || t('array_table_widget.unknown'),
          actionType: ''
        });
      }
    });

    allCovers.forEach((item) => {
      if (item.area === areaId) {
        affected.push({
          type: t('covers.title'),
          name: item.id || item.name || t('array_table_widget.unknown'),
          actionType: `${item.open_relay} / ${item.close_relay}`
        });
      }
    });

    allBinarySensors.forEach((item) => {
      if (item.area === areaId) {
        affected.push({
          type: t('navigation.inputs'),
          name: item.name || item.boneio_input || t('array_table_widget.unknown'),
          actionType: item.boneio_input || ''
        });
      }
    });

    allEvents.forEach((item) => {
      if (item.area === areaId) {
        affected.push({
          type: t('event_form.title'),
          name: item.name || item.boneio_input || t('array_table_widget.unknown'),
          actionType: item.boneio_input || ''
        });
      }
    });

    (allSensors as AreaItem[]).forEach((item) => {
      if (item.area === areaId) {
        affected.push({
          type: t('navigation.sensors'),
          name: item.id || item.name || t('array_table_widget.unknown'),
          actionType: item.address || ''
        });
      }
    });

    (allModbusDevices as AreaItem[]).forEach((item) => {
      if (item.area === areaId) {
        affected.push({
          type: t('navigation.modbus'),
          name: item.id || item.name || t('array_table_widget.unknown'),
          actionType: `${item.model} @ ${item.address}`
        });
      }
    });

    (allVirtualEnergySensors as AreaItem[]).forEach((item) => {
      if (item.area === areaId) {
        affected.push({
          type: t('virtual_energy_sensor.title'),
          name: item.id || item.name || t('array_table_widget.unknown'),
          actionType: ''
        });
      }
    });

    return affected;
  }, [allOutputs, allOutputGroups, allCovers, allBinarySensors, allEvents, allSensors, allModbusDevices, allVirtualEnergySensors, t]);

  /**
   * Find all actions in events and binary_sensors that reference the given item ID:
   * an output, output group, cover or remote_outputs entry. `isCover` says
   * which of a cover and an output with one id is meant.
   */
  const findAffectedActions = useCallback((itemId: string, isCover: boolean): AffectedAction[] => {
    const affected: AffectedAction[] = [];

    const collect = (type: string, name: string, byPress: EventActions | BinarySensorActions | undefined) => {
      Object.entries(byPress || {}).forEach(([pressType, actions]) => {
        (actions || []).forEach((action) => {
          if (targets(action, itemId, isCover)) {
            affected.push({
              type,
              name,
              actionType: `${t(`quick_action.click_types.${pressType}`)} → ${t(`actions.type_${action.action || 'output'}`)}`
            });
          }
        });
      });
    };

    allEvents.forEach((event) => collect(
      t('array_table_widget.event'),
      event.name || event.boneio_input || t('array_table_widget.unknown_event'),
      event.actions,
    ));
    allBinarySensors.forEach((sensor) => collect(
      t('array_table_widget.binary_sensor'),
      sensor.name || sensor.boneio_input || t('array_table_widget.unknown_sensor'),
      sensor.actions,
    ));

    return affected;
  }, [allEvents, allBinarySensors, t]);

  /**
   * Remove actions that reference the given item ID from events and binary_sensors.
   * Returns the updated data for immediate saving.
   */
  const removeOrphanedActions = useCallback((itemId: string, isCover: boolean): { updatedEvents: EventEntity[] | null, updatedSensors: BinarySensorEntity[] | null } => {
    let updatedEvents: EventEntity[] | null = null;
    let updatedSensors: BinarySensorEntity[] | null = null;

    // Every press type stays, the sequences included.
    const without = <T extends EventActions | BinarySensorActions>(byPress: T | undefined): T =>
      Object.fromEntries(Object.entries(byPress || {}).map(
        ([pressType, actions]) => [pressType, (actions || []).filter((action) => !targets(action, itemId, isCover))],
      )) as T;

    if (onUpdateEvents) {
      updatedEvents = allEvents.map((event) => ({ ...event, actions: without(event.actions) }));
      onUpdateEvents(updatedEvents);
    }

    if (onUpdateBinarySensors) {
      updatedSensors = allBinarySensors.map((sensor) => ({ ...sensor, actions: without(sensor.actions) }));
      onUpdateBinarySensors(updatedSensors);
    }

    return { updatedEvents, updatedSensors };
  }, [allEvents, allBinarySensors, onUpdateEvents, onUpdateBinarySensors]);

  return { findItemsUsingArea, findAffectedActions, removeOrphanedActions };
}

export type { AffectedAction };

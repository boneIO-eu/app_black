import { NoticeCallout } from './ui';
import React, { useState } from 'react';
import { NumericInput } from '@/components/ui/NumericInput';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { FaTrash, FaPlay, FaLightbulb, FaCloud, FaSort, FaToggleOn } from 'react-icons/fa';
import { useTranslation } from '@/hooks/useTranslation';
import axios from '@/api/axios';
import type { CoverEntity, OutputEntity, BinarySensorEntity } from '@/types/config';
import ActionConditions from './ActionFields/ActionConditions';
import { melodyRefusedKey, remoteCoverEntities, remoteOutputId } from './ActionFields/helpers';
import { useZigbeeBridges } from '@/api/zigbee';
import { COVER_KINDS, outputCandidates } from './helpers/zigbeeEntries';
import { deviceOutputCandidates } from './helpers/deviceEntries';
import { usePendingRemoteOutputs } from './helpers/pendingRemoteOutputs';
import { normalizeCovers, withGroupPlatform } from './helpers/coverUtils';
import SimpleTimePeriodInput from './widgets/SimpleTimePeriodInput';

// Helper to render distinct theme icons for each action type
const getActionTypeIcon = (type: string) => {
  switch (type) {
    case 'output':
      return <FaLightbulb className="text-amber-500 shrink-0 text-sm" />;
    case 'cover':
      return <FaSort className="text-blue-500 shrink-0 text-sm" />;
    case 'mqtt':
      return <FaCloud className="text-info shrink-0 text-sm" />;
    case 'virtual_switch':
      return <FaToggleOn className="text-secondary shrink-0 text-sm" />;
    default:
      return null;
  }
};

// Import sub-components
import {
  validateAction as validate,
  cleanActionFields as cleanFields,
  OutputAction,
  VirtualSwitchAction,
  CoverAction,
  MqttAction,
} from './ActionFields/index';
import type { ActionDef, ActionInput, ActionUpdate, Area, OutputGroupRecord, RemoteDevice } from './ActionFields/types';

// Re-export helper functions for use in parent components
export const validateAction = validate;
export const cleanActionFields = cleanFields;

/** Read `obj[key]` if `obj` is an object; `undefined` otherwise. */
const fieldOf = (obj: unknown, key: string): unknown =>
  typeof obj === 'object' && obj !== null ? (obj as Record<string, unknown>)[key] : undefined;

export interface ActionFieldsProps {
  action: ActionInput;
  index: number;
  onUpdate: ActionUpdate;
  /** Omitted where the action is the whole form (Teach Mode, the quick
   *  action): there is no list to remove it from, so no trash button. */
  onRemove?: () => void;
  /** Header text. Defaults to "Action N". */
  title?: string;
  allOutputs: OutputEntity[];
  allOutputGroups: OutputGroupRecord[];
  allCovers: CoverEntity[];
  allAreas: Area[];
  allRemoteDevices?: RemoteDevice[];
  actionTypeOptions: string[];
  actionOutputOptions: string[];
  actionCoverOptions: string[];
  showValidation?: boolean;
  savedOutputs?: OutputEntity[];
  savedOutputGroups?: OutputGroupRecord[];
  savedCovers?: CoverEntity[];
  clickType?: 'single' | 'double' | 'triple' | 'long' | 'double_then_long' | 'single_then_long' | 'double_then_single' | 'pressed' | 'released';
  allBinarySensors?: BinarySensorEntity[];
  /** Remote inputs (binary sensors from ESPHome/CAN devices) for condition entity selection */
  allRemoteInputs?: Array<Record<string, unknown>>;
  /** Virtual switches — flags with no hardware, usable in conditions. */
  allVirtualSwitches?: Array<Record<string, unknown>>;
  /** Entity ID to exclude from condition binary_sensor list (prevents self-reference) */
  excludeEntityId?: string;
  /** Area ID of the input being configured — used to prioritize same-area entities in pickers. */
  preferredArea?: string;
  /** Offer a delay where there is no click type: a virtual switch's actions. */
  delayFor?: 'virtual_switch';
  /** What the input is read from (`remote_source`), while its form is edited;
   *  otherwise that of the remote input `excludeEntityId` names. */
  inputSource?: string;
}

/**
 * ActionFields component - renders form fields for configuring actions.
 * Supports the action types output, cover, virtual_switch and mqtt; an output
 * or cover on a remote device is an entry of remote_outputs, picked like any other.
 */
const ActionFields: React.FC<ActionFieldsProps> = ({
  action: actionInput,
  index,
  onUpdate,
  onRemove,
  title,
  allOutputs,
  allOutputGroups,
  allCovers,
  allAreas,
  allRemoteDevices = [],
  actionTypeOptions,
  actionOutputOptions,
  actionCoverOptions,
  showValidation = false,
  savedOutputs,
  savedOutputGroups,
  savedCovers,
  clickType,
  allBinarySensors = [],
  allRemoteInputs = [],
  allVirtualSwitches = [],
  excludeEntityId,
  preferredArea,
  delayFor,
  inputSource = allRemoteInputs.find((i) => i.id === excludeEntityId)?.remote_source as string | undefined,
}) => {
  const { t } = useTranslation();
  // The forms hold actions as plain records; every field they put there is
  // one ActionDef declares, so this is where the editor starts reading it typed.
  const action = actionInput as ActionDef;

  // Action types that need something configured to aim at; the rest
  // (MQTT topics, outputs) always have a target.
  // Zigbee entities with no entry are offered as well; an entry picked here
  // waits for the save (OutputAction merges those for outputs itself). Only
  // the cover this action holds is listed; other picks stay candidates.
  const zigbeeBridges = useZigbeeBridges();
  const known = new Set(allOutputs.map((o) => remoteOutputId(o)).filter(Boolean));
  const pending = (usePendingRemoteOutputs() as OutputEntity[]).filter((p) => remoteOutputId(p) === action.boneio_cover && !known.has(remoteOutputId(p)));
  const withPending = [...allOutputs, ...pending];
  const coverCandidates = outputCandidates(zigbeeBridges, COVER_KINDS, withPending);
  const deviceCoverCandidates = deviceOutputCandidates(allRemoteDevices, ['cover'], withPending);
  const covers = withGroupPlatform([...allCovers, ...remoteCoverEntities(withPending, allRemoteDevices, zigbeeBridges)]);
  const coversSaved = savedCovers
    && [...savedCovers, ...remoteCoverEntities([...(savedOutputs ?? allOutputs), ...pending], allRemoteDevices, zigbeeBridges)];
  const takenIds = [
    ...withPending.map((o) => o.id || o.boneio_output || remoteOutputId(o)),
    ...normalizeCovers(covers).map((c) => c.id),
  ];
  const targetsExist: Record<string, boolean> = {
    virtual_switch: allVirtualSwitches.length > 0,
    cover: normalizeCovers(covers).length > 0 || coverCandidates.length > 0 || deviceCoverCandidates.length > 0,
  };
  const actionType = action.action || 'output';
  const isLongPress = clickType === 'long' || clickType === 'double_then_long' || clickType === 'single_then_long';
  const isBinary = clickType === 'pressed' || clickType === 'released';
  // A delayed step is scheduled once per hold, so it makes no sense on an
  // action that repeats while the button is held.
  const showDelay = (!!clickType || delayFor === 'virtual_switch') && !(action.repeat && !action.delay);
  // A switch cancels its pending steps itself, on its next change of state.
  const delayCancelEvents = isBinary ? ['pressed', 'released'] : clickType ? ['single', 'double', 'triple', 'long'] : [];
  // A device on CAN tells of a hold without its time, so no limit applies there.
  const holdTimeUnknown = inputSource === 'can';
  const hasDurationThresholds = !holdTimeUnknown && !!(action.min_duration || action.max_duration);
  const hasRepeat = !!action.repeat;

  const validationError = showValidation ? validateAction(action, t) : null;

  /**
   * Checks if a cover is saved (committed) and can be selected.
   */
  const isCoverSaved = (coverId: string): boolean => {
    if (!coversSaved) return true;
    // Older callers passed bare ids here, hence the string branch.
    return coversSaved.some((c: CoverEntity | string) =>
      typeof c === 'string' ? c === coverId : c.id === coverId);
  };

  const [testStatus, setTestStatus] = useState<'idle' | 'loading' | 'success' | 'error'>('idle');
  const [testError, setTestError] = useState<string | null>(null);

  /**
   * Execute the current action via the test-action API endpoint.
   * Uses the same code path as real button presses on the backend.
   */
  const handleTestAction = async () => {
    setTestStatus('loading');
    setTestError(null);
    try {
      await axios.post('/api/test-action', { action });
      setTestStatus('success');
      setTimeout(() => setTestStatus('idle'), 2000);
    } catch (err: unknown) {
      const detail = fieldOf(fieldOf(fieldOf(err, 'response'), 'data'), 'detail')
        || fieldOf(err, 'message')
        || 'Unknown error';
      // Only ever shown as a title attribute, which stringifies it anyway.
      setTestError(fieldOf(detail, 'code') ? t(melodyRefusedKey(err)) : String(detail));
      setTestStatus('error');
      setTimeout(() => { setTestStatus('idle'); setTestError(null); }, 4000);
    }
  };

  return (
    <div className="border border-base-300 rounded-lg p-4 mb-3 bg-base-100">
      <div className="flex justify-between items-center mb-3">
        <span className="font-medium">{title ?? `${t('event_form.action')} ${index + 1}`}</span>
        <div className="flex items-center gap-1">
          {testStatus === 'success' && (
            <span className="text-success text-xs font-medium mr-1">{t('event_form.test_action_success')}</span>
          )}
          {testStatus === 'error' && (
            <span className="text-error text-xs font-medium mr-1" title={testError || ''}>{t('event_form.test_action_error')}</span>
          )}
          <button
            type="button"
            className={`btn btn-ghost btn-sm ${
              testStatus === 'success' ? 'text-success' :
              testStatus === 'error' ? 'text-error' :
              'text-info'
            }`}
            onClick={handleTestAction}
            disabled={testStatus === 'loading' || !!validationError}
            title={t('event_form.test_action')}
          >
            {testStatus === 'loading' ? (
              <span className="loading loading-spinner loading-xs"></span>
            ) : (
              <FaPlay className="w-3 h-3" />
            )}
          </button>
          {onRemove && (
            <button
              type="button"
              className="btn btn-ghost btn-sm text-error"
              onClick={onRemove}
            >
              <FaTrash />
            </button>
          )}
        </div>
      </div>

      {validationError && (
        <NoticeCallout variant="error" className="mb-3" message={validationError} />
      )}

      {/* Action Type Selection */}
      <div className="form-control mb-3">
        <label className="label">
          <span className="label-text font-semibold">{t('event_form.action_type')}</span>
        </label>
        <Select
          value={actionType}
          onValueChange={(value) => onUpdate('action', value)}
        >
          <SelectTrigger className="w-full">
            <SelectValue placeholder={t('event_form.action_type')}>
              {(val: string | null) => {
                if (!val) return t('event_form.action_type');
                const typeKey = `actions.type_${val}`;
                const translated = t(typeKey);
                const label = translated !== typeKey
                  ? translated
                  : val.split('_').map(w => w.charAt(0).toUpperCase() + w.slice(1)).join(' ');
                return (
                  <span className="flex items-center gap-2">
                    {getActionTypeIcon(val)}
                    {label}
                  </span>
                );
              }}
            </SelectValue>
          </SelectTrigger>
          <SelectContent>
            {actionTypeOptions.map((opt: string) => {
              const typeKey = `actions.type_${opt}`;
              const translated = t(typeKey);
              const label = translated !== typeKey
                ? translated
                : opt.split('_').map(word => word.charAt(0).toUpperCase() + word.slice(1)).join(' ');
              // Nothing to point this action at yet: say so here rather than
              // let the pick lead to an empty list.
              const unavailable = targetsExist[opt] === false && actionType !== opt;
              return (
                <SelectItem key={opt} value={opt} disabled={unavailable}>
                  <span className="flex items-center gap-2">
                    {getActionTypeIcon(opt)}
                    {label}
                    {unavailable && (
                      <span className="text-xs text-base-content/60">— {t('actions.type_none_defined')}</span>
                    )}
                  </span>
                </SelectItem>
              );
            })}
          </SelectContent>
        </Select>
      </div>

      {/* Cover Action (local) */}
      {actionType === 'cover' && (
        <CoverAction
          action={action}
          onUpdate={onUpdate}
          t={t}
          allCovers={covers}
          allAreas={allAreas}
          actionCoverOptions={actionCoverOptions}
          savedCovers={coversSaved}
          isCoverSaved={isCoverSaved}
          preferredArea={preferredArea}
          zigbeeCandidates={coverCandidates}
          deviceCandidates={deviceCoverCandidates}
          takenIds={takenIds}
        />
      )}

      {/* Output Action (local) */}
      {actionType === 'output' && (
        <OutputAction
          action={action}
          onUpdate={onUpdate}
          t={t}
          allOutputs={allOutputs}
          allOutputGroups={allOutputGroups}
          allAreas={allAreas}
          actionOutputOptions={actionOutputOptions}
          savedOutputs={savedOutputs}
          savedOutputGroups={savedOutputGroups}
          preferredArea={preferredArea}
          allRemoteDevices={allRemoteDevices}
          zigbeeBridges={zigbeeBridges}
        />
      )}

      {/* Virtual switch action — sets a flag other conditions read. */}
      {actionType === 'virtual_switch' && (
        <VirtualSwitchAction
          action={action}
          onUpdate={onUpdate}
          t={t}
          allVirtualSwitches={allVirtualSwitches}
          actionOutputOptions={actionOutputOptions}
        />
      )}

      {/* MQTT Action */}
      {actionType === 'mqtt' && (
        <MqttAction
          action={action}
          onUpdate={onUpdate}
          t={t}
        />
      )}

      {/* Duration thresholds - only for long press actions, hidden when repeat is enabled */}
      {isLongPress && !hasRepeat && holdTimeUnknown && (
        <p className="text-sm text-base-content/60 mb-3">{t('event_form.hold_time_unknown')}</p>
      )}
      {isLongPress && !hasRepeat && !holdTimeUnknown && (
        <div className="form-control mb-3">
          {/* Wraps: the hint is a sentence, and in a narrow column (Teach
              Mode, the quick action) it pushed the card into a sideways scroll. */}
          <label className="label flex-wrap gap-x-2 gap-y-0.5">
            <span className="label-text font-medium">{t('event_form.duration_thresholds')}</span>
            <span className="label-text-alt whitespace-normal">{t('event_form.duration_thresholds_hint')}</span>
          </label>
          <div className="flex gap-2">
            <div className="flex-1">
              <NumericInput
                placeholder={t('event_form.min_duration_ms')}
                value={action.min_duration || ''}
                onChange={(v) => onUpdate('min_duration', v === '' ? undefined : v)}
                min={0}
              />
            </div>
            <div className="flex-1">
              <NumericInput
                placeholder={t('event_form.max_duration_ms')}
                value={action.max_duration || ''}
                onChange={(v) => onUpdate('max_duration', v === '' ? undefined : v)}
                min={0}
              />
            </div>
          </div>
          {inputSource === 'mqtt' && (
            <p className="text-sm text-base-content/60 mt-1">{t('event_form.hold_time_told')}</p>
          )}
        </div>
      )}

      {/* Repeat on hold - only for long press actions, hidden when duration thresholds or a delay are set */}
      {isLongPress && !hasDurationThresholds && !action.delay && (
        <div className="form-control mb-3">
          <label className="label cursor-pointer justify-start gap-3 whitespace-normal">
            <input
              type="checkbox"
              className="checkbox checkbox-primary"
              checked={action.repeat || false}
              onChange={(e) => {
                onUpdate('repeat', e.target.checked || undefined);
                if (!e.target.checked) {
                  onUpdate('repeat_interval', undefined);
                }
              }}
            />
            <div>
              <span className="label-text font-medium">{t('event_form.repeat_on_hold')}</span>
              <p className="label-text-alt text-xs opacity-70">{t('event_form.repeat_on_hold_hint')}</p>
            </div>
          </label>
          {action.repeat && (
            <div className="mt-2">
              <SimpleTimePeriodInput
                value={action.repeat_interval ?? '800ms'}
                onChange={(val) => onUpdate('repeat_interval', val)}
                label={t('event_form.repeat_interval_ms')}
                minimum={200}
                allowedUnits={['ms', 's']}
              />
              <label className="label">
                <span className="label-text-alt text-xs">{t('event_form.repeat_interval_hint')}</span>
              </label>
            </div>
          )}
        </div>
      )}

      {/* Delay before execution — inputs (binary sensor and clicks) and virtual switches */}
      {showDelay && (
        <div className="form-control mb-3">
          <label className="label cursor-pointer justify-start gap-3 whitespace-normal">
            <input
              type="checkbox"
              className="checkbox checkbox-primary"
              checked={!!action.delay}
              onChange={(e) => {
                if (!e.target.checked) {
                  onUpdate('__batch', { delay: undefined, delay_cancel_on: undefined });
                } else if (isBinary) {
                  onUpdate('__batch', { delay: '2min', delay_cancel_on: [clickType === 'released' ? 'pressed' : 'released'] });
                } else {
                  onUpdate('delay', '2s');
                }
              }}
            />
            <div>
              <span className="label-text font-medium">{t('actions.delay_execution')}</span>
              <p className="label-text-alt text-xs opacity-70">
                {t(isBinary ? 'actions.delay_execution_hint' : delayFor === 'virtual_switch' ? 'actions.delay_switch_hint' : 'actions.delay_click_hint')}
              </p>
            </div>
          </label>
          {action.delay && (
            <div className="mt-2 ml-8 space-y-3">
              <SimpleTimePeriodInput
                value={action.delay}
                onChange={(val) => onUpdate('delay', val)}
                label={t('actions.delay_time')}
                minimum={1}
                allowedUnits={['s', 'min']}
              />
              {delayCancelEvents.length > 0 && (
                <div>
                  <label className="label py-0">
                    <span className="label-text text-sm font-medium">{t('actions.delay_cancel_on')}</span>
                  </label>
                  <p className="text-xs opacity-60 mb-2 ml-1">{t('actions.delay_cancel_on_hint')}</p>
                  <div className="flex flex-wrap gap-2 ml-1">
                    {delayCancelEvents.map((evt) => (
                      <label key={evt} className="label cursor-pointer gap-1.5 p-0">
                        <input
                          type="checkbox"
                          className="checkbox checkbox-xs checkbox-primary"
                          checked={(action.delay_cancel_on || []).includes(evt)}
                          onChange={(e) => {
                            const current: string[] = action.delay_cancel_on || [];
                            const updated = e.target.checked
                              ? [...current, evt]
                              : current.filter((v: string) => v !== evt);
                            onUpdate('delay_cancel_on', updated.length > 0 ? updated : undefined);
                          }}
                        />
                        <span className="label-text text-xs">
                          {isBinary ? t(`actions.event_${evt}`) : t(`quick_action.click_types.${evt}`)}
                        </span>
                      </label>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Conditions — available for all action types */}
      <ActionConditions
        action={action}
        onUpdate={onUpdate}
        t={t}
        allOutputs={allOutputs}
        // Groups named as above, their members on other devices counted.
        allCovers={covers.slice(0, allCovers.length)}
        allBinarySensors={allBinarySensors}
        allRemoteInputs={allRemoteInputs}
        allVirtualSwitches={allVirtualSwitches}
        allAreas={allAreas}
        showValidation={showValidation}
        excludeEntityId={excludeEntityId}
      />

    </div>
  );
};

export default ActionFields;

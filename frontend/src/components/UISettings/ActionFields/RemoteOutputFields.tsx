import React from 'react';
import { FaPlus, FaTrash } from 'react-icons/fa';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { rgbToHex, hexToRgb, formatActionLabel, getDeviceEntities } from './helpers';
import SimpleTimePeriodInput from '../widgets/SimpleTimePeriodInput';
import type { ESPHomeLightEntity } from '@/types/config';
import type { ActionDef, ActionUpdate, RemoteDevice, RemoteOutputFieldsProps, RemoteOutputEntity } from './types';

const STEP_BRIGHTNESS_ACTIONS = ['BRIGHTNESS_UP', 'BRIGHTNESS_DOWN', 'BRIGHTNESS_UP_CYCLE', 'BRIGHTNESS_DOWN_CYCLE'];
// ON/OFF-only actions (no brightness/color/cycle support)
const ON_OFF_ACTIONS = ['TOGGLE', 'ON', 'OFF'];
// A light of another boneIO Black, over CAN or its API: brightness, no colour or presets
const BLACK_LIGHT_ACTIONS = [...ON_OFF_ACTIONS, 'SET_BRIGHTNESS', ...STEP_BRIGHTNESS_ACTIONS];

/** Entity kinds that take more than ON/OFF. Plain MQTT outputs have no `_type`. */
const FULL_CONTROL_TYPES: ReadonlyArray<RemoteOutputEntity['_type']> = ['light', 'wled_main', 'wled_segment'];

/**
 * The command and light fields of an output action whose target is a remote
 * output: what that output takes, as its device reports it. A switch or a
 * plain MQTT output takes ON/OFF/TOGGLE only; an ESPHome light, a WLED segment
 * or a light of another boneIO Black that dims take more.
 */
const RemoteOutputFields: React.FC<RemoteOutputFieldsProps> = ({
  action,
  onUpdate,
  t,
  remoteDevice: selectedDevice,
  entityId,
  actionOutputOptions,
  zigbeeEntity,
}) => {
  const allEntities = getDeviceEntities(selectedDevice);
  const selectedEntity = allEntities.find((o) => o.id === entityId);

  const isEspHome = selectedDevice?.protocol === 'esphome_api';
  const isWled = selectedDevice?.protocol === 'wled';

  // ESPHome light detection
  const lights: ESPHomeLightEntity[] = selectedDevice?.esphome_api?.lights || [];
  const selectedLight = lights.find((l) => l.id === entityId);
  const isLight = isEspHome && selectedLight;

  // A Zigbee light that dims takes a brightness with ON; steps, SET_BRIGHTNESS
  // and colour temperature do not reach the bulb from an action, so they are not offered.
  const isZigbeeDimmer = zigbeeEntity?.kind === 'light' && !!zigbeeEntity.features?.includes('brightness');
  const reported = selectedEntity && !selectedEntity._type ? selectedEntity : undefined;
  const overApi = selectedDevice?.protocol === 'boneio_api';
  const isBlackLight = (selectedDevice?.protocol === 'can' && reported?.type === 'led')
    || (overApi && reported?.type === 'light' && !!reported.supports_brightness);

  // What the entity takes, as its device reported it; a device that has not
  // reported yet is offered the full list rather than nothing.
  const filteredActionOptions = ((): string[] => {
    if (isBlackLight || (overApi && !reported)) return actionOutputOptions.filter((o: string) => BLACK_LIGHT_ACTIONS.includes(o));
    // Every other Zigbee target (switch, plain light, thermostat head) is on or off.
    if (selectedDevice?.protocol === 'zigbee2mqtt') return actionOutputOptions.filter((o: string) => ON_OFF_ACTIONS.includes(o));
    if (!selectedEntity) return actionOutputOptions;
    const entityType = selectedEntity._type;
    const onOffOnly = entityType === 'switch'
      || (entityType === 'light' && !selectedLight?.supports_brightness)
      || !FULL_CONTROL_TYPES.includes(entityType);
    return onOffOnly ? actionOutputOptions.filter((o: string) => ON_OFF_ACTIONS.includes(o)) : actionOutputOptions;
  })();

  // Default action is TOGGLE, but for a melody left from a buzzer
  const effectiveAction = action.action_output || (action.melody ? 'ON' : 'TOGGLE');

  return (
    <>
      {/* Output Action Selection */}
      <div className="form-control mb-3">
        <label className="label">
          <span className="label-text font-medium">{t('event_form.output_action')}</span>
        </label>
        <Select
          value={effectiveAction}
          onValueChange={(value) => onUpdate('__batch', { action_output: value, ...(value !== 'ON' && { melody: undefined }) })}
        >
          <SelectTrigger className="w-full">
            <SelectValue placeholder="Select action..." />
          </SelectTrigger>
          <SelectContent>
            {filteredActionOptions.map((option: string) => (
              <SelectItem key={option} value={option}>
                {formatActionLabel(option, t)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {/* ESPHome Light Controls (for non-cycle actions) */}
      {isLight && !['CYCLE_COLOR', 'CYCLE_PRESET'].includes(effectiveAction) && (
        <EspHomeLightControls
          action={action}
          onUpdate={onUpdate}
          t={t}
          selectedLight={selectedLight}
          effectiveAction={effectiveAction}
        />
      )}

      {/* Zigbee bulb that dims: a brightness to switch on at */}
      {isZigbeeDimmer && effectiveAction === 'ON' && (
        <BrightnessControl action={action} onUpdate={onUpdate} t={t} />
      )}

      {/* A light of another boneIO Black: brightness for on / set, a step for up / down */}
      {isBlackLight && ['ON', 'TOGGLE', 'SET_BRIGHTNESS'].includes(effectiveAction) && (
        <BrightnessControl action={action} onUpdate={onUpdate} t={t} />
      )}
      {isBlackLight && STEP_BRIGHTNESS_ACTIONS.includes(effectiveAction) && (
        <BrightnessStepControl action={action} onUpdate={onUpdate} t={t} />
      )}

      {/* WLED Controls (for non-cycle actions) */}
      {isWled && !['CYCLE_COLOR', 'CYCLE_PRESET'].includes(effectiveAction) && (
        <WledControls
          action={action}
          onUpdate={onUpdate}
          t={t}
          selectedDevice={selectedDevice}
          effectiveAction={effectiveAction}
        />
      )}

      {/* Cycle Color Control */}
      {effectiveAction === 'CYCLE_COLOR' && (isLight || isWled) && (
        <CycleColorControl action={action} onUpdate={onUpdate} t={t} />
      )}

      {/* Cycle Preset Control */}
      {effectiveAction === 'CYCLE_PRESET' && (isLight || isWled) && (
        <CyclePresetControl
          action={action}
          onUpdate={onUpdate}
          t={t}
          selectedLight={selectedLight}
          selectedDevice={selectedDevice}
          isEspHome={!!isEspHome}
          isWled={!!isWled}
        />
      )}

      {/* Transition for cycle actions */}
      {['CYCLE_COLOR', 'CYCLE_PRESET'].includes(effectiveAction) && (isLight || isWled) && (
        <TransitionControl action={action} onUpdate={onUpdate} t={t} />
      )}
    </>
  );
};

/**
 * ESPHome Light Controls - brightness, color temp, RGB, transition.
 */
interface EspHomeLightControlsProps {
  action: ActionDef;
  onUpdate: ActionUpdate;
  t: (key: string) => string;
  selectedLight: ESPHomeLightEntity | undefined;
  effectiveAction: string;
}

const EspHomeLightControls: React.FC<EspHomeLightControlsProps> = ({
  action,
  onUpdate,
  t,
  selectedLight,
  effectiveAction,
}) => {
  const showBrightness = selectedLight?.supports_brightness && 
    ['ON', 'TOGGLE', 'SET_BRIGHTNESS'].includes(effectiveAction);
  const showStepBrightness = selectedLight?.supports_brightness && 
    STEP_BRIGHTNESS_ACTIONS.includes(effectiveAction);
  const showColorTemp = selectedLight?.supports_color_temp && 
    ['ON', 'TOGGLE'].includes(effectiveAction);
  const showRgb = (selectedLight?.supports_rgb || selectedLight?.supports_rgbw) && 
    ['ON', 'TOGGLE'].includes(effectiveAction);

  return (
    <>
      {showBrightness && (
        <BrightnessControl action={action} onUpdate={onUpdate} t={t} />
      )}
      
      {showStepBrightness && (
        <BrightnessStepControl action={action} onUpdate={onUpdate} t={t} />
      )}
      
      {showColorTemp && (
        <ColorTempControl 
          action={action} 
          onUpdate={onUpdate} 
          t={t}
          minMireds={selectedLight?.min_mireds || 153}
          maxMireds={selectedLight?.max_mireds || 500}
        />
      )}
      
      {showRgb && (
        <RgbControl action={action} onUpdate={onUpdate} t={t} />
      )}
      
      <TransitionControl action={action} onUpdate={onUpdate} t={t} />
    </>
  );
};

/**
 * WLED Controls - brightness, RGB, effects, palettes, speed, intensity, transition.
 */
interface WledControlsProps {
  action: ActionDef;
  onUpdate: ActionUpdate;
  t: (key: string) => string;
  selectedDevice: RemoteDevice | undefined;
  effectiveAction: string;
}

const WledControls: React.FC<WledControlsProps> = ({
  action,
  onUpdate,
  t,
  selectedDevice,
  effectiveAction,
}) => {
  const showBrightness = ['ON', 'TOGGLE', 'SET_BRIGHTNESS'].includes(effectiveAction);
  const showStepBrightness = STEP_BRIGHTNESS_ACTIONS.includes(effectiveAction);
  const showRgb = ['ON', 'TOGGLE'].includes(effectiveAction);

  return (
    <>
      {showBrightness && (
        <BrightnessControl action={action} onUpdate={onUpdate} t={t} />
      )}

      {showStepBrightness && (
        <BrightnessStepControl action={action} onUpdate={onUpdate} t={t} />
      )}
      
      {showRgb && (
        <RgbControl action={action} onUpdate={onUpdate} t={t} />
      )}
      
      {/* WLED Effect selector */}
      {selectedDevice?.wled?.effects && selectedDevice.wled.effects.length > 0 && ['ON', 'TOGGLE'].includes(effectiveAction) && (
        <div className="form-control mb-3">
          <label className="label cursor-pointer justify-start gap-2 pb-1">
            <input
              type="checkbox"
              className="checkbox checkbox-sm checkbox-secondary"
              checked={action.effect !== undefined}
              onChange={(e) => onUpdate('effect', e.target.checked ? 0 : undefined)}
            />
            <span className="label-text font-medium">{t('event_form.wled_effect') || 'Effect'}</span>
          </label>
          {action.effect !== undefined && (
            <div className="pl-7">
              <select
                className="select select-bordered w-full"
                value={action.effect ?? 0}
                onChange={(e) => onUpdate('effect', parseInt(e.target.value))}
              >
                {selectedDevice.wled.effects.map((fx: { id: number; name: string }) => (
                  <option key={fx.id} value={fx.id}>{fx.name}</option>
                ))}
              </select>
            </div>
          )}
        </div>
      )}
      
      {/* WLED Palette selector */}
      {selectedDevice?.wled?.palettes && selectedDevice.wled.palettes.length > 0 && action.effect !== undefined && action.effect !== 0 && (
        <div className="form-control mb-3">
          <label className="label cursor-pointer justify-start gap-2 pb-1">
            <input
              type="checkbox"
              className="checkbox checkbox-sm checkbox-secondary"
              checked={action.palette !== undefined}
              onChange={(e) => onUpdate('palette', e.target.checked ? 0 : undefined)}
            />
            <span className="label-text font-medium">{t('event_form.wled_palette') || 'Color Palette'}</span>
          </label>
          {action.palette !== undefined && (
            <div className="pl-7">
              <select
                className="select select-bordered w-full"
                value={action.palette ?? 0}
                onChange={(e) => onUpdate('palette', parseInt(e.target.value))}
              >
                {selectedDevice.wled.palettes.map((pal: { id: number; name: string }) => (
                  <option key={pal.id} value={pal.id}>{pal.name}</option>
                ))}
              </select>
            </div>
          )}
        </div>
      )}
      
      {/* Effect Speed */}
      {action.effect !== undefined && action.effect !== 0 && (
        <div className="form-control mb-3">
          <label className="label cursor-pointer justify-start gap-2 pb-1">
            <input
              type="checkbox"
              className="checkbox checkbox-sm checkbox-secondary"
              checked={action.effect_speed !== undefined}
              onChange={(e) => onUpdate('effect_speed', e.target.checked ? 128 : undefined)}
            />
            <span className="label-text font-medium">{t('event_form.effect_speed') || 'Effect Speed'}</span>
            {action.effect_speed !== undefined && (
              <span className="label-text-alt ml-auto">{Math.round((action.effect_speed / 255) * 100)}%</span>
            )}
          </label>
          {action.effect_speed !== undefined && (
            <div className="pl-7">
              <input
                type="range"
                min="0"
                max="255"
                value={action.effect_speed}
                onChange={(e) => onUpdate('effect_speed', parseInt(e.target.value))}
                className="range range-secondary range-sm w-full"
              />
            </div>
          )}
        </div>
      )}
      
      {/* Effect Intensity */}
      {action.effect !== undefined && action.effect !== 0 && (
        <div className="form-control mb-3">
          <label className="label cursor-pointer justify-start gap-2 pb-1">
            <input
              type="checkbox"
              className="checkbox checkbox-sm checkbox-secondary"
              checked={action.effect_intensity !== undefined}
              onChange={(e) => onUpdate('effect_intensity', e.target.checked ? 128 : undefined)}
            />
            <span className="label-text font-medium">{t('event_form.effect_intensity') || 'Effect Intensity'}</span>
            {action.effect_intensity !== undefined && (
              <span className="label-text-alt ml-auto">{Math.round((action.effect_intensity / 255) * 100)}%</span>
            )}
          </label>
          {action.effect_intensity !== undefined && (
            <div className="pl-7">
              <input
                type="range"
                min="0"
                max="255"
                value={action.effect_intensity}
                onChange={(e) => onUpdate('effect_intensity', parseInt(e.target.value))}
                className="range range-secondary range-sm w-full"
              />
            </div>
          )}
        </div>
      )}
      
      <TransitionControl action={action} onUpdate={onUpdate} t={t} />
    </>
  );
};

/**
 * Reusable Brightness Control component.
 */
interface BrightnessControlProps {
  action: ActionDef;
  onUpdate: ActionUpdate;
  t: (key: string) => string;
}

const BrightnessControl: React.FC<BrightnessControlProps> = ({ action, onUpdate, t }) => (
  <div className="form-control mb-3">
    <label className="label cursor-pointer justify-start gap-2 pb-1">
      <input
        type="checkbox"
        className="checkbox checkbox-sm checkbox-primary"
        checked={action.brightness !== undefined}
        onChange={(e) => onUpdate('brightness', e.target.checked ? 255 : undefined)}
      />
      <span className="label-text font-medium">{t('event_form.brightness') || 'Brightness'}</span>
      {action.brightness !== undefined && (
        <span className="label-text-alt ml-auto">{Math.round((action.brightness / 255) * 100)}%</span>
      )}
    </label>
    {action.brightness !== undefined && (
      <div className="pl-7">
        <input
          type="range"
          min="1"
          max="255"
          value={action.brightness}
          onChange={(e) => onUpdate('brightness', parseInt(e.target.value))}
          className="range range-primary range-sm w-full"
        />
        <div className="w-full flex justify-between text-xs opacity-50">
          <span>1%</span>
          <span>50%</span>
          <span>100%</span>
        </div>
      </div>
    )}
  </div>
);

/**
 * WLED-specific Brightness Step Control component (1-50%).
 */
const BrightnessStepControl: React.FC<BrightnessControlProps> = ({ action, onUpdate, t }) => (
  <div className="form-control mb-3">
    <label className="label justify-start gap-2 pb-1">
      <span className="label-text font-medium">{t('event_form.brightness_step') || 'Brightness Step'}</span>
      <span className="label-text-alt ml-auto">{action.brightness_step ?? 10}%</span>
    </label>
    <div className="px-1">
      <input
        type="range"
        min="1"
        max="50"
        value={action.brightness_step ?? 10}
        onChange={(e) => {
          const val = parseInt(e.target.value);
          onUpdate('brightness_step', val === 10 ? undefined : val);
        }}
        className="range range-primary range-sm w-full"
      />
      <div className="w-full flex justify-between text-xs opacity-50 px-1">
        <span>1%</span>
        <span>25%</span>
        <span>50%</span>
      </div>
    </div>
  </div>
);

/**
 * Reusable Color Temperature Control component.
 */
interface ColorTempControlProps {
  action: ActionDef;
  onUpdate: ActionUpdate;
  t: (key: string) => string;
  minMireds: number;
  maxMireds: number;
}

const ColorTempControl: React.FC<ColorTempControlProps> = ({ action, onUpdate, t, minMireds, maxMireds }) => (
  <div className="form-control mb-3">
    <label className="label cursor-pointer justify-start gap-2 pb-1">
      <input
        type="checkbox"
        className="checkbox checkbox-sm checkbox-warning"
        checked={action.color_temp !== undefined}
        onChange={(e) => onUpdate('color_temp', e.target.checked ? minMireds : undefined)}
      />
      <span className="label-text font-medium">{t('event_form.color_temp') || 'Color Temperature'}</span>
      {action.color_temp !== undefined && (
        <span className="label-text-alt ml-auto">{action.color_temp} mireds</span>
      )}
    </label>
    {action.color_temp !== undefined && (
      <div className="pl-7">
        <input
          type="range"
          min={minMireds}
          max={maxMireds}
          value={action.color_temp}
          onChange={(e) => onUpdate('color_temp', parseInt(e.target.value))}
          className="range range-warning range-sm w-full"
        />
        <div className="w-full flex justify-between text-xs opacity-50">
          <span>{t('event_form.color_temp_cool') || 'Cool'}</span>
          <span>{t('event_form.color_temp_warm') || 'Warm'}</span>
        </div>
      </div>
    )}
  </div>
);

/**
 * Reusable RGB Color Control component.
 */
interface RgbControlProps {
  action: ActionDef;
  onUpdate: ActionUpdate;
  t: (key: string) => string;
}

const RgbControl: React.FC<RgbControlProps> = ({ action, onUpdate, t }) => (
  <div className="form-control mb-3">
    <label className="label cursor-pointer justify-start gap-2 pb-1">
      <input
        type="checkbox"
        className="checkbox checkbox-sm checkbox-accent"
        checked={action.rgb !== undefined}
        onChange={(e) => onUpdate('rgb', e.target.checked ? [255, 255, 255] : undefined)}
      />
      <span className="label-text font-medium">{t('event_form.rgb_color') || 'RGB Color'}</span>
      {action.rgb && (
        <span 
          className="w-6 h-6 rounded border border-base-300 ml-auto"
          style={{ backgroundColor: rgbToHex(action.rgb) }}
        />
      )}
    </label>
    {action.rgb && (
      <div className="pl-7 flex items-center gap-3">
        <input
          type="color"
          value={rgbToHex(action.rgb)}
          onChange={(e) => onUpdate('rgb', hexToRgb(e.target.value))}
          className="w-12 h-10 cursor-pointer rounded border-0"
        />
        <span className="text-sm opacity-70">
          RGB({action.rgb[0]}, {action.rgb[1]}, {action.rgb[2]})
        </span>
      </div>
    )}
  </div>
);

/**
 * Reusable Transition Control component using SimpleTimePeriodInput.
 */
interface TransitionControlProps {
  action: ActionDef;
  onUpdate: ActionUpdate;
  t: (key: string) => string;
}

const TransitionControl: React.FC<TransitionControlProps> = ({ action, onUpdate, t }) => {
  // Convert legacy float (seconds) to timeperiod string for backward compat
  const transitionValue = React.useMemo(() => {
    const val = action.transition;
    if (val === undefined || val === null) return '';
    if (typeof val === 'number') return val === 0 ? '' : `${val}s`;
    return val;
  }, [action.transition]);

  return (
    <div className="form-control mb-3">
      <SimpleTimePeriodInput
        label={t('event_form.transition') || 'Transition Time'}
        value={transitionValue}
        onChange={(val) => onUpdate('transition', val === '' || val === '0ms' || val === '0s' ? undefined : val)}
        maximum={60000}
        allowedUnits={['ms', 's']}
      />
    </div>
  );
};

/**
 * Cycle Color Control - manage a list of RGB colors to cycle through.
 */
interface CycleColorControlProps {
  action: ActionDef;
  onUpdate: ActionUpdate;
  t: (key: string) => string;
}

const CycleColorControl: React.FC<CycleColorControlProps> = ({ action, onUpdate, t }) => {
  const colors: number[][] = action.colors || [];

  const addColor = () => {
    const defaultColors = [
      [255, 0, 0], [0, 255, 0], [0, 0, 255],
      [255, 255, 0], [255, 0, 255], [0, 255, 255],
      [255, 128, 0], [128, 0, 255], [255, 255, 255],
    ];
    const newColor = defaultColors[colors.length % defaultColors.length];
    onUpdate('colors', [...colors, newColor]);
  };

  const updateColor = (index: number, rgb: number[]) => {
    const updated = [...colors];
    updated[index] = rgb;
    onUpdate('colors', updated);
  };

  const removeColor = (index: number) => {
    onUpdate('colors', colors.filter((_, i) => i !== index));
  };

  return (
    <div className="form-control mb-3">
      <label className="label">
        <span className="label-text font-medium">{t('event_form.cycle_colors')}</span>
      </label>
      <p className="text-xs opacity-60 mb-2">{t('event_form.cycle_colors_hint')}</p>

      {colors.length === 0 && (
        <div className="text-sm opacity-50 italic mb-2">{t('event_form.cycle_no_colors')}</div>
      )}

      <div className="flex flex-wrap gap-2 mb-2">
        {colors.map((color, idx) => (
          <div key={idx} className="flex items-center gap-1 bg-base-200 rounded-lg px-2 py-1">
            <span className="text-xs font-mono opacity-60 mr-1">{idx + 1}</span>
            <input
              type="color"
              value={rgbToHex(color)}
              onChange={(e) => updateColor(idx, hexToRgb(e.target.value))}
              className="w-8 h-8 cursor-pointer rounded border-0 p-0"
            />
            <button
              type="button"
              className="btn btn-ghost btn-xs text-error"
              onClick={() => removeColor(idx)}
            >
              <FaTrash size={10} />
            </button>
          </div>
        ))}
      </div>

      <button
        type="button"
        className="btn btn-outline btn-sm gap-1"
        onClick={addColor}
      >
        <FaPlus size={10} />
        {t('event_form.cycle_add_color')}
      </button>
    </div>
  );
};

/**
 * Cycle Preset Control - manage a list of effects/presets to cycle through.
 * For ESPHome: effect names (strings) from discovered light effects.
 * For WLED: effect IDs (numbers) from discovered WLED effects.
 */
interface CyclePresetControlProps {
  action: ActionDef;
  onUpdate: ActionUpdate;
  t: (key: string) => string;
  selectedLight: ESPHomeLightEntity | undefined;
  selectedDevice: RemoteDevice | undefined;
  isEspHome: boolean;
  isWled: boolean;
}

const CyclePresetControl: React.FC<CyclePresetControlProps> = ({
  action, onUpdate, t, selectedLight, selectedDevice, isEspHome, isWled,
}) => {
  const presets: (string | number)[] = action.presets || [];

  // Get available effects based on device type
  const availableEffects: { id: string | number; name: string }[] = React.useMemo(() => {
    if (isEspHome && selectedLight?.effects) {
      return selectedLight.effects
        .filter((e: string) => e)
        .map((e: string) => ({ id: e, name: e === 'None' ? `None (${t('event_form.static_color') || 'Static'})` : e }));
    }
    if (isWled && selectedDevice?.wled?.effects) {
      return selectedDevice.wled.effects.map((fx: { id: number; name: string }) => ({
        id: fx.id,
        name: fx.name,
      }));
    }
    return [];
  }, [isEspHome, isWled, selectedLight, selectedDevice]);

  const addPreset = (value: string | number) => {
    if (!presets.includes(value)) {
      onUpdate('presets', [...presets, value]);
    }
  };

  const removePreset = (index: number) => {
    onUpdate('presets', presets.filter((_, i) => i !== index));
  };

  const movePreset = (index: number, direction: -1 | 1) => {
    const newIndex = index + direction;
    if (newIndex < 0 || newIndex >= presets.length) return;
    const updated = [...presets];
    [updated[index], updated[newIndex]] = [updated[newIndex], updated[index]];
    onUpdate('presets', updated);
  };

  const getPresetName = (preset: string | number): string => {
    const found = availableEffects.find(e => e.id === preset);
    return found ? found.name : String(preset);
  };

  return (
    <div className="form-control mb-3">
      <label className="label">
        <span className="label-text font-medium">{t('event_form.cycle_presets')}</span>
      </label>
      <p className="text-xs opacity-60 mb-2">{t('event_form.cycle_presets_hint')}</p>

      {presets.length === 0 && (
        <div className="text-sm opacity-50 italic mb-2">{t('event_form.cycle_no_presets')}</div>
      )}

      {presets.length > 0 && (
        <div className="space-y-1 mb-2">
          {presets.map((preset, idx) => (
            <div key={idx} className="flex items-center gap-2 bg-base-200 rounded-lg px-3 py-1.5">
              <span className="text-xs font-mono opacity-60 w-5">{idx + 1}.</span>
              <span className="text-sm flex-1">{getPresetName(preset)}</span>
              <div className="flex gap-0.5">
                <button
                  type="button"
                  className="btn btn-ghost btn-xs"
                  onClick={() => movePreset(idx, -1)}
                  disabled={idx === 0}
                >
                  ▲
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-xs"
                  onClick={() => movePreset(idx, 1)}
                  disabled={idx === presets.length - 1}
                >
                  ▼
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-xs text-error"
                  onClick={() => removePreset(idx)}
                >
                  <FaTrash size={10} />
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      {availableEffects.length > 0 ? (
        <div className="flex gap-2">
          <select
            className="select select-bordered select-sm flex-1"
            defaultValue=""
            onChange={(e) => {
              const val = e.target.value;
              if (!val) return;
              // WLED effects are numeric IDs
              const parsed = isWled ? parseInt(val) : val;
              addPreset(parsed);
              e.target.value = '';
            }}
          >
            <option value="">{t('event_form.cycle_add_preset')}</option>
            {availableEffects
              .filter(fx => !presets.includes(fx.id))
              .map((fx) => (
                <option key={String(fx.id)} value={String(fx.id)}>{fx.name}</option>
              ))}
          </select>
        </div>
      ) : (
        <div className="text-xs text-warning">
          {isEspHome
            ? 'No effects found on this light. Re-discover the device to load effects.'
            : 'No effects available. Re-discover the device to load effects.'}
        </div>
      )}
    </div>
  );
};

export default RemoteOutputFields;

import React, { useState } from 'react';
import SimpleTimePeriodInput from './widgets/SimpleTimePeriodInput';
import { NumericInput } from '@/components/ui/NumericInput';
import AreaSelect from './widgets/AreaSelect';
import SettingsToggleGroup from './widgets/SettingsToggleGroup';
import OutputSelectDropdown from './OutputSelectDropdown';
import { sanitizeId } from './helpers/idValidation';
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
import type { CoverFormData } from './helpers/coverHelpers';
import type { OutputConfigEntry } from './helpers/thermostatHelpers';
import { coverTypeBadge } from './helpers/outputPicker';

/** Nested JSON Schema shape for cover section. */
interface CoverSchemaData {
  items?: {
    properties?: {
      platform?: { enum?: string[] };
      device_class?: { enum?: string[] };
    };
  };
}

interface CoverFormProps {
  data: CoverFormData;
  onChange: (data: CoverFormData) => void;
  schema?: CoverSchemaData;
  allOutputs?: OutputConfigEntry[];
  allAreas?: AreaOption[];
}

/** The eight directions a window is usually described by, in degrees from north. */
const COMPASS: [string, number][] = [
  ['n', 0], ['ne', 45], ['e', 90], ['se', 135], ['s', 180], ['sw', 225], ['w', 270], ['nw', 315],
];

const CoverForm: React.FC<CoverFormProps> = ({ 
  data, 
  onChange, 
  schema,
  allOutputs = [],
  allAreas = []
}) => {
  const { t } = useTranslation();
  const [activeTab, setActiveTab] = useState<'basic' | 'sun' | 'advanced'>('basic');
  const [customFacade, setCustomFacade] = useState(false);

  const platformOptions = schema?.items?.properties?.platform?.enum || ['time_based', 'venetian'];
  const deviceClassOptions = schema?.items?.properties?.device_class?.enum || [
    'awning', 'blind', 'curtain', 'damper', 'door', 'garage', 'gate', 'shade', 'shutter', 'window'
  ];

  const updateField = (field: keyof CoverFormData, value: CoverFormData[keyof CoverFormData]) => {
    const newData = { ...data, [field]: value };
    
    // Clean up platform-specific fields when platform changes
    if (field === 'platform') {
      if (value !== 'venetian') {
        // Remove tilt-specific fields when not venetian
        delete newData.tilt_duration;
        delete newData.tilt_restore_after_close;
      }
    }
    
    onChange(newData);
  };

  const selectedPlatform = data.platform || 'time_based';
  const showTiltDuration = selectedPlatform === 'venetian';

  return (
    <div className="space-y-4">
      <TabsBox
        name="cover_tabs"
        activeTab={activeTab}
        onTabChange={(tabId) => setActiveTab(tabId as 'basic' | 'sun' | 'advanced')}
        tabs={[
          {
            id: 'basic',
            label: t('settings.basic_settings'),
            content: (
              <div className="space-y-4">
                {/* Display Name */}
                <div className="form-control">
                  <label className="label">
                    <span className="label-text font-medium">{t('outputs.display_name')}</span>
                  </label>
                  <input
                    type="text"
                    className="input w-full"
                    value={data.name || ''}
                    onChange={(e) => updateField('name', e.target.value)}
                    placeholder={t('sensors.cover_name_placeholder')}
                  />
                  <label className="label">
                    <span className="label-text-alt text-info">
                      {t('common.optional')}
                    </span>
                  </label>
                </div>

                {/* ID */}
                <div className="form-control">
                  <label className="label">
                    <span className="label-text font-medium">{t('outputs.id')}</span>
                  </label>
                  <input
                    type="text"
                    className="input w-full"
                    value={data.id || ''}
                    onChange={(e) => updateField('id', sanitizeId(e.target.value))}
                    placeholder={t('sensors.id_hint')}
                  />
                  <label className="label">
                    <span className="label-text-alt text-info">
                      {t('modbus.technical_id')}
                      {!data.id && data.open_relay && data.close_relay && (
                        <span className="block mt-1">
                          {t('modbus.will_be')}: <code className="bg-base-300 px-1 rounded">cover_{data.open_relay}_{data.close_relay}</code>
                        </span>
                      )}
                    </span>
                  </label>
                </div>

                {/* Area / Room */}
                <AreaSelect
                  value={data.area}
                  onChange={(v) => updateField('area', v)}
                  areas={allAreas}
                />

                {/* Platform */}
                <div className="form-control">
                  <label className="label">
                    <span className="label-text font-medium">{t('covers.platform')} *</span>
                  </label>
                  <Select
                    value={selectedPlatform}
                    onValueChange={(value) => updateField('platform', value)}
                  >
                    <SelectTrigger className="w-full">
                      <SelectValue placeholder={t('covers.select_platform')} />
                    </SelectTrigger>
                    <SelectContent>
                      {platformOptions.map((platform: string) => (
                        <SelectItem key={platform} value={platform}>
                          {coverTypeBadge(t, platform === 'venetian').badge}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <label className="label">
                    <span className="label-text-alt text-info">
                      {selectedPlatform === 'time_based' && t('covers.platform_time_based')}
                      {selectedPlatform === 'venetian' && t('covers.platform_venetian')}
                    </span>
                  </label>
                </div>

                {/* Open Relay */}
                <div className="form-control">
                  <label className="label">
                    <span className="label-text font-medium">{t('covers.open_relay')} *</span>
                  </label>
                  <OutputSelectDropdown
                    value={data.open_relay || ''}
                    onChange={(value: string) => updateField('open_relay', value)}
                    allOutputs={allOutputs.filter((output: OutputConfigEntry) => {
                      if (!output || typeof output !== 'object') return false;
                      if (!(output.id || output.boneio_output)) return false;
                      // Accept outputs marked as 'cover' or 'none' (potential cover relays).
                      // Also accept outputs without output_type (may be absent during reload).
                      const ot = output.output_type?.toLowerCase();
                      return !ot || ot === 'cover' || ot === 'none';
                    })}
                    allAreas={allAreas}
                    placeholder={t('covers.select_relay')}
                    excludeIds={data.close_relay ? [data.close_relay] : []}
                  />
                  <label className="label">
                    <span className="label-text-alt text-info">
                      {t('covers.open_relay_hint')}
                    </span>
                  </label>
                </div>

                {/* Close Relay */}
                <div className="form-control">
                  <label className="label">
                    <span className="label-text font-medium">{t('covers.close_relay')} *</span>
                  </label>
                  <OutputSelectDropdown
                    value={data.close_relay || ''}
                    onChange={(value: string) => updateField('close_relay', value)}
                    allOutputs={allOutputs.filter((output: OutputConfigEntry) => {
                      if (!output || typeof output !== 'object') return false;
                      if (!(output.id || output.boneio_output)) return false;
                      const ot = output.output_type?.toLowerCase();
                      return !ot || ot === 'cover' || ot === 'none';
                    })}
                    allAreas={allAreas}
                    placeholder={t('covers.select_relay')}
                    excludeIds={data.open_relay ? [data.open_relay] : []}
                  />
                  <label className="label">
                    <span className="label-text-alt text-info">
                      {t('covers.close_relay_hint')}
                    </span>
                  </label>
                </div>

                {/* Open Time */}
                <SimpleTimePeriodInput
                  value={data.open_time || ''}
                  onChange={(value: string) => updateField('open_time', value)}
                  label={t('covers.open_time')}
                  required={true}
                  minimum={1000}
                />

                {/* Close Time */}
                <SimpleTimePeriodInput
                  value={data.close_time || ''}
                  onChange={(value: string) => updateField('close_time', value)}
                  label={t('covers.close_time')}
                  required={true}
                  minimum={1000}
                />

                {/* Actuator Activation Duration */}
                <div>
                  <SimpleTimePeriodInput
                    // '0ms' rather than '' so the unit starts at ms — typing 200 must
                    // not save 200 seconds of relay time on every movement.
                    value={data.actuator_activation_duration || '0ms'}
                    onChange={(value: string) => updateField('actuator_activation_duration', value)}
                    label={t('covers.actuator_duration')}
                    required={false}
                    minimum={0}
                    maximum={5000}
                  />
                  <label className="label">
                    <span className="label-text-alt text-info">
                      {t('covers.actuator_duration_hint')}
                    </span>
                  </label>
                </div>

                {/* Tilt Duration - only for venetian */}
                {showTiltDuration && (
                  <>
                    <SimpleTimePeriodInput
                      value={data.tilt_duration || ''}
                      onChange={(value: string) => updateField('tilt_duration', value)}
                      label={t('covers.tilt_duration')}
                      required={false}
                      minimum={10}
                    />

                    {/* Tilt Restore After Close */}
                    <SettingsToggleGroup
                      items={[
                        {
                          key: 'tilt_restore_after_close',
                          label: t('covers.tilt_restore'),
                          description: t('covers.tilt_restore_hint'),
                          checked: data.tilt_restore_after_close || false,
                          onChange: (checked) => updateField('tilt_restore_after_close', checked),
                        },
                      ]}
                    />
                  </>
                )}

              </div>
            ),
          },
          {
            id: 'sun',
            label: t('covers.facade_tab'),
            content: (
              <div className="space-y-4">
                <p className="text-sm text-base-content/70">{t('covers.facade_intro')}</p>
                <div className="form-control">
                  <label className="label">
                    <span className="label-text font-medium">{t('covers.facade_azimuth')}</span>
                  </label>
                  <div className="flex flex-wrap items-center gap-2">
                    <Select
                      value={
                        customFacade || (data.facade_azimuth !== undefined
                          && !COMPASS.some(([, deg]) => deg === data.facade_azimuth))
                          ? '_custom_'
                          : data.facade_azimuth === undefined ? '_none_' : String(data.facade_azimuth)
                      }
                      onValueChange={(value) => {
                        setCustomFacade(value === '_custom_');
                        if (value === '_none_') updateField('facade_azimuth', undefined);
                        else if (value !== '_custom_') updateField('facade_azimuth', Number(value));
                      }}
                    >
                      <SelectTrigger className="w-full sm:w-64">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="_none_">{t('covers.facade_none')}</SelectItem>
                        {COMPASS.map(([key, deg]) => (
                          <SelectItem key={key} value={String(deg)}>
                            {t(`covers.facade_${key}`)} ({deg}°)
                          </SelectItem>
                        ))}
                        <SelectItem value="_custom_">{t('covers.facade_custom')}</SelectItem>
                      </SelectContent>
                    </Select>
                    {(customFacade || data.facade_azimuth !== undefined) && (
                      <div className="flex items-center gap-2">
                        <NumericInput
                          value={data.facade_azimuth ?? ''}
                          onChange={(v) => updateField('facade_azimuth', v === '' ? undefined : v)}
                          min={0}
                          max={359}
                          className="w-24 min-h-12"
                        />
                        <span className="text-base-content/70">°</span>
                      </div>
                    )}
                  </div>
                  <label className="label">
                    <span className="label-text-alt text-info">{t('covers.facade_azimuth_hint')}</span>
                  </label>
                </div>
                {data.facade_azimuth !== undefined && (
                  <div className="form-control">
                    <label className="label">
                      <span className="label-text font-medium">{t('covers.facade_min_elevation')}</span>
                    </label>
                    <div className="flex items-center gap-2">
                      <NumericInput
                        value={data.facade_min_elevation ?? 0}
                        onChange={(v) => updateField('facade_min_elevation', v === '' ? undefined : v)}
                        min={0}
                        max={45}
                        className="w-24 min-h-12"
                      />
                      <span className="text-base-content/70">°</span>
                    </div>
                    <label className="label">
                      <span className="label-text-alt text-info">{t('covers.facade_min_elevation_hint')}</span>
                    </label>
                  </div>
                )}
              </div>
            ),
          },
          {
            id: 'advanced',
            label: t('settings.advanced_settings'),
            content: (
              <div className="space-y-4">
                {/* Endstop Overrun */}
                <div className="form-control">
                  <label className="label">
                    <span className="label-text font-medium">{t('covers.endstop_overrun')}</span>
                  </label>
                  <div className="flex items-center gap-2">
                    <NumericInput
                      value={data.endstop_overrun ?? 10}
                      onChange={(v) => updateField('endstop_overrun', v === '' ? undefined : v)}
                      min={0}
                      max={100}
                      className="flex-1 min-h-12"
                    />
                    <span className="text-base-content/70">%</span>
                  </div>
                  <label className="label">
                    <span className="label-text-alt text-info">
                      {t('covers.endstop_overrun_hint')}
                    </span>
                  </label>
                </div>

                {/* Direction Change Wait Time */}
                <div>
                  <SimpleTimePeriodInput
                    value={data.direction_change_wait_time || '500ms'}
                    onChange={(value: string) => updateField('direction_change_wait_time', value)}
                    label={t('covers.direction_change_wait')}
                    required={false}
                    minimum={0}
                    maximum={10000}
                  />
                  <label className="label">
                    <span className="label-text-alt text-info">
                      {t('covers.direction_change_wait_hint')}
                    </span>
                  </label>
                </div>

                {/* Device Class */}
                <div className="form-control">
                  <label className="label">
                    <span className="label-text font-medium">{t('covers.device_class')}</span>
                  </label>
                  <Select
                    value={data.device_class || '_none_'}
                    onValueChange={(value) => updateField('device_class', value === '_none_' ? undefined : value)}
                  >
                    <SelectTrigger className="w-full">
                      <SelectValue placeholder={t('inputs.none')} />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="_none_">{t('inputs.none')}</SelectItem>
                      {deviceClassOptions.map((deviceClass: string) => (
                        <SelectItem key={deviceClass} value={deviceClass}>
                          {deviceClass.toUpperCase()}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <label className="label">
                    <span className="label-text-alt text-info">
                      {t('covers.device_class_hint')}
                    </span>
                  </label>
                </div>

                {/* Restore State & Show in HA */}
                <SettingsToggleGroup
                  items={[
                    {
                      key: 'restore_state',
                      label: t('covers.restore_state'),
                      description: t('covers.restore_state_hint'),
                      checked: data.restore_state || false,
                      onChange: (checked) => updateField('restore_state', checked),
                    },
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
            ),
          },
        ]}
      />
    </div>
  );
};

export default CoverForm;

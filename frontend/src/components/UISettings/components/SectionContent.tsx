/**
 * SectionContent - Renders the appropriate form/widget for a configuration section.
 * Handles both array sections (ArrayTableWidget) and custom form sections.
 */
import { CONFIG_SAVED_ELSEWHERE, type SavedSections } from '@/components/canNodes';
import { useTranslation } from '@/hooks/useTranslation';
import { useMemo, useState, type ComponentProps } from 'react';
import { FaWandMagicSparkles } from 'react-icons/fa6';
import ArrayTableWidget from '../ArrayTableWidget';
import PresenceSimulationWizard from '../PresenceSimulationWizard';
import BoneIOForm from '../BoneIOForm';
import MqttSectionForm from '../MqttSectionForm';
import LoxUdpSectionForm from '../LoxUdpSectionForm';
import WebServerForm from '../WebServerForm';
import CANForm from '../CANForm';
import LoggerForm from '../LoggerForm';
import Mcp23017Form from '../Mcp23017Form';
import OledForm from '../OledForm';
import { ARRAY_SECTIONS, type ArraySectionType } from '../constants/sectionDefinitions';
import { SettingsPage, SettingsCard, NoticeCallout } from '../ui';
import { normalizeCovers } from '../helpers/coverUtils';
import { busIdsOf } from '../helpers/modbusBus';
import type { ConfigSection, SettingsFormData } from '../types/section';
import type { ConfigRecord } from '@/types/jsonSchema';
import type { CoverEntity } from '@/types/config';
import type { AutodiscoveredDevice } from '../tables/RemoteDeviceTable';
import ClientPermissionsForm from '../ClientPermissionsForm';
import UsageHistoryForm from '../UsageHistoryForm';
import RemoteDevicesScreen from '../RemoteDevicesScreen';
import { useWithLiveLists } from '@/hooks/useLiveLists';
import HaAreasImport from '../HaAreasImport';

interface SectionContentProps {
  activeSection: string;
  activeSectionData: ConfigSection;
  formData: SettingsFormData;
  originalData: SettingsFormData;
  /** Whether the section has edits not yet saved — the action bar's flag. */
  isDirty: boolean;
  schemaLoaded: boolean;
  editItemName?: string;
  /** A remote device to open a new remote_outputs/remote_inputs entry for (from the URL). */
  addItemFor?: string;
  onEditItemOpened?: () => void;
  /** A device to open, filled in, for adding (a link from the MCP add tool). */
  addDevice?: AutodiscoveredDevice;
  onSectionChange: (sectionName: string, data: unknown) => void;
  onSaveSection: (sectionName: string, data?: unknown) => Promise<boolean>;
  onLoxValidationChange?: (isValid: boolean) => void;
}

/**
 * Check if a section is an array section that uses ArrayTableWidget.
 */
function isArraySection(sectionName: string): sectionName is ArraySectionType {
  return ARRAY_SECTIONS.includes(sectionName as ArraySectionType);
}

/**
 * Sections whose form already draws its own cards.
 *
 * Everything else is a flat list of fields and gets wrapped in one card here,
 * so a schema-driven page looks like the hand-written pages next to it in the
 * sidebar instead of like naked controls on the page background.
 */
const SELF_CARDED_SECTIONS = new Set(['logger', 'mcp23017', 'oled']);

/**
 * Renders a loading spinner while schema is loading.
 */
function LoadingSpinner({ message }: { message: string }) {
  return (
    <div className="flex items-center justify-center h-64">
      <div className="flex flex-col items-center gap-4">
        <span className="loading loading-spinner loading-lg text-primary"></span>
        <p className="text-base-content/70">{message}</p>
      </div>
    </div>
  );
}

/** Sections whose forms pick from what remote devices have: in their actions, or as an output, a cover or an input. */
const DEVICE_PICKERS = [
  'local_inputs', 'remote_inputs', 'remote_outputs', 'output_group', 'cover_group', 'virtual_energy_sensor', 'template',
  'schedule', 'threshold', 'virtual_switch',
];

/**
 * Renders ArrayTableWidget with all required props.
 */
function ArraySectionContent({
  activeSection,
  activeSectionData,
  formData,
  originalData,
  isDirty,
  editItemName,
  addItemFor,
  onEditItemOpened,
  addDevice,
  onSectionChange,
  onSaveSection,
}: Omit<SectionContentProps, 'schemaLoaded'>) {
  const { t } = useTranslation();
  const [wizardOpen, setWizardOpen] = useState(false);
  // One array per saved section: the add-device wizard re-runs its effects when it changes.
  const modbusBusIds = useMemo(() => busIdsOf(originalData.modbus), [originalData.modbus]);
  // The table refetches the interlock groups whenever this changes: only with the outputs.
  const allOutputs = useMemo(
    () => [...(formData.output || []), ...(formData.remote_outputs || [])],
    [formData.output, formData.remote_outputs],
  );

  const remoteDevices = useMemo(() => formData.remote_devices || [], [formData.remote_devices]);
  // The Remote devices page reads them itself.
  const liveDevices = useWithLiveLists(remoteDevices, DEVICE_PICKERS.includes(activeSection));

  // A presence simulation is a handful of ordinary schedules, so the way in is
  // here rather than as a section of its own: a page for it would have nothing
  // to show once it had run.
  const areasImport = activeSection === 'areas' ? (
    <HaAreasImport
      value={formData.areas || []}
      onImport={async (areas) => {
        onSectionChange('areas', areas);
        await onSaveSection('areas', areas);
      }}
    />
  ) : undefined;
  const extraActions = activeSection === 'schedule' ? (
    <>
      <button
        className="btn btn-outline btn-primary btn-sm gap-2 max-sm:btn-square"
        onClick={() => setWizardOpen(true)}
        title={t('presence.button')}
      >
        <FaWandMagicSparkles />
        <span className="hidden sm:inline">{t('presence.button')}</span>
      </button>
      {/* Mounted only while open, so each run starts on step one with nothing
          left over from the last. */}
      {wizardOpen && (
        <PresenceSimulationWizard
          open
          onOpenChange={setWizardOpen}
          formData={formData}
          // In place: the page keeps its unsaved edits and what did not work.
          onDone={() => window.dispatchEvent(new CustomEvent<SavedSections>(
            CONFIG_SAVED_ELSEWHERE, { detail: { sections: ['virtual_switch', 'schedule'] } },
          ))}
        />
      )}
    </>
  ) : undefined;

  return (
    <ArrayTableWidget
      value={(formData[activeSection] || []) as ConfigRecord[]}
      uiSchema={activeSectionData.uiSchema.items as ConfigRecord | undefined}
      onChange={(newData) => onSectionChange(activeSection, newData)}
      schema={activeSectionData.normalizedSchema}
      sectionType={activeSection as 'binary_sensor' | 'event' | 'local_inputs' | 'remote_inputs' | 'remote_outputs' | 'threshold' | 'output' | 'output_group' | 'cover' | 'cover_group' | 'modbus' | 'modbus_devices' | 'areas' | 'sensor' | 'virtual_energy_sensor' | 'remote_devices' | 'template' | 'adc' | 'board_sensors' | 'virtual_switch' | 'schedule' | 'other'}
      deviceType={formData.boneio?.device_type}
      allBinarySensors={formData.binary_sensor || (formData.local_inputs || []).filter((i) => i._type === 'binary_sensor')}
      allEvents={formData.event || (formData.local_inputs || []).filter((i) => i._type === 'event')}
      allOutputs={allOutputs}
      allOutputGroups={formData.output_group || []}
      allCovers={[...(formData.cover || []), ...(formData.cover_group || [])] as CoverEntity[]}
      expanders={(formData.mcp23017 || []) as { id?: string }[]}
      allAreas={formData.areas || []}
      allSensors={[
        ...(formData.sensor || []),
        ...(formData.lm75 || []).map((s) => ({ ...s, _source: 'lm75' })),
        ...(formData.mcp9808 || []).map((s) => ({ ...s, _source: 'mcp9808' })),
      ]}
      allModbusDevices={formData.modbus_devices || []}
      /* The saved buses: the device ids are checked against the stored section. */
      modbusBusIds={modbusBusIds}
      allVirtualEnergySensors={formData.virtual_energy_sensor || []}
      allRemoteDevices={liveDevices}
      allRemoteInputs={formData.remote_inputs || []}
      allVirtualSwitches={formData.virtual_switch || []}
      /* Only the schedules table reads this, to keep "run now" from firing a
         draft: it runs what the controller has loaded, not what is on screen.
         The bar's own flag, so the two never disagree about a draft. */
      isDirty={isDirty}
      extraActions={extraActions ?? areasImport}
      savedOutputs={[...(originalData.output || []), ...(originalData.remote_outputs || [])]}
      savedOutputGroups={originalData.output_group || []}
      savedCovers={normalizeCovers([...(originalData.cover || []), ...(originalData.cover_group || [])] as CoverEntity[])}
      onUpdateEvents={(newEvents) => onSectionChange('event', newEvents)}
      onUpdateBinarySensors={(newSensors) => onSectionChange('binary_sensor', newSensors)}
      onSaveSection={onSaveSection}
      editItemName={editItemName}
      addItemFor={addItemFor}
      onEditItemOpened={onEditItemOpened}
      addDevice={addDevice}
      title={t(`sections.${activeSection}`)}
    />
  );
}

/**
 * Renders custom form for non-array sections.
 */
function CustomFormContent({
  activeSection,
  formData,
  onSectionChange,
  onLoxValidationChange,
}: Pick<SectionContentProps, 'activeSection' | 'formData' | 'onSectionChange' | 'onLoxValidationChange'>) {
  const handleChange = (data: unknown) => onSectionChange(activeSection, data);

  switch (activeSection) {
    case 'boneio':
      return (
        <BoneIOForm
          data={formData[activeSection] as ConfigRecord}
          onChange={handleChange}
        />
      );
    case 'mqtt':
      return (
        <MqttSectionForm
          data={formData['mqtt'] as ConfigRecord}
          onChange={(data) => onSectionChange('mqtt', data)}
        />
      );
    case 'lox_udp':
      return (
        <LoxUdpSectionForm
          data={formData['lox_udp'] as ConfigRecord}
          onChange={(data) => onSectionChange('lox_udp', data)}
          onValidationChange={onLoxValidationChange}
        />
      );
    case 'web':
      return (
        <WebServerForm
          data={formData[activeSection] as ConfigRecord}
          onChange={handleChange}
        />
      );
    case 'can':
      return (
        <CANForm
          data={formData[activeSection] as ConfigRecord}
          onChange={handleChange}
        />
      );
    case 'logger':
      return (
        <LoggerForm
          data={formData[activeSection] as ConfigRecord}
          onChange={handleChange}
        />
      );
    case 'mcp23017':
      return (
        <Mcp23017Form
          data={(formData[activeSection] || []) as ComponentProps<typeof Mcp23017Form>['data']}
          onChange={handleChange}
          outputs={(formData.output || []) as ComponentProps<typeof Mcp23017Form>['outputs']}
        />
      );
    case 'oled':
      return (
        <OledForm
          data={(formData[activeSection] || {}) as ConfigRecord}
          onChange={handleChange}
        />
      );
    case 'client_permissions':
      return <ClientPermissionsForm data={formData['client_permissions'] as ConfigRecord} onChange={handleChange} />;
    case 'usage_history':
      return <UsageHistoryForm data={formData['usage_history'] as ConfigRecord} onChange={handleChange} />;
    default:
      return (
        <NoticeCallout
          variant="warning"
          message={`No form available for section: ${activeSection}`}
        />
      );
  }
}

/**
 * Main SectionContent component.
 * Renders the appropriate content based on section type.
 */
export default function SectionContent({
  activeSection,
  activeSectionData,
  formData,
  originalData,
  isDirty,
  schemaLoaded,
  editItemName,
  addItemFor,
  onEditItemOpened,
  addDevice,
  onSectionChange,
  onSaveSection,
  onLoxValidationChange,
}: SectionContentProps) {
  const { t } = useTranslation();

  if (isArraySection(activeSection)) {
    // Array sections - wait for schema to load
    if (!schemaLoaded) {
      return <LoadingSpinner message={t('settings.loading_schema')} />;
    }

    return (
      /* Centred like every other section, on the wider of the two columns:
         a table of thirty-two outputs earns more room than a form, but not
         the whole pane — on a 4K panel that smeared eight columns across
         3400px, and it put the page title 900px from where the previous
         section had it. */
      <SettingsPage width="wide">
        <SettingsCard>
          <ArraySectionContent
            activeSection={activeSection}
            activeSectionData={activeSectionData}
            formData={formData}
            originalData={originalData}
            isDirty={isDirty}
            editItemName={editItemName}
            addItemFor={addItemFor}
            onEditItemOpened={onEditItemOpened}
            addDevice={addDevice}
            onSectionChange={onSectionChange}
            onSaveSection={onSaveSection}
          />
        </SettingsCard>
        {/* What the configured devices have, live, and the entries made from it. */}
        {activeSection === 'remote_devices' && (
          <SettingsCard>
            <RemoteDevicesScreen
              devices={formData.remote_devices || []}
              remoteOutputs={formData.remote_outputs || []}
              remoteInputs={formData.remote_inputs || []}
              takenOutputIds={[
                ...(formData.output || []).map((o) => (o.id || o.boneio_output) as string),
                ...(formData.output_group || []).map((g) => g.id as string),
                ...normalizeCovers(formData.cover || []).map((c) => c.id),
              ].filter(Boolean)}
            />
          </SettingsCard>
        )}
      </SettingsPage>
    );
  }

  // Custom form sections
  const form = (
    <CustomFormContent
      activeSection={activeSection}
      formData={formData}
      onSectionChange={onSectionChange}
      onLoxValidationChange={onLoxValidationChange}
    />
  );

  return (
    <SettingsPage>
      {SELF_CARDED_SECTIONS.has(activeSection) ? form : <SettingsCard>{form}</SettingsCard>}
    </SettingsPage>
  );
}

import { useState, useEffect, useCallback, useMemo, useRef, lazy, Suspense } from 'react';
import { CONFIG_RELOAD_ASK, CONFIG_SAVED_ELSEWHERE, type ReloadAsk, type SavedEntries, type SavedSections } from '@/components/canNodes';
import { ThresholdsContext } from '@/components/UISettings/ActionFields/thresholdsContext';
import axios from '@/api/axios';
import { fetchConfig, invalidateConfigCache } from '@/api/configCache';
import { apiErrorMessage } from '@/api/errorMessage';
import { reloadSections } from '@/api/notApplied';
import { describeSaveError, flushPendingRemoteOutputs } from '@/components/UISettings/helpers/pendingRemoteOutputs';
import { namesUnsavedArea } from '@/components/UISettings/helpers/unsavedAreas';
import { HaAreasContext, withAreas, type HaArea, type HaAreasContextValue } from '@/components/UISettings/helpers/haAreas';
import { addGlobalMessageListener, isConfigReloadEvent } from '@/hooks/useWebSocket';
import { enrichRemoteDevicesWithCan, enrichRemoteDevicesWithWled } from '@/hooks/useActionEditorData';
import { fetchSchema, prefetchSchema } from '@/api/schemaCache';
import { buildLocalInputsSchema, pickInputVariantSchema, withFilteredInputs } from './helpers/inputSchema';
import { useParams, useNavigate, useSearchParams } from 'react-router-dom';
import {
  convertFormDataToOriginalTypes,
  convertTimeperiodToMilliseconds,
  stripHiddenAndDefaults,
  addedEntries,
  sameData,
  dropDisplayOnlyKeys,
} from '@/components/UISettings/helpers/configSchemaUtils';
import {
  ALL_SECTIONS,
  ARRAY_SECTIONS,
  COMPOSITE_SECTIONS,
} from '@/components/UISettings/constants/sectionDefinitions';
import { STANDALONE_SECTIONS } from '@/components/UISettings/constants/standaloneSections';
import { useTranslation } from '@/hooks/useTranslation';
import { useConfirm } from '@/components/ui/confirm-dialog';
import { useConfig } from '@/contexts/ConfigContext';
import { SectionContent, SettingsSidebar, SectionHeader } from './components';
import { DocsDock, DocsHelpButton, useDocsDock } from '@/docs/DocsDock';
import {
  SettingsActionBar,
  SectionSaveContext,
  SectionColumnContext,
  type SectionSaveRegistration,
  type SettingsPageWidth,
} from './ui';
import { cn } from '@/lib/utils';
import { setUnsaved } from '@/utils/unsavedChanges';
import { useOverlayCheck } from './hooks/useOverlayCheck';
import OverlayChangeDialog from './components/OverlayChangeDialog';
import { busIdsOf, withExplicitBus } from './helpers/modbusBus';
import type { ConfigSection, SettingsFormData } from './types/section';
import { isRecord, type ConfigRecord, type JsonSchema } from '@/types/jsonSchema';
import type { AutodiscoveredDevice } from './tables/RemoteDeviceTable';
import { sanitizeId } from './helpers/idValidation';

/** Lazy-loaded binding matrix component (tool section, not schema-driven). */
const BindingMatrix = lazy(() => import('./BindingMatrix'));

/**
 * Filter enum options to show only lowercase variants
 * while keeping all variants in the schema for validation
 */
const filterEnumOptions = (enumValues: string[]): string[] => {
  if (!enumValues || enumValues.length === 0) return enumValues;

  // Group values by their lowercase version
  const groups: { [key: string]: string[] } = {};
  enumValues.forEach(value => {
    const lowerValue = value.toLowerCase();
    if (!groups[lowerValue]) {
      groups[lowerValue] = [];
    }
    groups[lowerValue].push(value);
  });

  // For each group, prefer lowercase variant
  const filtered: string[] = [];
  Object.values(groups).forEach(group => {
    if (group.length === 1) {
      // Only one variant, keep it
      filtered.push(group[0]);
    } else {
      // Multiple variants, prefer lowercase
      const lowerCase = group.find(v => v === v.toLowerCase());

      if (lowerCase) {
        filtered.push(lowerCase);
      } else {
        // Fallback to first variant
        filtered.push(group[0]);
      }
    }
  });

  return filtered;
};

/**
 * Rewrite one section's schema into what the form renderer expects.
 *
 * Module scope, not a closure inside the component: it reads nothing but its
 * argument, and out here its results can be cached across mounts. It walks the
 * whole subtree allocating a new object per node, which for forty sections of
 * a 434 KB schema is most of the second that entering Settings used to cost.
 */
const normalizeSchema = (schema: JsonSchema): JsonSchema => {
  const normalizeProperty = (prop: JsonSchema): JsonSchema => {
    if (!prop || typeof prop !== 'object') return prop;

    const normalized = { ...prop };

    // Handle oneOf with x-yaml-boolean - normalize to simple boolean
    if (normalized.oneOf && Array.isArray(normalized.oneOf)) {
      // Check if this is a boolean field with string alternatives
      const hasBooleanType = normalized.oneOf.some(option => option.type === 'boolean');
      const hasYamlBooleanString = normalized.oneOf.some(
        option => option.type === 'string' && option['x-yaml-boolean'] === true
      );

      if (hasBooleanType && hasYamlBooleanString) {
        // Convert to simple boolean type
        // Found: hasBooleanType says one is there.
        const booleanOption = normalized.oneOf.find(option => option.type === 'boolean')!;
        normalized.type = 'boolean';
        if (booleanOption.default !== undefined) {
          normalized.default = booleanOption.default;
        }
        // Keep title and description from the original
        delete normalized.oneOf;
      }
    }

    // Handle enum with mixed string/number types - normalize to consistent type
    if (normalized.enum && Array.isArray(normalized.enum) && normalized.type === 'string') {
      // Check if enum contains numbers that should be strings
      const hasNumbers = normalized.enum.some(val => typeof val === 'number');
      const hasStrings = normalized.enum.some(val => typeof val === 'string');

      if (hasNumbers && hasStrings) {
        // Convert all enum values to strings to match the string type
        normalized.enum = normalized.enum.map(val => String(val));
      } else if (hasNumbers && !hasStrings) {
        // If all enum values are numbers but type is string, convert to strings
        normalized.enum = normalized.enum.map(val => String(val));
      }
    }

    // Handle type arrays - convert to single type if possible
    if (Array.isArray(normalized.type)) {
      if (normalized.type.length === 1) {
        normalized.type = normalized.type[0];
      } else {
        // Take the first non-null type, but prefer structural types
        const validTypes = normalized.type.filter(t => t && t !== 'null');
        if (validTypes.length > 0) {
          // Prefer object types for complex structures
          if (validTypes.includes('object')) {
            normalized.type = 'object';
          } else if (validTypes.includes('integer')) {
            normalized.type = 'integer';
          } else if (validTypes.includes('array')) {
            normalized.type = 'array';
          } else if (validTypes.includes('string') && validTypes.includes('number')) {
            // For mixed string/number, prefer string for form inputs
            normalized.type = 'string';
          } else {
            normalized.type = validTypes[0];
          }
        } else {
          normalized.type = 'string';
        }
      }
    }

    // Handle x-timeperiod fields - convert to number type for form display
    if (normalized['x-timeperiod'] === true) {
      normalized.type = 'number';
      normalized.minimum = 0;
      // Remove string-specific properties that don't apply to numbers
      delete normalized.enum;
      delete normalized.pattern;
    }

    // Filter enum options to show only user-friendly variants
    if (normalized.enum && Array.isArray(normalized.enum) && normalized.enum.length > 5) {
      // Only filter if there are many options (likely case variants)
      const allStrings = normalized.enum.every(v => typeof v === 'string');
      if (allStrings) {
        normalized.enum = filterEnumOptions(normalized.enum as string[]);
      }
    }

    // Handle nested properties
    if (normalized.properties) {
      const newProperties: Record<string, JsonSchema> = {};
      Object.keys(normalized.properties).forEach(key => {
        newProperties[key] = normalizeProperty(normalized.properties![key]);
      });
      normalized.properties = newProperties;
    }

    // Handle array items
    if (normalized.items) {
      normalized.items = normalizeProperty(normalized.items);
    }

    // Handle additionalProperties (for dynamic dicts)
    if (normalized.additionalProperties && typeof normalized.additionalProperties === 'object') {
      normalized.additionalProperties = normalizeProperty(normalized.additionalProperties);
    }

    return normalized;
  };

  return normalizeProperty(schema);
};

/**
 * Per-section schemas derived from the full schema, cached across mounts.
 *
 * Keyed by the input count, which is the only thing about the configuration
 * that reaches this derivation: the board version decides how many
 * boneio_input values exist. Everything else here is a pure function of the
 * schema file, which cannot change while the page is loaded.
 *
 * Section *data* is deliberately not cached — that does change, and the caller
 * merges it in fresh.
 */
const sectionSchemaCache = new Map<number, Map<string, { schema: JsonSchema; normalizedSchema: JsonSchema }>>();


/** A copy that shares nothing with `data`; of nothing, nothing. */
const copyOf = (data: unknown): unknown => (data === undefined ? undefined : JSON.parse(JSON.stringify(data)));

/** The sections of the page that `names` of the file are shown in: themselves, and those made of several. */
const pageSections = (names: string[]): string[] => [...new Set(names.flatMap(name => [
  name, ...Object.keys(COMPOSITE_SECTIONS).filter(composite => COMPOSITE_SECTIONS[composite].includes(name)),
]))];

/** The configuration with the sections the page shows as one (binary_sensor + event as local_inputs) beside those of the file. */
const withComposites = <T extends ConfigRecord>(config: T): T => ({
  ...config,
  ...Object.fromEntries(Object.entries(COMPOSITE_SECTIONS).map(([composite, keys]) => [
    composite,
    keys.flatMap(key => (Array.isArray(config[key]) ? (config[key] as ConfigRecord[]) : []).map(item => ({ ...item, _type: key }))),
  ])),
});

/**
 * Filter out auto-generated fields from configuration
 */
const filterAutoGeneratedFields = (data: unknown): unknown => {
  if (!data || typeof data !== 'object') return data;

  // Create a deep copy to avoid mutating original
  const filtered: ConfigRecord | unknown[] = JSON.parse(JSON.stringify(data));

  // Filter outputs - remove auto-generated fields if boneio_output exists
  if (Array.isArray(filtered)) {
    return filtered.map((item: unknown) => {
      if (isRecord(item)) {
        dropDisplayOnlyKeys(item);
        // What a WLED device answers with: the controller does not store it.
        if (isRecord(item.wled)) for (const key of ['effects', 'palettes', 'segments']) delete item.wled[key];
        // If boneio_output exists, remove auto-generated fields
        if (item.boneio_output) {
          const { kind, mcp_id, pca_id, pcf_id, pin, ...rest } = item;
          return rest;
        }
        // If boneio_input exists, remove auto-generated fields
        if (item.boneio_input) {
          const { kind, pin, gpiochip, line, ...rest } = item;
          return rest;
        }
      }
      return item;
    });
  }

  // Handle object with output/input arrays
  if (filtered.output && Array.isArray(filtered.output)) {
    filtered.output = filtered.output.map((output: ConfigRecord) => {
      if (output.boneio_output) {
        const { kind, mcp_id, pca_id, pcf_id, pin, ...rest } = output;
        return rest;
      }
      return output;
    });
  }

  if (filtered.input && Array.isArray(filtered.input)) {
    filtered.input = filtered.input.map((input: ConfigRecord) => {
      if (input.boneio_input) {
        const { kind, mcp_id, pca_id, pcf_id, pin, ...rest } = input;
        return rest;
      }
      return input;
    });
  }

  // Remove empty/null values to clean up the YAML
  const removeEmptyValues = (obj: unknown): unknown => {
    if (Array.isArray(obj)) {
      return obj.map(removeEmptyValues).filter(item => item !== null && item !== undefined);
    } else if (obj !== null && typeof obj === 'object') {
      const cleaned: ConfigRecord = {};
      for (const [key, value] of Object.entries(obj)) {
        const cleanedValue = removeEmptyValues(value);
        // Keep the key if value is not null/undefined/empty string/empty array/empty object
        // Also strip internal metadata keys starting with '_'
        if (
          key.startsWith('_') ||
          cleanedValue === null ||
          cleanedValue === undefined ||
          cleanedValue === '' ||
          (Array.isArray(cleanedValue) && cleanedValue.length === 0) ||
          (typeof cleanedValue === 'object' && Object.keys(cleanedValue).length === 0)
        ) {
          continue;
        }
        cleaned[key] = cleanedValue;
      }
      return cleaned;
    }
    return obj;
  };

  return removeEmptyValues(filtered);
};

/**
 * What the backend is sent for form data: the types of `original` back,
 * generated fields (kind, mcp_id, pin, etc.) out, hidden fields and defaults
 * dropped.
 */
const asSaved = (data: unknown, original: unknown, schema?: JsonSchema, uiSchema: unknown = {}): unknown =>
  stripHiddenAndDefaults(filterAutoGeneratedFields(convertFormDataToOriginalTypes(data, original, schema)), schema, uiSchema);

/** Sections the controller reloads after a save here; the page then reads all of them again. */
const RELOADED_AFTER_SAVE = [
  'output_group',
  'output',
  'cover',
  'cover_group',
  'event',
  'binary_sensor',
  'modbus_devices',
  'areas',
  'sensor',
  'adc',
  'virtual_energy_sensor',
  'logger',
  'remote_devices',
  'remote_inputs',
  'remote_outputs',
  'template',
  'oled',
  // Both reload in place on the device. Without them here, saving the
  // section wrote the file and changed nothing until a restart.
  'virtual_switch',
  'schedule',
  'threshold',
];

/**
 * UISettings - Form-based configuration editor with tabs for each config section
 *
 * This component provides a modern form-based interface for editing YAML configuration files.
 * Each configuration section (mqtt, web, logger, etc.) is presented as a separate tab with
 * a JSON Schema-driven form. Users can edit one section at a time and save changes individually.
 *
 * CURRENTLY DISABLED: This component is temporarily disabled due to JSON Schema validation
 * issues and RJSFSchema compatibility problems. The routes still exist but the navigation
 * menu item is commented out. Can be re-enabled when schema issues are resolved.
 */

/** Where this browser last was in settings. Per-browser, like a scroll position. */
const LAST_SECTION_KEY = 'boneio.settings.lastSection';

export default function UISettings() {
  const { section } = useParams<{ section?: string }>();
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();
  const { t } = useTranslation();
  const [askFirst, confirmDialog] = useConfirm();
  const { refreshConfig } = useConfig();

  // Get edit item name from query param (for deep linking from InputsView/OutputsView)
  const editItemName = searchParams.get('edit');
  // A remote device to add an entry for (from the Remote devices screen).
  const addItemFor = searchParams.get('add');

  // A link from the MCP add-device tool: an ESPHome device that wants its
  // encryption key, opened filled in so the person only pastes it and saves.
  const addDevice = useMemo<AutodiscoveredDevice | undefined>(() => {
    const host = searchParams.get('host');
    if (searchParams.get('add') !== 'esphome' || !host) return undefined;
    const name = searchParams.get('name') || host;
    return {
      id: sanitizeId(name), name, protocol: 'esphome_api', device_type: 'esphome',
      esphome_api: { host, port: Number(searchParams.get('port')) || 6053 },
    };
  }, [searchParams]);

  // Clear edit param after it's been used
  const clearEditParam = useCallback(() => {
    if (editItemName || addItemFor || addDevice) {
      setSearchParams({});
    }
  }, [editItemName, addItemFor, addDevice, setSearchParams]);
  const [sections, setSections] = useState<ConfigSection[]>([]);
  const mainSchemaRef = useRef<JsonSchema | undefined>(undefined);
  const [formData, setFormData] = useState<SettingsFormData>({});
  const [originalData, setOriginalData] = useState<SettingsFormData>({});
  const thresholds = useMemo(() => (formData.threshold as ConfigRecord[] | undefined) ?? [], [formData.threshold]);
  const [saveStatus, setSaveStatus] = useState<{
    [key: string]: 'idle' | 'saving' | 'success' | 'error';
  }>({});
  const [unsavedChanges, setUnsavedChanges] = useState<{ [key: string]: boolean }>({});
  const [isReloading, setIsReloading] = useState(false);
  const [restartRequired, setRestartRequired] = useState(false);
  const [isRestarting, setIsRestarting] = useState(false);
  // On mobile, start sidebar closed when arriving with a section URL or deep link
  // so content is immediately visible (e.g. from InputsView long-press → "Go to settings")
  const [isSidebarOpen, setIsSidebarOpen] = useState(() => {
    if (typeof window !== 'undefined' && window.innerWidth < 1024) {
      return !section && !searchParams.get('edit') && !searchParams.get('add');
    }
    return true;
  });
  const [schemaLoaded, setSchemaLoaded] = useState(false);
  // Whether formData holds the loaded configuration. Until then a form shows
  // its defaults, and a save replaced the whole section with them — on a
  // slow controller, a click in the first seconds wiped `web.expose`.
  const [formReady, setFormReady] = useState(false);
  // Why the configuration could not be read; null while it is, or was.
  const [configLoadError, setConfigLoadError] = useState<string | null>(null);
  const [loxFormValid, setLoxFormValid] = useState(true);
  const contentRef = useRef<HTMLDivElement>(null);

  // Overlay mismatch detection for board version changes
  const {
    overlayDialog,
    isChangingOverlay,
    overlayChangeResult,
    overlayChangeError,
    checkOverlayAfterVersionChange,
    applyOverlayChange,
    dismissDialog,
  } = useOverlayCheck();

  // The section in the URL wins. With none — /settings on its own, from the
  // top menu — resume where this browser last was, so that returning to
  // settings does not mean finding your way back every time.
  //
  // Read once, at mount: a value that changed under the component would move
  // the user mid-edit. localStorage is wrapped because it throws outright in
  // a private window or with site data blocked.
  const [remembered] = useState(() => {
    try {
      const saved = localStorage.getItem(LAST_SECTION_KEY);
      // Only if it still exists — a section can be renamed or removed between
      // releases, and a stale name would open a blank page.
      return saved && ALL_SECTIONS.some(s => s.name === saved) ? saved : null;
    } catch {
      return null;
    }
  });

  const activeSection = section || remembered || 'mqtt';

  useEffect(() => {
    if (!section) return;
    try {
      localStorage.setItem(LAST_SECTION_KEY, section);
    } catch {
      // Nothing to do — settings simply open at the default next time.
    }
  }, [section]);

  /**
   * Handle application restart
   */
  const handleRestart = async () => {
    const asked = await askFirst({
      title: t('device_management.restart_app'),
      description: t('device_management.restart_app_confirm'),
    });
    if (!asked) return;

    setIsRestarting(true);
    try {
      await axios.post('/api/restart');
      // The server will restart, so we won't get a response
      // Show a message and wait for reconnection
    } catch (error) {
      // Expected - server is restarting
      console.log('Server is restarting...');
    }
  };

  // Function to navigate to a section
  const navigateToSection = (sectionName: string) => {
    navigate(`/settings/${sectionName}`);
    // Scroll content to top so the new section starts at the top
    window.scrollTo({ top: 0 });
    if (contentRef.current) {
      contentRef.current.scrollTop = 0;
    }
    // On mobile: close sidebar accordion so content is immediately visible
    if (window.innerWidth < 1024) {
      setIsSidebarOpen(false);
    }
  };

  // Check if any remote inputs are configured or remote devices exist
  const hasRemoteInputs = useMemo(() => {
    const remoteInputs = formData.remote_inputs || [];
    const remoteDevices = formData.remote_devices || [];
    return remoteInputs.length > 0 || remoteDevices.length > 0;
  }, [formData.remote_inputs, formData.remote_devices]);

  // Hardware version determines which sections are available
  // CAN bus support was added in hardware version 0.5
  const hwVersion = parseFloat(String(formData.boneio?.version || '0'));
  const canSupported = hwVersion >= 0.5;

  if (!canSupported && hwVersion > 0) {
    console.log('CAN not supported: hardware version', hwVersion, '< 0.5');
  }

  const configSections = useMemo(
    () => ALL_SECTIONS
      // Two sections are hidden rather than shown empty: remote inputs on a
      // device with no remote devices to take them from, and the CAN bus on
      // hardware older than 0.5, which has none. These filters used to live on
      // the two lists the sidebar was built from; they moved here when the
      // sidebar started reading a single list.
      .filter(s => s.name !== 'remote_inputs' || hasRemoteInputs)
      .filter(s => s.name !== 'can' || canSupported)
      .map(s => ({ ...s, title: t(s.translationKey) })),
    [t, hasRemoteInputs, canSupported]
  );

  // Sections that bring their own component. Null for a schema-driven one,
  // which is what the render below branches on.
  const StandaloneComponent = STANDALONE_SECTIONS[activeSection]?.component ?? null;

  /**
   * Convert data to match schema types (for form display)
   */
  const convertDataToSchemaTypes = (
    data: ConfigRecord,
    schema: JsonSchema
  ): ConfigRecord => {
    if (!data || !schema || typeof data !== 'object' || typeof schema !== 'object') {
      return data;
    }

    const converted = { ...data };

    // Handle properties in schema
    if (schema.properties) {
      Object.keys(schema.properties).forEach(key => {
        if (key in converted && converted[key] !== null && converted[key] !== undefined) {
          const propSchema = schema.properties![key];
          const currentValue = converted[key];

          // Handle array with items schema
          if (propSchema?.items && Array.isArray(currentValue)) {
            converted[key] = currentValue.map((item: unknown) => {
              if (typeof item === 'object' && propSchema.items?.properties) {
                return convertDataToSchemaTypes(item as ConfigRecord, propSchema.items);
              }
              return item;
            });
          }
          // Convert timeperiod object to milliseconds for form display
          else if (propSchema?.['x-timeperiod'] === true) {
            const milliseconds = convertTimeperiodToMilliseconds(currentValue);
            converted[key] = milliseconds;
          }
          // Convert number to string if schema expects string with enum
          else if (
            propSchema?.type === 'string' &&
            propSchema?.enum &&
            typeof currentValue === 'number'
          ) {
            const stringValue = String(currentValue);
            // Check if the string version exists in enum
            if (propSchema.enum.includes(stringValue)) {
              converted[key] = stringValue;
              console.log(`✓ Converted ${key} to string: ${stringValue}`);
            } else {
              console.log(`✗ String value ${stringValue} not found in enum:`, propSchema.enum);
            }
          }
          // Handle nested objects recursively
          else if (propSchema?.type === 'object' && typeof currentValue === 'object') {
            converted[key] = convertDataToSchemaTypes(currentValue as ConfigRecord, propSchema);
          }
        }
      });

      // Backfill missing fields with schema defaults.
      // When stripHiddenAndDefaults removes default-valued fields before saving,
      // the YAML no longer contains them. On reload the backend returns data
      // without those fields, so the form would show them as empty/0.
      // Re-injecting defaults here keeps the UI consistent.
      Object.keys(schema.properties).forEach(key => {
        if (!(key in converted) || converted[key] === null || converted[key] === undefined) {
          const propSchema = schema.properties![key];
          if (propSchema?.default !== undefined) {
            if (propSchema?.['x-timeperiod'] === true) {
              converted[key] = convertTimeperiodToMilliseconds(propSchema.default);
            } else {
              converted[key] = propSchema.default;
            }
          }
        }
      });
    }

    return converted;
  };

  /** Data of a section as a load gives it to its form (durations in ms); a section made of several is left as it is. */
  const asLoaded = useCallback((section: string, data: unknown): unknown => {
    const schema = section in COMPOSITE_SECTIONS ? undefined : sections.find(s => s.name === section)?.schema;
    return schema
      ? convertDataToSchemaTypes({ [section]: data } as ConfigRecord, { properties: { [section]: schema } } as JsonSchema)[section]
      : data;
  }, [sections]);

  /**
   * What somebody else changed in a section, both as a save would write them:
   * the entries only added at its end, none when it is the same, null for
   * anything else.
   */
  const changeOf = useCallback((section: string, before: unknown, now: unknown): ConfigRecord[] | null => {
    const info = sections.find(s => s.name === section);
    const written = (data: unknown): unknown => (section in COMPOSITE_SECTIONS && Array.isArray(data)
      // In the order of the file, where each is a list of its own with its own defaults.
      ? COMPOSITE_SECTIONS[section].flatMap(key =>
        asSaved(data.filter(item => item._type === key), before, mainSchemaRef.current?.properties?.[key]) as ConfigRecord[])
      : asSaved(data, before, info?.schema, info?.uiSchema));
    const [held, stored] = [written(before), written(now)];
    return sameData(held, stored) ? [] : addedEntries(held, stored);
  }, [sections]);

  /**
   * Take entries written on the server into their section, as a load would
   * give them (durations in ms), next to whatever the form holds: its unsaved
   * edits there and in every other section stay.
   */
  const mergeWrittenEntries = useCallback(({ section, entries }: SavedEntries) => {
    const converted = asLoaded(section, entries);
    const shown = (Array.isArray(converted) ? converted : entries) as ConfigRecord[];
    const merged = (list: unknown): ConfigRecord[] => {
      const held = Array.isArray(list) ? (list as ConfigRecord[]) : [];
      const ids = new Set(held.map(e => e.id));
      return [...held, ...JSON.parse(JSON.stringify(shown.filter(e => !ids.has(e.id))))];
    };
    setFormData(prev => ({ ...prev, [section]: merged(prev[section]) }));
    setOriginalData(prev => ({ ...prev, [section]: merged(prev[section]) }));
  }, [asLoaded]);

  const loadedRef = useRef(originalData);
  loadedRef.current = originalData;
  /** What is now stored of these sections; known at once, so a read under way sees that it is older. */
  const setStored = useCallback((stored: ConfigRecord) => {
    loadedRef.current = { ...loadedRef.current, ...stored };
    setOriginalData(prev => ({ ...prev, ...stored }));
  }, []);

  /**
   * These sections of the stored configuration: as written, and as a load would
   * give them. Read again when one of them was saved here or taken over
   * meanwhile and is not as it was read: that is then older than what the page
   * has. Null, and no more is read, once the answer is not `needed`.
   */
  const readStoredSections = useCallback(async (wanted: string[], needed: () => boolean = () => true) => {
    for (;;) {
      const before = loadedRef.current;
      invalidateConfigCache();
      const written = withComposites(((await fetchConfig())?.config || {}) as ConfigRecord);
      if (!needed()) return null;
      const stored: ConfigRecord = {};
      for (const section of wanted) {
        // One the files do not have is taken as well, or a save would bring it back.
        stored[section] = copyOf(asLoaded(section, written[section]));
      }
      // What a load adds to the devices, for the pickers.
      await Promise.all([
        enrichRemoteDevicesWithWled(stored.remote_devices),
        enrichRemoteDevicesWithCan(stored.remote_devices),
      ]);
      if (!needed()) return null;
      const current = (section: string) => loadedRef.current[section] === before[section]
        || changeOf(section, loadedRef.current[section], stored[section])?.length === 0;
      if (wanted.every(current)) return { written, stored };
    }
  }, [asLoaded, changeOf]);

  const showStored = useCallback((stored: ConfigRecord) => {
    if (Object.keys(stored).length === 0) return;
    setFormData(prev => ({ ...prev, ...Object.fromEntries(Object.entries(stored).map(([s, data]) => [s, copyOf(data)])) }));
    setStored(stored);
  }, [setStored]);

  /**
   * Take a section that something other than the form saved, as a load would
   * give it. The form's unsaved edits in that section are replaced; those in
   * other sections stay.
   */
  const takeStoredSection = useCallback(async (section: string) => {
    try {
      showStored((await readStoredSections([section]))?.stored ?? {});
    } catch {
      // Not read now, the editor reads it at its next load.
    }
  }, [readStoredSections, showStored]);

  // Sections stored by somebody else while they hold unsaved edits here.
  const [changedElsewhere, setChangedElsewhere] = useState<string[]>([]);
  const unsavedRef = useRef(unsavedChanges);
  unsavedRef.current = unsavedChanges;
  const formRef = useRef(formData);
  formRef.current = formData;

  // How often each section was asked for by followStoredSections: only the last answer counts.
  const followed = useRef<Record<string, number>>({});
  // Sections this page is saving now, each with its latest save, and whether they were asked for meanwhile.
  const saving = useRef<Map<string, { asked: boolean }>>(new Map());

  /**
   * Bring these sections in step with the stored configuration, never over an
   * unsaved edit: such a section takes in entries that were only added, and
   * anything else is told to the person. Which sections hold edits is looked
   * at once everything is read, as one may be made meanwhile; those that hold
   * some already are told of at once, as a save would overwrite the change,
   * except the ``known`` ones. One this page is saving waits for that: what is
   * told of may be the save itself. Answers with the sections it brought in step.
   */
  const followStoredSections = useCallback(async (asked: string[], known: ReadonlySet<string> = new Set()): Promise<string[]> => {
    for (const s of asked) {
      const save = saving.current.get(s);
      if (save) save.asked = true;
    }
    const names = asked.filter(s => !saving.current.has(s));
    if (names.length === 0) return [];
    const turn: Record<string, number> = {};
    for (const s of names) turn[s] = followed.current[s] = (followed.current[s] ?? 0) + 1;
    const latest = () => names.filter(s => followed.current[s] === turn[s]);
    const edited = (among: string[]) => among.filter(s => unsavedRef.current[s]);
    const tell = (changed: string[], settled: string[] = []) => {
      if (changed.length + settled.length === 0) return;
      setChangedElsewhere(prev => [...new Set([...prev.filter(s => !settled.includes(s)), ...changed])]);
    };
    tell(edited(names.filter(s => !known.has(s))));
    let read;
    try {
      read = await readStoredSections(names, () => latest().length > 0);
    } catch {
      tell(edited(latest().filter(s => !known.has(s))));
      return [];
    }
    if (!read) return [];
    const { written, stored } = read;
    const mine = latest();
    const kept = edited(mine);
    showStored(Object.fromEntries(Object.entries(stored).filter(([s]) => mine.includes(s) && !kept.includes(s))));
    const changed = kept.filter(section => {
      const added = changeOf(section, loadedRef.current[section], stored[section]);
      const held = formRef.current[section];
      const ids = new Set(Array.isArray(held) ? held.map(e => (e as ConfigRecord).id) : []);
      if (!added || added.some(e => !e.id || ids.has(e.id))) return true;
      if (added.length > 0) mergeWrittenEntries({ section, entries: (written[section] as ConfigRecord[]).slice(-added.length) });
      return false;
    });
    tell(changed, mine.filter(s => !changed.includes(s)));
    return mine;
  }, [readStoredSections, showStored, mergeWrittenEntries, changeOf]);

  /** Every section: those of the page, and what else the configuration has. */
  const allSections = () => [...new Set([...ALL_SECTIONS.map(s => s.name), ...Object.keys(loadedRef.current)])];

  /**
   * Load configuration and schemas (lazy loading - config first, schema in background)
   */
  const loadConfiguration = useCallback(async () => {
    // The schema is ~400 KB: ask for it alongside the config rather than
    // after the config and its enrichment have come back.
    prefetchSchema();
    setConfigLoadError(null);
    // Every section, not configSections: this runs once, before the config
    // that decides which are shown has arrived, and would leave remote
    // inputs and CAN out for good. The sidebar shows only configSections.
    const sectionsOf = (configData: SettingsFormData): ConfigSection[] => ALL_SECTIONS.map(sectionConfig => ({
      name: sectionConfig.name,
      schema: { type: 'object' },
      normalizedSchema: { type: 'object', properties: {} },
      uiSchema: {},
      data: (configData[sectionConfig.name] || {}) as ConfigRecord | ConfigRecord[],
    }));
    try {
      // Check restart status from backend (non-blocking)
      axios.get<{ restart_required?: boolean }>('/api/status/restart')
        .then(res => {
          if (res.data?.restart_required) setRestartRequired(true);
        })
        .catch(() => { });

      // Load parsed config from backend — uses prefetched cache if available
      const configContent = await fetchConfig();
      const configData = withComposites((configContent?.config || {}) as SettingsFormData);

      // Enrich remote_devices with WLED discovery cache (effects, palettes, segments)
      // This data lives in .wled_cache.json, not in config.yaml
      // and slave Blacks on CAN with their outputs and covers, read by the running master
      await Promise.all([
        enrichRemoteDevicesWithWled(configData.remote_devices),
        enrichRemoteDevicesWithCan(configData.remote_devices),
      ]);

      // remote_inputs is now a top-level config section (no aggregation needed)

      // Set form data immediately WITHOUT schema conversion (UI shows instantly)
      // setFormData(configData);
      setOriginalData(JSON.parse(JSON.stringify(configData)));

      // Create initial sections without schema (for custom forms that don't need it)
      setSections(sectionsOf(configData));

      // Load schema in background (lazy) - only needed for ArrayTableWidget
      // sections. Cached for the page's lifetime: it is a 434 KB static file
      // generated at build time, and re-fetching it on every entry into
      // Settings cost about a second on a BeagleBone for nothing.
      fetchSchema()
        .then(mainSchema => {
          mainSchemaRef.current = mainSchema;
          // Update sections with proper schemas
          // Filter boneio_input enum based on board version:
          // Boards 0.5+ have 49 inputs (CAN uses 3 pins)
          // Boards 0.2-0.4 have 52 inputs (CAN pins repurposed as GPIO)
          const version = configData?.boneio?.version ? String(configData.boneio.version) : null;
          const maxInputs = version ? ({ '0.2': 52, '0.3': 52, '0.4': 52 }[version] ?? 49) : 49;
          const allowedInputs = Array.from({ length: maxInputs }, (_, i) =>
            `in_${String(i + 1).padStart(2, '0')}`
          );

          // Derived once per board, then reused. Leaving Settings unmounts
          // this component, so coming back from any other page re-ran the whole
          // derivation — forty sections walked out of a 434 KB schema — for a
          // schema that cannot change while the page is loaded.
          let derived = sectionSchemaCache.get(maxInputs);
          const alreadyDerived = derived !== undefined;
          if (!derived) {
            derived = new Map();
            sectionSchemaCache.set(maxInputs, derived);
          }

          const loadedSections: ConfigSection[] = ALL_SECTIONS.map(sectionConfig => {
            const hit = derived!.get(sectionConfig.name);
            if (hit) {
              return {
                name: sectionConfig.name,
                schema: hit.schema,
                normalizedSchema: hit.normalizedSchema,
                uiSchema: {},
                data: (configData[sectionConfig.name] || {}) as ConfigRecord | ConfigRecord[],
              };
            }

            let sectionSchema: JsonSchema | undefined = sectionConfig.name === 'local_inputs'
              ? buildLocalInputsSchema(mainSchema, allowedInputs)
              : mainSchema.properties?.[sectionConfig.name];

            // Three kinds of section legitimately have no top-level schema:
            // the ones that bring their own component, the binding matrix, and
            // composite sections built from several YAML keys. Warning about
            // each of them on every load — fifteen of them now — buries the
            // warning that means something.
            const schemaless =
              sectionConfig.name in STANDALONE_SECTIONS ||
              sectionConfig.name === 'binding_matrix' ||
              sectionConfig.name in COMPOSITE_SECTIONS;

            // Safe fallback if schema is missing
            if (!sectionSchema) {
              if (!schemaless) {
                console.warn(`⚠️ Missing schema for section: ${sectionConfig.name}`);
              }
              if (
                [
                  'cover',
                  'output',
                  'input',
                  'event',
                  'binary_sensor',
                  'modbus',
                  'modbus_devices',
                  'areas',
                  'sensor',
                  'output_group',
                  'cover_group',
                ].includes(sectionConfig.name)
              ) {
                sectionSchema = { type: 'array', items: { type: 'object', properties: {} } };
              } else {
                sectionSchema = { type: 'object', properties: {} };
              }
            }

            // Filter boneio_input enum based on board version.
            // local_inputs is already filtered inside buildLocalInputsSchema().
            if (sectionConfig.name === 'event' || sectionConfig.name === 'binary_sensor') {
              sectionSchema = withFilteredInputs(sectionSchema, allowedInputs);
            }

            const normalizedSchema = normalizeSchema(sectionSchema);
            derived!.set(sectionConfig.name, { schema: sectionSchema, normalizedSchema });

            return {
              name: sectionConfig.name,
              schema: sectionSchema,
              normalizedSchema,
              uiSchema: {},
              data: (configData[sectionConfig.name] || {}) as ConfigRecord | ConfigRecord[],
            };
          });
          setSections(loadedSections);

          // Now convert form data with schema types
          const convertedFormData = convertDataToSchemaTypes(configData, mainSchema);
          setFormData(convertedFormData);
          setOriginalData(JSON.parse(JSON.stringify(convertedFormData)));
          setFormReady(true);

          // Mark schema as loaded AFTER data conversion is complete
          setSchemaLoaded(true);
          if (!alreadyDerived) {
            console.debug('Schema derived for %d sections', loadedSections.length);
          }
        })
        .catch(err => {
          console.warn('Schema loading failed (non-critical):', err);
          // The forms still get the configuration, only without type
          // conversion; otherwise settings would wait for ever.
          setFormData(configData);
          setFormReady(true);
        });
    } catch (error) {
      console.error('Error loading configuration:', error);
      // The menu has its sections all the same: some can put this right.
      setSections(prev => (prev.length > 0 ? prev : sectionsOf({} as SettingsFormData)));
      setConfigLoadError(apiErrorMessage(error));
    }
  }, []);

  /**
   * Handle form data change for a section
   */
  const handleSectionChange = (sectionName: string, newFormData: unknown) => {
    console.log('📝 handleSectionChange called for:', sectionName);

    setFormData((prevFormData: SettingsFormData) => ({
      ...prevFormData,
      [sectionName]: newFormData,
    }));

    // Normalize data before comparison - remove empty objects/arrays/nulls
    const normalizeForComparison = (obj: unknown): unknown => {
      if (obj === null || obj === undefined) return undefined;
      if (Array.isArray(obj)) {
        const filtered = obj.map(normalizeForComparison).filter(v => v !== undefined);
        return filtered.length > 0 ? filtered : undefined;
      }
      if (isRecord(obj)) {
        const result: ConfigRecord = {};
        for (const [key, value] of Object.entries(obj)) {
          const normalized = normalizeForComparison(value);
          if (normalized !== undefined) {
            result[key] = normalized;
          }
        }
        return Object.keys(result).length > 0 ? result : undefined;
      }
      if (obj === '') return undefined;
      return obj;
    };

    // Deep comparison using sorted JSON stringify
    const sortedStringify = (obj: unknown): string => {
      if (obj === null || obj === undefined) return 'null';
      if (Array.isArray(obj)) {
        return '[' + obj.map(sortedStringify).join(',') + ']';
      }
      if (isRecord(obj)) {
        const keys = Object.keys(obj).sort();
        return (
          '{' + keys.map(k => JSON.stringify(k) + ':' + sortedStringify(obj[k])).join(',') + '}'
        );
      }
      return JSON.stringify(obj);
    };

    // Check if a value is "effectively empty" (only false/null/undefined/empty values)
    // e.g. { enabled: false } is semantically the same as no section at all
    const isEffectivelyEmpty = (obj: unknown): boolean => {
      if (obj === null || obj === undefined || obj === '') return true;
      if (Array.isArray(obj)) return obj.length === 0;
      if (typeof obj === 'object') {
        return Object.values(obj).every(v => isEffectivelyEmpty(v));
      }
      return false;
    };

    const normalizedNew = normalizeForComparison(newFormData);
    const normalizedOriginal = normalizeForComparison(originalData[sectionName]);

    let hasChanges: boolean;
    if (isEffectivelyEmpty(normalizedNew) && isEffectivelyEmpty(normalizedOriginal)) {
      hasChanges = false;
    } else {
      const newDataStr = sortedStringify(normalizedNew);
      const originalDataStr = sortedStringify(normalizedOriginal);
      hasChanges = newDataStr !== originalDataStr;
    }
    console.log(
      '📝 hasChanges:',
      hasChanges,
      'new:',
      normalizedNew,
      'original:',
      normalizedOriginal
    );

    if (hasChanges) {
      console.log('✅ Setting unsavedChanges to true for:', sectionName);
      setUnsavedChanges((prevUnsavedChanges: Record<string, boolean>) => ({
        ...prevUnsavedChanges,
        [sectionName]: true,
      }));
    } else {
      console.log('❌ Setting unsavedChanges to false for:', sectionName);
      setUnsavedChanges((prevUnsavedChanges: Record<string, boolean>) => ({
        ...prevUnsavedChanges,
        [sectionName]: false,
      }));
    }
  };

  /**
   * Restore section to original state (before changes)
   */
  const restoreSection = (sectionName: string) => {
    // Get original value, defaulting to empty array for array sections
    const arraySections = [
      'event',
      'binary_sensor',
      'local_inputs',
      'remote_inputs',
      'output',
      'output_group',
      'cover',
      'cover_group',
      'modbus',
      'modbus_devices',
      'areas',
      'sensor',
      'virtual_energy_sensor',
      'remote_devices',
      'remote_outputs',
      'board_sensors',
      'ds2482',
    ];
    const defaultValue = arraySections.includes(sectionName) ? [] : {};
    const originalValue =
      originalData[sectionName] !== undefined ? originalData[sectionName] : defaultValue;

    setFormData((prevFormData: SettingsFormData) => ({
      ...prevFormData,
      [sectionName]: JSON.parse(JSON.stringify(originalValue)), // Deep copy
    }));
    setUnsavedChanges((prevUnsavedChanges: Record<string, boolean>) => ({
      ...prevUnsavedChanges,
      [sectionName]: false,
    }));
  };

  /**
   * Save a specific section
   */
  // The areas of a connected Home Assistant, read again on every section, when
  // the controller says they changed, and on coming back to this tab (in case
  // the websocket was down meanwhile): a form offers the ones the controller
  // lacks, the Areas page imports them.
  const [haAreas, setHaAreas] = useState<HaArea[]>([]);
  useEffect(() => {
    let cancelled = false;
    const read = () => {
      axios.get('/api/native/areas', { timeout: 30000 })
        .then(({ data }) => { if (!cancelled) setHaAreas(Array.isArray(data?.areas) ? data.areas : []); })
        // Not an administrator, or the native API off: nothing to offer.
        .catch(() => { if (!cancelled) setHaAreas([]); });
    };
    const onVisible = () => { if (document.visibilityState === 'visible') read(); };
    read();
    document.addEventListener('visibilitychange', onVisible);
    const stopListening = addGlobalMessageListener((message) => {
      if (message.event_type === 'client_areas') read();
    });
    return () => {
      cancelled = true;
      document.removeEventListener('visibilitychange', onVisible);
      stopListening();
    };
  }, [activeSection]);
  const haAreasContext: HaAreasContextValue = {
    areas: haAreas,
    addArea: (name) => {
      const current = formData.areas ?? [];
      const { areas, ids } = withAreas(current, [name]);
      if (areas.length !== current.length) handleSectionChange('areas', areas);
      return ids[0];
    },
  };

  /** Save a section and reload it; whether it was stored, which a failed reload does not change. */
  const saveSection = async (sectionName: string, dataOverride?: unknown): Promise<boolean> => {
    if (!formReady) return false;
    const savedFrom = formData[sectionName];
    // Given what to save: the form was changed in the same step, and is not rendered yet.
    const overridden = dataOverride !== undefined;
    // With more than one bus every saved device names its bus. The ids are
    // the saved section's, which is what the server checks the devices against.
    if (sectionName === 'modbus_devices') {
      const devices = dataOverride !== undefined ? dataOverride : formData.modbus_devices;
      if (Array.isArray(devices)) {
        const busIds = busIdsOf(originalData.modbus);
        dataOverride = devices.map((device: ConfigRecord) => withExplicitBus(device, busIds));
      }
    }
    console.log('🔄 saveSection called for:', sectionName);
    console.log('📦 formData[sectionName]:', formData[sectionName]);
    console.log('📦 dataOverride:', dataOverride);
    console.log('📦 unsavedChanges[sectionName]:', unsavedChanges[sectionName]);

    // Use dataOverride if provided, otherwise use formData
    const dataToUse = dataOverride !== undefined ? dataOverride : formData[sectionName];

    // Allow saving empty arrays (e.g., when user deletes all items)
    if (dataToUse === undefined || dataToUse === null) {
      console.log('❌ data is undefined/null, returning early');
      return false;
    }

    // Validate boneio section - name is required if any other field is set
    if (sectionName === 'boneio') {
      const boneioData = formData.boneio;
      const hasOtherFields = boneioData?.version || boneioData?.device_type;
      const hasName = boneioData?.name && boneioData.name.trim() !== '';

      if (hasOtherFields && !hasName) {
        console.log('❌ boneio section has version/device_type but no name');
        setSaveStatus(prev => ({ ...prev, [sectionName]: 'error' }));
        alert(
          t('boneio_config.name_required_error') ||
          'Name is required when version or device type is selected'
        );
        setTimeout(() => {
          setSaveStatus(prev => ({ ...prev, [sectionName]: 'idle' }));
        }, 3000);
        return false;
      }
    }

    // Validate virtual_energy_sensor - IDs must be unique
    if (sectionName === 'virtual_energy_sensor' && Array.isArray(dataToUse)) {
      const ids = new Set<string>();
      const duplicates: string[] = [];

      for (const sensor of dataToUse as { id?: string; name?: string }[]) {
        // Generate ID from name if not provided (same logic as backend)
        const sensorId =
          sensor.id ||
          (sensor.name
            ? sensor.name
              .toLowerCase()
              .replace(/[^a-z0-9]+/g, '_')
              .replace(/^_|_$/g, '')
            : '');
        if (sensorId) {
          if (ids.has(sensorId)) {
            duplicates.push(sensorId);
          } else {
            ids.add(sensorId);
          }
        }
      }

      if (duplicates.length > 0) {
        console.log('❌ Duplicate virtual_energy_sensor IDs:', duplicates);
        setSaveStatus(prev => ({ ...prev, [sectionName]: 'error' }));
        alert(
          `${t('virtual_energy_sensor.duplicate_id_error') || 'Duplicate sensor IDs detected'}: ${duplicates.join(', ')}. ${t('virtual_energy_sensor.unique_id_required') || 'Each sensor must have a unique ID or name.'}`
        );
        setTimeout(() => {
          setSaveStatus(prev => ({ ...prev, [sectionName]: 'idle' }));
        }, 3000);
        return false;
      }
    }

    setSaveStatus(prev => ({ ...prev, [sectionName]: 'saving' }));

    // An area added in the form but not saved yet is written first when the
    // section about to be saved puts an entry in it: the controller refuses a
    // reference to an area it does not have. Refused, and nothing else is saved.
    const namesNewArea = sectionName !== 'areas' && namesUnsavedArea(dataToUse, originalData.areas);
    if (namesNewArea && Array.isArray(formData.areas)) {
      const areas = formData.areas.map(a => ({ id: a.id, name: a.name }));
      try {
        await axios.put('/api/config/areas', areas, { timeout: 30000 });
        setStored({ areas: JSON.parse(JSON.stringify(formData.areas)) });
        setUnsavedChanges(prev => ({ ...prev, areas: false }));
      } catch (error) {
        console.error('Error saving the new area:', error);
        setSaveStatus(prev => ({ ...prev, [sectionName]: 'error' }));
        alert(`${t('outputs.new_area_save_failed')}\n${describeSaveError(error, t)}`);
        setTimeout(() => setSaveStatus(prev => ({ ...prev, [sectionName]: 'idle' })), 5000);
        return false;
      }
    }

    // A remote output picked in an action editor is written first: the
    // section about to be saved names it. Refused, and nothing else is saved.
    try {
      const flushed = await flushPendingRemoteOutputs(dataToUse);
      if (flushed) {
        mergeWrittenEntries({ section: 'remote_outputs', entries: flushed.entries });
      }
    } catch (error) {
      console.error('Error saving the new remote output:', error);
      setSaveStatus(prev => ({ ...prev, [sectionName]: 'error' }));
      alert(`${t('zigbee.entry_save_failed')}\n${describeSaveError(error, t)}`);
      setTimeout(() => setSaveStatus(prev => ({ ...prev, [sectionName]: 'idle' })), 5000);
      return false;
    }

    const save = { asked: false };
    saving.current.set(sectionName, save);
    /** Not saving any more, unless a later save of the section is under way. */
    const ended = () => saving.current.get(sectionName) === save && saving.current.delete(sectionName);
    try {
      const sectionInfo = sections.find(s => s.name === sectionName);
      const toMinimalConfig = (data: unknown): unknown => (sectionName === 'local_inputs' && Array.isArray(data)
        // Each type by its own defaults: they differ, e.g. in bounce_time.
        ? (['binary_sensor', 'event'] as const).flatMap(type =>
          asSaved(data.filter(item => item._type === type), originalData[sectionName], pickInputVariantSchema(sectionInfo?.schema, type)) as ConfigRecord[])
        : asSaved(data, originalData[sectionName], sectionInfo?.schema, sectionInfo?.uiSchema));

      // Once it is written. What was edited meanwhile is still to be saved,
      // also when that put back what was there before this save.
      const markSaved = () => {
        const edited = !overridden && !sameData(formRef.current[sectionName], savedFrom);
        setSaveStatus(prev => ({ ...prev, [sectionName]: 'success' }));
        setUnsavedChanges(prev => ({ ...prev, [sectionName]: edited }));
        setChangedElsewhere(prev => prev.filter(s => s !== sectionName));
        // A copy: the form goes on with its own.
        setStored({ [sectionName]: JSON.parse(JSON.stringify(dataToUse)) });
        if (dataOverride !== undefined && !edited) {
          setFormData(prev => ({ ...prev, [sectionName]: JSON.parse(JSON.stringify(dataToUse)) }));
        }
      };

      // Special handling for mcp23017 - use data directly from form without transformations
      let minimalConfig: unknown;
      if (sectionName === 'mcp23017') {
        // For mcp23017, use data directly - form already provides clean data
        // Convert addresses to integers for backend
        minimalConfig = Array.isArray(dataToUse)
          ? dataToUse.map((entry: { id?: string; address?: string | number; inverted?: boolean; init_sleep?: string | number } | null) => {
            if (entry && entry.address !== undefined) {
              let addr = entry.address;
              // Convert to integer
              if (typeof addr === 'string') {
                if (addr.startsWith('0x') || addr.startsWith('0X')) {
                  addr = parseInt(addr, 16);
                } else {
                  addr = parseInt(addr, 10);
                }
              }
              // Ensure valid number
              if (isNaN(addr)) {
                addr = entry.id === 'mcp_left' ? 0x20 : 0x21;
              }
              // Every other field (init_sleep, inverted) goes back as it was.
              return { ...entry, address: addr };
            }
            return entry;
          })
          : dataToUse;
      } else {
        minimalConfig = toMinimalConfig(dataToUse);
      }

      // Send converted data to backend
      console.log('Sending config for section:', sectionName);
      console.log('Data:', minimalConfig);

      // remote_inputs is now a standard section — saved directly via PUT /api/config/remote_inputs

      // Handle composite sections — split and save each YAML key separately
      if (COMPOSITE_SECTIONS[sectionName]) {
        const yamlKeys = COMPOSITE_SECTIONS[sectionName];

        // Split items by _type back into separate arrays
        const splitByType = (config: unknown): Record<string, ConfigRecord[]> => {
          const buckets: Record<string, ConfigRecord[]> = {};
          for (const key of yamlKeys) {
            buckets[key] = [];
          }
          for (const item of (Array.isArray(config) ? config : []) as ConfigRecord[]) {
            const type = item._type as string | undefined;
            if (type && buckets[type]) {
              const { _type, ...rest } = item;
              buckets[type].push(rest);
            }
          }
          return buckets;
        };
        const buckets = splitByType(minimalConfig);

        // The last saved state, put through the same steps, so a key whose
        // list did not change is neither written nor reloaded. Editing one
        // event input used to rewrite binary_sensor too and reload both.
        const saved = originalData[sectionName];
        const savedBuckets = saved !== undefined
          ? splitByType(toMinimalConfig(JSON.parse(JSON.stringify(saved))))
          : null;
        const changedKeys = yamlKeys.filter(
          (key) => !savedBuckets || JSON.stringify(buckets[key]) !== JSON.stringify(savedBuckets[key])
        );

        // Save each changed YAML key separately
        for (const key of changedKeys) {
          console.log(`📤 Saving composite key ${key}:`, buckets[key]);
          await axios.put(`/api/config/${key}`, buckets[key], {
            timeout: 30000, // Large configs can take seconds on ARM; the web section reloads Caddy
          });
        }

        // Saved, before the reload: what is edited while it runs is not.
        markSaved();

        // Determine reload strategy based on section type
        // local_inputs (binary_sensor + event) supports hot-reload with granular change detection
        if (sectionName === 'local_inputs') {
          // Granular reload: only reload sub-sections that actually changed
          const sectionsToReload = changedKeys;

          if (sectionsToReload.length > 0) {
            try {
              setIsReloading(true);
              // No need to call loadConfiguration() - formData already has
              // the values that were sent.
              await reloadSections(sectionsToReload);
            } finally {
              setIsReloading(false);
            }
          }
        } else {
          // Other composite sections (e.g. board_sensors) require restart
          setRestartRequired(true);
        }

        setTimeout(() => {
          setSaveStatus(prev => ({ ...prev, [sectionName]: 'idle' }));
        }, 3000);
        return true;
      }

      const bodyData = JSON.stringify(minimalConfig);
      console.log('📤 Sending to backend:', bodyData);

      const response = await axios.put<{ restart_required?: boolean; restart_pending?: boolean }>(`/api/config/${sectionName}`, minimalConfig, {
        timeout: 30000, // Large configs (e.g. WLED effects/palettes) take seconds on ARM; the web section reloads Caddy
      });
      const result = response.data;

      if (response.status === 200) {
        markSaved();

        // The controller says whether anything still waits for a restart: a
        // section put back as it runs takes the banner down again.
        if (typeof result.restart_pending === 'boolean') {
          setRestartRequired(result.restart_pending);
        } else if (result.restart_required) {
          setRestartRequired(true);
        }

        // Check overlay mismatch after saving boneio section with version change
        if (sectionName === 'boneio') {
          const newVersion = String((dataToUse as ConfigRecord)?.version || '');
          const oldVersion = String(originalData.boneio?.version || '');
          if (newVersion && newVersion !== oldVersion) {
            checkOverlayAfterVersionChange(newVersion);
          }
        }

        // Trigger reload for sections that support hot-reload
        if (RELOADED_AFTER_SAVE.includes(sectionName)) {
          try {
            setIsReloading(true);
            // A failure is shown by the notice. The configuration is stored
            // either way, so what follows does not depend on it.
            await reloadSections([sectionName]);

            // The reload may have changed other sections that depend on
            // this one: all are read again, and what is unsaved stays. Its
            // own save is written, so this one is read with them.
            ended();
            const all = allSections();
            await followStoredSections(all, new Set(all));

            // Refresh config context so navigation updates (e.g., irrigation menu visibility)
            if (sectionName === 'template' || sectionName === 'irrigation') {
              await refreshConfig();
            }
          } catch (refreshError) {
            console.warn(`⚠️ Error reading the configuration after ${sectionName}:`, refreshError);
          } finally {
            setIsReloading(false);
          }
        }

        // Clear success status after 3 seconds
        setTimeout(() => {
          setSaveStatus(prev => ({ ...prev, [sectionName]: 'idle' }));
        }, 3000);
        return true;
      } else {
        throw new Error(`Server returned ${response.status}`);
      }
    } catch (error) {
      console.error('Error saving section:', error);
      setSaveStatus(prev => ({ ...prev, [sectionName]: 'error' }));
      // A refused save names each problem and where it is (422 detail.errors);
      // the error badge alone gives no way to find the entry to fix, and is
      // behind the dialog an entry was saved from.
      alert(`${t('settings.section_save_failed')}\n${describeSaveError(error, t)}`);

      // Clear error status after 5 seconds
      setTimeout(() => {
        setSaveStatus(prev => ({ ...prev, [sectionName]: 'idle' }));
      }, 5000);
      return false;
    } finally {
      // What is unsaved is only up to date once this is rendered: nothing is told before the read.
      if (ended() && save.asked) void followStoredSections([sectionName], new Set([sectionName]));
    }
  };


  /**
   * Normalize schema to fix common issues
   */

  useEffect(() => {
    let isMounted = true;

    const loadConfigurationSafe = async () => {
      if (!isMounted) return;
      await loadConfiguration();
    };

    loadConfigurationSafe();

    return () => {
      isMounted = false;
    };
  }, []);

  // Something saved the configuration on the server (adding a found Edge
  // Input 4 writes remote_devices and remote_inputs): reload, so a later save
  // here does not write the stale copy back over it. Entries appended to one
  // section are only taken into it: the edits elsewhere stay.
  useEffect(() => {
    const reload = (ev: Event) => {
      const saved = (ev as CustomEvent<Partial<SavedEntries & SavedSections> | undefined>).detail;
      if (saved?.sections) {
        invalidateConfigCache();
        void followStoredSections(saved.sections);
        return;
      }
      if (saved?.section && Array.isArray(saved.entries)) {
        mergeWrittenEntries(saved as SavedEntries);
        return;
      }
      // The cached copy is from before that save.
      invalidateConfigCache();
      void loadConfiguration();
    };
    window.addEventListener(CONFIG_SAVED_ELSEWHERE, reload);
    return () => window.removeEventListener(CONFIG_SAVED_ELSEWHERE, reload);
  }, [loadConfiguration, mergeWrittenEntries, followStoredSections]);

  // It may have been repaired since, in the file editor or elsewhere.
  const configLoadErrorRef = useRef(configLoadError);
  configLoadErrorRef.current = configLoadError;
  useEffect(() => {
    if (configLoadErrorRef.current !== null && !(activeSection in STANDALONE_SECTIONS)) void loadConfiguration();
  }, [activeSection, loadConfiguration]);

  // A change made elsewhere (Home Assistant, the MCP server, another tab)
  // reaches the editor as config_reload. A section with nothing unsaved takes
  // the stored version; one with unsaved edits keeps them and says so. A
  // reload tells its start and its end: what was read since the start is as
  // it is stored, and read again only for what the devices have by then.
  const readSinceStart = useRef<Set<string>>(new Set());
  useEffect(() => addGlobalMessageListener((message) => {
    if (!isConfigReloadEvent(message)) return;
    if (configLoadErrorRef.current !== null) {
      void loadConfiguration();
      return;
    }
    // With those this page has not known so far.
    const names = message.sections.includes('all') ? allSections() : pageSections(message.sections);
    const known = readSinceStart.current;
    const next = new Set<string>();
    readSinceStart.current = next;
    if (message.done === false) void followStoredSections(names).then(read => read.forEach(s => next.add(s)));
    else void followStoredSections(names, known);
  }), [followStoredSections, loadConfiguration]);

  const takeChangedElsewhere = (section: string) => {
    void takeStoredSection(section);
    setUnsavedChanges(prev => ({ ...prev, [section]: false }));
    setChangedElsewhere(prev => prev.filter(s => s !== section));
  };

  // A save about to reload all of it: unsaved changes go with the reload.
  useEffect(() => {
    const ask = (ev: Event) => {
      if (!Object.values(unsavedChanges).some(Boolean)) return;
      (ev as CustomEvent<ReloadAsk>).detail.answers.push(
        askFirst({
          title: t('remote_devices.add'),
          description: t('settings.reload_drops_unsaved'),
          danger: true,
        }),
      );
    };
    window.addEventListener(CONFIG_RELOAD_ASK, ask);
    return () => window.removeEventListener(CONFIG_RELOAD_ASK, ask);
  }, [unsavedChanges, t, askFirst]);

  // Put a section in the URL once the list is known.
  //
  // This fills in the address rather than navigating, so it goes through
  // `navigate(..., { replace: true })` and not navigateToSection: that one
  // closes the mobile section sheet, which the phone opens on a bare /settings
  // for the user to pick from — it flashed for a second and vanished. Replace
  // also keeps Back from landing on /settings and being bounced forward again.
  useEffect(() => {
    if (sections.length === 0) return;
    const exists = (name: string) => sections.some(s => s.name === name);

    // Arriving at /settings with nothing else to go on: resume where this
    // browser last was. Falling straight to sections[0] is what made every
    // visit start at Areas regardless of where the last one ended.
    if (!section) {
      navigate(`/settings/${exists(activeSection) ? activeSection : sections[0].name}`, { replace: true });
      return;
    }

    // A section that is not in the list — renamed, removed, or hidden because
    // the hardware does not have it (known only once the config is in). The
    // first one is a safe landing.
    const hidden = formReady && !configSections.some(s => s.name === section);
    if (!exists(section) || hidden) {
      navigate(`/settings/${sections[0].name}`, { replace: true });
    }
  }, [section, sections, activeSection, navigate, formReady, configSections]);

  // Debug console.log for active section
  useEffect(() => {
    const activeSection_data = sections.find(s => s.name === activeSection);
    if (activeSection_data) {
      console.log(`=== ACTIVE SECTION: ${activeSection} ===`);
      console.log('Config data:', formData[activeSection]);
      console.log('Original schema:', activeSection_data.schema);
      console.log('Normalized schema:', activeSection_data.normalizedSchema);
      console.log('UI schema:', activeSection_data.uiSchema);
      console.log('===============================');
    }
  }, [activeSection, sections, formData]);

  const activeSection_data = sections.find(s => s.name === activeSection);
  const activeSectionDef = ALL_SECTIONS.find(s => s.name === activeSection);
  const activeSectionTitle = activeSectionDef
    ? t(activeSectionDef.translationKey)
    : (t(`sections.${activeSection}`) || activeSection_data?.name || activeSection);
  const activeSectionDescription = t(`sections.descriptions.${activeSection}`, { defaultValue: '' });

  /**
   * Whether this section is committed as a whole — which is what the action
   * bar at the bottom offers. The standalone pages are not: they act on the
   * operating system the moment you press their own buttons, so there is
   * nothing to save. Binding matrix and the YAML editor save themselves.
   */
  const hasSectionSave =
    !StandaloneComponent &&
    activeSection !== 'binding_matrix' &&
    activeSection !== 'yaml_editor' &&
    Boolean(activeSection_data);

  /**
   * The column the header and the action bar centre themselves on.
   *
   * The open page reports its own column through SectionColumnContext, which
   * is the only thing that knows it for certain. The guess below is what the
   * header uses for the frame before the page has mounted — right for every
   * section that does not say otherwise, so nothing visibly settles into
   * place on arrival.
   */
  const [pageWidth, setPageWidth] = useState<SettingsPageWidth | null>(null);
  const reportSectionColumn = useCallback(
    (width: SettingsPageWidth | null) => setPageWidth(width),
    [],
  );
  const guessedWidth: SettingsPageWidth =
    activeSection === 'binding_matrix'
      ? 'full'
      : ARRAY_SECTIONS.includes(activeSection as (typeof ARRAY_SECTIONS)[number])
        ? 'wide'
        : 'form';
  const sectionWidth = pageWidth ?? guessedWidth;

  /**
   * The save published by a hand-written page, if it has one.
   *
   * Those pages are not committed by the machinery above — they hold their
   * own state and call their own endpoint — but the button belongs in the
   * same place as everyone else's, so they register it and the shell draws
   * it. Withdrawn on unmount, which is what changing section does.
   */
  const [standaloneSave, setStandaloneSave] = useState<SectionSaveRegistration | null>(null);
  const registerSectionSave = useCallback(
    (registration: SectionSaveRegistration | null) => setStandaloneSave(registration),
    [],
  );

  const sectionDirty = unsavedChanges[activeSection] || false;
  // A list saves each change by itself. The bar is there only for what is left
  // in the form, such as an area added in another form that was then closed.
  const showsActionBar = hasSectionSave && formReady
    && (sectionDirty || !ARRAY_SECTIONS.includes(activeSection as (typeof ARRAY_SECTIONS)[number]));

  const anyUnsaved = Object.values(unsavedChanges).some(Boolean);
  const pageUnsaved = standaloneSave?.dirty ?? false;
  useEffect(() => setUnsaved({ settings: anyUnsaved, page: pageUnsaved }), [anyUnsaved, pageUnsaved]);
  useEffect(() => () => setUnsaved({ settings: false, page: false }), []);

  const saveActiveSection = async () => {
    await saveSection(activeSection);
  };

  const restoreActiveSection = () => {
    restoreSection(activeSection);
  };
  const docsDock = useDocsDock();

  return (
    <div className="settings-scope flex flex-col lg:flex-row h-full relative">
      {confirmDialog}
      {/* Global loading overlay - fixed to viewport */}
      {isReloading && (
        <div className="fixed inset-0 bg-base-100/80 backdrop-blur-sm z-50 flex items-center justify-center">
          <div className="flex flex-col items-center gap-4 p-8 bg-base-200 rounded-2xl shadow-xl">
            <span className="loading loading-spinner loading-lg text-primary"></span>
            <div className="text-center">
              <p className="text-lg font-semibold text-base-content">
                {t('settings.reloading_config')}
              </p>
              <p className="text-sm text-base-content/70">{t('settings.wait_changes')}</p>
            </div>
          </div>
        </div>
      )}

      {/* Overlay change dialog */}
      <OverlayChangeDialog
        open={overlayDialog.open}
        currentOverlay={overlayDialog.currentOverlay}
        expectedOverlay={overlayDialog.expectedOverlay}
        newVersion={overlayDialog.newVersion}
        overlayAvailable={overlayDialog.overlayAvailable}
        isChanging={isChangingOverlay}
        changeResult={overlayChangeResult}
        changeError={overlayChangeError}
        onApply={async () => {
          const success = await applyOverlayChange();
          // Trigger restart after successful overlay change
          if (success) {
            try {
              await axios.post('/api/restart');
            } catch {
              // Expected — server is restarting
            }
          }
        }}
        onDismiss={dismissDialog}
      />

      {/* Restart required toast - persistent, with restart button */}
      {restartRequired && (
        <div className="toast toast-top toast-center z-50">
          <div className="alert alert-error shadow-lg">
            <svg
              xmlns="http://www.w3.org/2000/svg"
              className="stroke-current shrink-0 h-6 w-6"
              fill="none"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth="2"
                d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z"
              />
            </svg>
            <div>
              <h3 className="font-bold">⚠️ {t('settings.app_restart_required')}</h3>
              <div className="text-xs">{t('settings.config_changed')}</div>
            </div>
            <button
              className="btn btn-sm btn-warning"
              onClick={handleRestart}
              disabled={isRestarting}
            >
              {isRestarting ? (
                <>
                  <span className="loading loading-spinner loading-xs"></span>
                  {t('settings.restarting')}
                </>
              ) : (
                `🔄 ${t('settings.restart_now')}`
              )}
            </button>
          </div>
        </div>
      )}

      {/* Restarting overlay */}
      {isRestarting && (
        <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-100">
          <div className="flex flex-col items-center gap-4 p-8 bg-base-200 rounded-2xl shadow-xl">
            <span className="loading loading-spinner loading-lg text-warning"></span>
            <div className="text-center">
              <p className="text-lg font-semibold text-base-content">
                {t('settings.restarting_app')}
              </p>
              <p className="text-sm text-base-content/70">{t('settings.page_reload')}</p>
            </div>
          </div>
        </div>
      )}

      {/* Sidebar with section tabs */}
      <SettingsSidebar
        sections={sections}
        configSections={configSections}
        activeSection={activeSection}
        saveStatus={saveStatus}
        unsavedChanges={unsavedChanges}
        isSidebarOpen={isSidebarOpen}
        onSidebarToggle={setIsSidebarOpen}
        onNavigate={navigateToSection}
      />

      {/* Main content area */}
      {/* Whatever the open page draws, it tells the shell how wide its column
          is from in here, so the header and the action bar can sit on it. */}
      <SectionColumnContext.Provider value={reportSectionColumn}>
      <ThresholdsContext.Provider value={thresholds}>
      <div ref={contentRef} className="flex-1 flex flex-col overflow-hidden lg:min-h-0 pb-14 lg:pb-0">
        {/* Render header for all sections except yaml_editor (which is a full-height code editor) */}
        {activeSection !== 'yaml_editor' && (
          <SectionHeader
            sectionName={activeSection}
            sectionTitle={activeSectionTitle}
            sectionDescription={activeSectionDescription}
            width={sectionWidth}
          >
            <DocsHelpButton section={activeSection} open={docsDock.open} onToggle={docsDock.toggle} />
          </SectionHeader>
        )}

        {/* Content area */}
        {configLoadError !== null && !StandaloneComponent ? (
          /* In place of the sections built from the configuration only. The
             standalone ones open without it: the file editor, the backups
             and the factory reset are what puts it right. */
          <div className="flex flex-col items-center gap-4 px-6 py-16 text-center">
            <p className="text-base-content/70 max-w-md">{t('settings.config_load_failed')}</p>
            <p role="alert" className="max-w-2xl font-mono text-sm wrap-anywhere">{configLoadError}</p>
            <div className="flex flex-wrap justify-center gap-2">
              <button className="btn btn-primary btn-sm" onClick={() => navigateToSection('yaml_editor')}>
                {t('settings.open_file_editor')}
              </button>
              <button className="btn btn-outline btn-sm" onClick={() => void loadConfiguration()}>
                {t('settings.config_load_retry')}
              </button>
            </div>
          </div>
        ) : activeSection === 'yaml_editor' ? (
          <Suspense fallback={<div className="flex justify-center py-12"><span className="loading loading-ring loading-lg text-primary" /></div>}>
            <div className="flex-1 overflow-hidden h-full">
              {StandaloneComponent && <StandaloneComponent onRestartRequired={(needed = true) => setRestartRequired(needed)} onSectionSaved={(section) => void takeStoredSection(section)} />}
            </div>
          </Suspense>
        ) : StandaloneComponent ? (
          <Suspense fallback={<div className="flex justify-center py-12"><span className="loading loading-ring loading-lg text-primary" /></div>}>
            <SectionSaveContext.Provider value={registerSectionSave}>
              {/* The same column as the schema-driven branch below, and the
                  same shape whether or not a bar appears: swapping the
                  wrapper would remount the page, which would withdraw the
                  registration that asked for the bar in the first place. */}
              <div
                className={cn(
                  'stg-canvas flex-1 overflow-y-auto flex flex-col px-4 pt-4 sm:px-6 sm:pt-6 lg:px-8 lg:pt-8',
                  !standaloneSave && 'pb-4 sm:pb-6 lg:pb-8',
                )}
              >
                {/* The page decides its own column width through SettingsPage —
                    the shell only supplies the canvas and the outer padding. */}
                <div className={cn('flex-1', standaloneSave && 'pb-5')}>
                  <StandaloneComponent onRestartRequired={(needed = true) => setRestartRequired(needed)} onSectionSaved={(section) => void takeStoredSection(section)} />
                </div>

                {standaloneSave && (
                  <SettingsActionBar
                    dirty={standaloneSave.dirty}
                    saving={standaloneSave.saving}
                    saveDisabled={standaloneSave.disabled}
                    width={standaloneSave.width ?? sectionWidth}
                    onSave={standaloneSave.onSave}
                    labels={{
                      save: standaloneSave.label ?? t('settings.save'),
                      restore: t('settings.restore'),
                      unsaved: t('settings.unsaved_changes'),
                    }}
                  />
                )}
              </div>
            </SectionSaveContext.Provider>
          </Suspense>
        ) : activeSection === 'binding_matrix' ? (
          <Suspense fallback={<div className="flex justify-center py-12"><span className="loading loading-ring loading-lg text-primary" /></div>}>
            <div className="stg-canvas flex-1 overflow-y-auto p-4 sm:p-6 lg:p-8">
              <BindingMatrix
                formData={formData}
                sections={sections}
                onSaveSection={saveSection}
                onUpdateFormData={(section: string, data: ConfigRecord[]) => {
                  setFormData(prev => ({ ...prev, [section]: data }));
                  setUnsavedChanges(prev => ({ ...prev, [section]: true }));
                }}
              />
            </div>
          </Suspense>
        ) : activeSection_data && (
          /* A column, so the action bar can be pushed to the bottom edge when
             the section is short. Without it the bar landed wherever the
             content happened to end — a full-width rule with a lone button
             floating in the middle of an empty page. */
          <div className={cn(
            'stg-canvas flex-1 overflow-y-auto flex flex-col px-4 pt-4 sm:px-6 sm:pt-6 lg:px-8 lg:pt-8',
            !showsActionBar && 'sm:pb-1 lg:pb-3',
          )}>
            {/* Grows to fill a short section, so the bar below stays at the
                bottom edge; the padding keeps the last card off it. */}
            <div className="flex-1 pb-5">
              {changedElsewhere.includes(activeSection) && (
                <div role="alert" className="alert alert-warning mb-4">
                  <span>{t('settings.changed_elsewhere')}</span>
                  <button type="button" className="btn btn-sm whitespace-nowrap" onClick={() => takeChangedElsewhere(activeSection)}>
                    {t('settings.take_stored_version')}
                  </button>
                </div>
              )}
              {formReady ? <HaAreasContext.Provider value={haAreasContext}><SectionContent
                activeSection={activeSection}
                activeSectionData={activeSection_data}
                formData={formData}
                originalData={originalData}
                isDirty={sectionDirty}
                schemaLoaded={schemaLoaded}
                editItemName={editItemName || undefined}
                addItemFor={addItemFor || undefined}
                onEditItemOpened={clearEditParam}
                addDevice={addDevice}
                onSectionChange={handleSectionChange}
                onSaveSection={saveSection}
                onLoxValidationChange={setLoxFormValid}
              /></HaAreasContext.Provider> : (
                <div className="flex justify-center py-16">
                  <span className="loading loading-spinner loading-lg text-primary" />
                </div>
              )}
            </div>

            {/* The one place a form is committed from, at every width. */}
            {showsActionBar && (
              <SettingsActionBar
                dirty={sectionDirty}
                saving={saveStatus[activeSection] === 'saving'}
                saveDisabled={
                  activeSection === 'lox_udp' && !loxFormValid
                }
                width={sectionWidth}
                onSave={() => void saveActiveSection()}
                onRestore={restoreActiveSection}
                labels={{
                  save: t('settings.save'),
                  restore: t('settings.restore'),
                  unsaved: t('settings.unsaved_changes'),
                }}
              />
            )}
          </div>
        )}

      </div>
      </ThresholdsContext.Provider>
      </SectionColumnContext.Provider>
      <DocsDock section={activeSection} open={docsDock.open} onClose={docsDock.close} />
    </div>
  );
}

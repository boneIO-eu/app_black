import React, { useState, useEffect, useRef } from 'react';
import axios from '@/api/axios';
import { copyToClipboard } from '@/utils/clipboard';
import { FaPlus, FaDownload, FaUpload, FaCheck, FaWandMagicSparkles } from 'react-icons/fa6';
import { useTranslation } from '../../hooks/useTranslation';

// Extracted components & hooks
import { useItemActions } from './hooks/useItemActions';
import { remoteOutputId } from './ActionFields/helpers';
import { resolveId } from './helpers/slugifyId';
import { useImportExport } from './hooks/useImportExport';
import { validateItem, areAllItemsUsed } from './helpers/itemValidation';
import TableRenderer from './components/TableRenderer';
import EditItemDialog from './components/EditItemDialog';
import DeleteConfirmDialog from './components/DeleteConfirmDialog';
import ImportDialog from './components/ImportDialog';
import TemplatePicker from './components/TemplatePicker';
import { AddModbusDeviceWizard } from './AddModbusDeviceWizard';
import type { AffectedAction } from './hooks/useItemActions';
import type { AutodiscoveredDevice } from './tables/RemoteDeviceTable';
import type { OutputGroupRecord } from './ActionFields/types';
import { ACTION_COVER_OPTIONS, ACTION_OUTPUT_OPTIONS, ACTION_TYPE_OPTIONS } from './ActionFields/options';
import type { BinarySensorEntity, CoverEntity, EventEntity, OutputEntity, RemoteDeviceEntity } from '@/types/config';
import { isRecord, type ConfigRecord, type JsonSchema } from '@/types/jsonSchema';

interface Area {
  id: string;
  name: string;
}

/** The keys this widget reads by name on an item of any section. */
interface ItemKeys {
  id?: string;
  name?: string;
  boneio_input?: string;
  boneio_output?: string;
  device_id?: string;
  output_id?: string;
  input_id?: string;
  output_type?: string;
  open_relay?: string;
  close_relay?: string;
  address?: string | number;
  model?: string;
}

export interface ArrayTableWidgetProps {
  value: ConfigRecord[];
  onChange: (value: ConfigRecord[]) => void;
  schema: JsonSchema;
  title?: string;
  uiSchema?: ConfigRecord;
  /** True while the section has unsaved edits; forwarded to the table. */
  isDirty?: boolean;
  /** Section-specific controls rendered next to "Add new", e.g. a wizard. */
  extraActions?: React.ReactNode;
  sectionType?: 'binary_sensor' | 'event' | 'local_inputs' | 'remote_inputs' | 'remote_outputs' | 'threshold' | 'output' | 'output_group' | 'cover' | 'cover_group' | 'modbus' | 'modbus_devices' | 'areas' | 'sensor' | 'virtual_energy_sensor' | 'remote_devices' | 'template' | 'adc' | 'board_sensors' | 'virtual_switch' | 'schedule' | 'other';
  deviceType?: string;
  allBinarySensors?: BinarySensorEntity[];
  allEvents?: EventEntity[];
  allOutputs?: OutputEntity[];
  allOutputGroups?: OutputGroupRecord[];
  allCovers?: CoverEntity[];
  /** The mcp23017 section, for outputs placed on an expander. */
  expanders?: { id?: string }[];
  allAreas?: Area[];
  allSensors?: ConfigRecord[];
  allModbusDevices?: ConfigRecord[];
  /** Ids of the saved Modbus buses, for the device form's bus select. */
  modbusBusIds?: string[];
  allVirtualEnergySensors?: ConfigRecord[];
  allRemoteDevices?: RemoteDeviceEntity[];
  allRemoteInputs?: ConfigRecord[];
  allVirtualSwitches?: ConfigRecord[];
  /** Saved (committed) data for comparison - items not in saved are shown as disabled */
  savedOutputs?: OutputEntity[];
  savedOutputGroups?: OutputGroupRecord[];
  savedCovers?: CoverEntity[];
  /** Callback to update events when orphaned actions need to be removed */
  onUpdateEvents?: (newEvents: EventEntity[]) => void;
  /** Callback to update binary_sensors when orphaned actions need to be removed */
  onUpdateBinarySensors?: (newBinarySensors: BinarySensorEntity[]) => void;
  /** Callback to save a section after orphaned actions are removed.
   * If data is provided, it will be saved directly instead of using formData.
   * Answers whether it was stored.
   */
  onSaveSection?: (sectionName: string, data?: unknown[]) => Promise<boolean>;
  /** Name of item to auto-open for editing (from URL query param) */
  editItemName?: string;
  /** Callback when edit item has been opened (to clear URL query param) */
  onEditItemOpened?: () => void;
  /** Remote device id: open a new remote_outputs/remote_inputs entry on it (from URL query param) */
  addItemFor?: string;
  /** A remote device to open for adding, filled in (from URL query params) */
  addDevice?: AutodiscoveredDevice;
}

/** Check if section is an input-type (binary_sensor, event, or merged local_inputs). */
const isInputSection = (s: string) => s === 'binary_sensor' || s === 'event' || s === 'local_inputs';

/** Whether the dialog's Save writes the section to the device, with no second Save on the section bar. */
const savesFromDialog = (s: string) => isInputSection(s) || s === 'output' || s === 'cover';

/**
 * Custom table widget for array sections (e.g. event, binary_sensor) with modal editing.
 * Uses regular table with Edit buttons, @rjsf form only appears in modal.
 * This prevents automatic onChange calls during editing.
 */
const ArrayTableWidget: React.FC<ArrayTableWidgetProps> = ({ value = [], onChange, schema, title: _title, uiSchema, sectionType = 'other', isDirty = false, extraActions, deviceType, allBinarySensors = [], allEvents = [], allOutputs = [], allOutputGroups = [], allCovers = [], expanders = [], allAreas = [], allSensors = [], allModbusDevices = [], modbusBusIds = [], allVirtualEnergySensors = [], allRemoteDevices = [], allRemoteInputs = [], allVirtualSwitches = [], savedOutputs, savedOutputGroups, savedCovers, onUpdateEvents, onUpdateBinarySensors, onSaveSection, editItemName, onEditItemOpened, addItemFor, addDevice }) => {
  const { t } = useTranslation();

  const [editingIndex, setEditingIndex] = useState<number | null>(null);
  const [editingItem, setEditingItem] = useState<ConfigRecord | null>(null);
  const [isModalOpen, setIsModalOpen] = useState(false);
  // Set while an entry committed from the modal is on its way to the device.
  const [itemSaving, setItemSaving] = useState(false);
  const [hasValidationErrors, setHasValidationErrors] = useState(false);
  const [attemptedSubmit, setAttemptedSubmit] = useState(false);
  const [interlockGroups, setInterlockGroups] = useState<string[]>([]);
  const [availableDallasSensors, setAvailableDallasSensors] = useState<{ address: string, type: string }[]>([]);
  // Snapshot of item when modal opened — used for dirty tracking
  const originalItemRef = useRef<string | null>(null);

  // Delete confirmation state
  const [deleteConfirmOpen, setDeleteConfirmOpen] = useState(false);
  const [deleteIndex, setDeleteIndex] = useState<number | null>(null);
  const [affectedActions, setAffectedActions] = useState<AffectedAction[]>([]);

  // Template picker & AI wizard
  const [showTemplatePicker, setShowTemplatePicker] = useState(false);
  const editItemProcessedRef = useRef<string | null>(null);
  const [wizardCopied, setWizardCopied] = useState(false);
  const [isModbusWizardOpen, setIsModbusWizardOpen] = useState(false);

  // Extracted hooks
  const { findItemsUsingArea, findAffectedActions, removeOrphanedActions } = useItemActions({
    allEvents, allBinarySensors, allOutputs, allOutputGroups, allCovers,
    allSensors, allModbusDevices, allVirtualEnergySensors,
    onUpdateEvents, onUpdateBinarySensors,
  });

  const {
    fileInputRef, importDialogOpen, importData, importMode, importError,
    setImportMode, handleExport, handleFileSelect, confirmImport, cancelImport,
  } = useImportExport({ sectionType, value, onChange });

  // ─── Data Fetching ──────────────────────────────────────────────

  // Collect interlock groups from config data + runtime API.
  // Config data is the primary source (works even when outputs are not instantiated).
  useEffect(() => {
    if (sectionType !== 'output' && sectionType !== 'remote_outputs') return;

    // 1. Extract groups from all config items (local + remote outputs)
    const configGroups = new Set<string>();
    const scanItem = (item: { interlock_group?: unknown }) => {
      const g = item?.interlock_group;
      if (Array.isArray(g)) {
        g.forEach((name: string) => { if (name) configGroups.add(name); });
      } else if (typeof g === 'string' && g) {
        configGroups.add(g);
      }
    };
    allOutputs.forEach(scanItem);
    value.forEach(scanItem);

    // 2. Merge with runtime API (may have groups not yet in config)
    axios.get('/api/interlock-groups')
      .then(res => {
        (res.data.groups || []).forEach((g: string) => configGroups.add(g));
        setInterlockGroups(Array.from(configGroups).sort());
      })
      .catch(() => {
        // API failed — use config-only groups
        setInterlockGroups(Array.from(configGroups).sort());
      });
  }, [sectionType, allOutputs, value]);

  const handleInterlockGroupCreated = (groupName: string) => {
    setInterlockGroups(prev => prev.includes(groupName) ? prev : [...prev, groupName].sort());
  };

  useEffect(() => {
    if (sectionType === 'sensor') {
      // All boards use kernel 1-Wire subsystem (/sys/bus/w1/devices/)
      axios.get('/api/onewire/scan')
        .then(res => {
          const devices = (res.data.devices || []) as { address: string; family_name: string; error?: string }[];
          setAvailableDallasSensors(
            devices
              .filter(d => d.address && !d.error)
              .map(d => ({ address: d.address, type: d.family_name || 'DS18B20' }))
          );
        })
        .catch(() => setAvailableDallasSensors([]));
    }
  }, [sectionType]);

  // ─── Auto-Open from URL ─────────────────────────────────────────

  useEffect(() => {
    if (!editItemName) {
      // Gone from the URL: the next "go to entry" on the same one opens it again.
      if (editItemProcessedRef.current && !editItemProcessedRef.current.startsWith('add:')) editItemProcessedRef.current = null;
      return;
    }
    if (value.length === 0 || editItemProcessedRef.current === editItemName) return;

    // `cover:<id>` asks for the cover of a remote cover and output with one id.
    const exact = sectionType === 'remote_outputs' ? value.findIndex((item: ItemKeys) => claim(item) === editItemName) : -1;
    const index = exact !== -1 ? exact : value.findIndex((item: ItemKeys) => {
      if (item.name === editItemName || item.id === editItemName) return true;
      if (item.boneio_input === editItemName || item.boneio_output === editItemName) return true;
      // Opened from the Remote devices screen by the id the entry is registered under.
      if (sectionType === 'remote_outputs' && remoteOutputId(item) === editItemName) return true;
      if (sectionType === 'remote_inputs' && `${item.device_id}_${item.input_id}` === editItemName) return true;
      // A virtual switch without an explicit id goes by its slugified name.
      if (sectionType === 'virtual_switch' && resolveId(item) === editItemName) return true;
      if (sectionType === 'cover' && item.open_relay && item.close_relay) {
        if (`cover_${item.open_relay}_${item.close_relay}`.toLowerCase().replace(/ /g, '_') === editItemName) return true;
      }
      if (sectionType === 'modbus_devices' && item.address && item.model) {
        if (`${item.address}_${item.model}`.toLowerCase().replace(/ /g, '_') === editItemName) return true;
      }
      return false;
    });

    if (index !== -1) {
      editItemProcessedRef.current = editItemName;
      const item = { ...value[index] };
      if (isInputSection(sectionType) && item.id && !item.name) {
        item.name = item.id;
        delete item.id;
      }
      setEditingItem(item);
      setEditingIndex(index);
      originalItemRef.current = JSON.stringify(item);
      setHasValidationErrors(false);
      setAttemptedSubmit(false);
      setIsModalOpen(true);
      onEditItemOpened?.();
    }
  }, [editItemName, value, sectionType, onEditItemOpened]);

  // A new entry on the device the Remote devices screen was showing.
  useEffect(() => {
    // Gone from the URL: the next link to the same device opens a form again.
    if (!addItemFor) {
      if (editItemProcessedRef.current?.startsWith('add:')) editItemProcessedRef.current = null;
      return;
    }
    if (sectionType !== 'remote_outputs' && sectionType !== 'remote_inputs') return;
    if (editItemProcessedRef.current === `add:${addItemFor}`) return;
    const device = allRemoteDevices.find((d) => d.id === addItemFor);
    if (!device) return;
    editItemProcessedRef.current = `add:${addItemFor}`;
    setEditingIndex(null);
    setEditingItem({ device_id: addItemFor, remote_source: device.protocol || 'esphome_api' });
    originalItemRef.current = null;
    setHasValidationErrors(false);
    setAttemptedSubmit(false);
    setIsModalOpen(true);
    onEditItemOpened?.();
  }, [addItemFor, allRemoteDevices, sectionType, onEditItemOpened]);

  // ─── CRUD Handlers ──────────────────────────────────────────────

  const handleEdit = (index: number) => {
    const item: ConfigRecord = JSON.parse(JSON.stringify(value[index]));
    if (isInputSection(sectionType) && item.id && !item.name) {
      item.name = item.id;
      delete item.id;
    }
    setEditingItem(item);
    setEditingIndex(index);
    originalItemRef.current = JSON.stringify(item);
    setHasValidationErrors(false);
    setAttemptedSubmit(false);
    setIsModalOpen(true);
  };

  /**
   * Duplicate an item: deep-copy it, adjust id/name to avoid conflicts,
   * then open it as a new item for editing.
   */
  const handleDuplicate = (index: number) => {
    const item: ConfigRecord = JSON.parse(JSON.stringify(value[index]));
    // Append suffix to avoid id/name collision
    if (item.id) item.id = `${item.id}_copy`;
    if (item.name) item.name = `${item.name} (copy)`;
    // For irrigation zones, also reset zone IDs to avoid conflicts
    if (item.zones && Array.isArray(item.zones)) {
      item.zones = item.zones.map((z: ConfigRecord) => ({
        ...z,
        id: z.id ? `${z.id}_copy` : undefined,
      }));
    }
    setEditingItem(item);
    setEditingIndex(null); // null = creating a new item
    originalItemRef.current = null;
    setHasValidationErrors(false);
    setAttemptedSubmit(false);
    setIsModalOpen(true);
  };

  const handleAdd = () => {
    setEditingIndex(null);
    if (sectionType === 'modbus_devices') {
      setIsModbusWizardOpen(true);
      return;
    }
    if (sectionType === 'remote_devices') {
      setEditingItem({ protocol: 'mqtt', device_type: 'boneio_black' });
    } else if (sectionType === 'template') {
      setShowTemplatePicker(true);
      return;
    } else if (sectionType === 'local_inputs') {
      setEditingItem({ _type: 'event' });
    } else if (sectionType === 'board_sensors') {
      // The form shows LM75 at 0x48 for an item with no type, but the save
      // sorts items into lm75/ina219/... by _type and drops one without it.
      setEditingItem({ _type: 'lm75', address: 0x48 });
    } else if (sectionType === 'schedule') {
      // A clock trigger rather than sunset: it is valid on every device,
      // including one with no coordinates, where a sun trigger can never
      // resolve and the schedule would look configured and never fire.
      setEditingItem({ enabled: true, trigger: { type: 'time', at: '20:00', days: 'daily' }, actions: [] });
    } else {
      setEditingItem({});
    }
    originalItemRef.current = null;
    setHasValidationErrors(false);
    setAttemptedSubmit(false);
    setIsModalOpen(true);
  };

  const handleTemplatePlatformSelect = (platform: string) => {
    setShowTemplatePicker(false);
    setEditingItem({ platform, _autoId: true });
    originalItemRef.current = null;
    setHasValidationErrors(false);
    setAttemptedSubmit(false);
    setIsModalOpen(true);
  };

  const handleAddFromDiscovery = (device: AutodiscoveredDevice) => {
    setEditingIndex(null);
    if (device.protocol === 'esphome_api' || device.esphome_api) {
      setEditingItem({
        id: device.id, name: device.name || device.id, protocol: 'esphome_api', device_type: 'esphome',
        esphome_api: {
          host: device.esphome_api?.host || '', port: device.esphome_api?.port || 6053,
          password: device.esphome_api?.password || '', encryption_key: device.esphome_api?.encryption_key || '',
          switches: device.esphome_api?.switches || [], lights: device.esphome_api?.lights || [],
          covers: device.esphome_api?.covers || [],
        },
      });
    } else if (device.protocol === 'wled' || device.wled) {
      setEditingItem({
        id: device.id, name: device.name || device.id, protocol: 'wled', device_type: 'wled',
        wled: {
          host: device.wled?.host || '', port: device.wled?.port || 80,
          segments: device.wled?.segments || [],
          // Preserve cache-enriched fields so they survive save round-trips
          ...(device.wled?.effects ? { effects: device.wled.effects } : {}),
          ...(device.wled?.palettes ? { palettes: device.wled.palettes } : {}),
        },
      });
    } else {
      setEditingItem({
        id: device.id, name: device.name || device.id, protocol: device.protocol || 'mqtt',
        device_type: device.device_type || 'boneio_black',
        mqtt: { outputs: device.mqtt?.outputs || device.outputs || [], covers: device.mqtt?.covers || device.covers || [] },
      });
    }
    originalItemRef.current = null;
    setHasValidationErrors(false);
    setAttemptedSubmit(false);
    setIsModalOpen(true);
  };

  // Opened once per link: clearing the URL afterwards makes a later link a new object.
  const addDeviceProcessedRef = useRef<AutodiscoveredDevice | null>(null);
  useEffect(() => {
    if (!addDevice || sectionType !== 'remote_devices' || addDeviceProcessedRef.current === addDevice) return;
    addDeviceProcessedRef.current = addDevice;
    handleAddFromDiscovery(addDevice);
    onEditItemOpened?.();
  }, [addDevice, sectionType, onEditItemOpened]);

  const handleCancel = () => {
    // Closing mid-save would let another edit start on the list it replaces.
    if (itemSaving) return;
    setIsModalOpen(false);
    setEditingItem(null);
    setEditingIndex(null);
  };

  const handleSave = async (e?: { formData?: ConfigRecord }) => {
    if (itemSaving) return;
    setAttemptedSubmit(true);
    if (hasValidationErrors) {
      alert(t('array_table_widget.fix_validation_errors_before_saving'));
      return;
    }

    // Save is only offered while an item is open, so this is never null.
    const dataToSave = (e?.formData || editingItem) as ConfigRecord;
    const { isValid, errorMessage } = validateItem(sectionType, dataToSave, t);
    if (!isValid) {
      alert(errorMessage);
      return;
    }

    // Two entities with one id share MQTT topics and HA entity: the second
    // silently replaces the first. A cover keeps the id generated from its
    // first relays, so changing the relays or copying it is enough to collide.
    // An entry that already is a duplicate can still be edited under its id.
    const newId = getItemId(dataToSave);
    const taken = claim(dataToSave);
    const keptId = editingIndex !== null && claim(value[editingIndex]) === taken;
    if (newId && !keptId && value.some((item, i) => i !== editingIndex && claim(item) === taken)) {
      alert(t('array_table_widget.id_duplicate', { id: newId }));
      return;
    }

    // Clean legacy id/name duplication
    let cleanedData = { ...dataToSave };
    if (isInputSection(sectionType) && cleanedData.name && cleanedData.id) {
      delete cleanedData.id;
    }

    // Auto-generate template ID
    if (sectionType === 'template') {
      delete cleanedData._autoId;
      if (!cleanedData.id) {
        const baseName = ((cleanedData.name || cleanedData.platform || 'template') as string).toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '');
        const existingIds = new Set(value.filter((_, i) => i !== editingIndex).map((item) => item.id));
        let candidateId = baseName;
        let suffix = 2;
        while (existingIds.has(candidateId)) { candidateId = `${baseName}_${suffix}`; suffix++; }
        cleanedData.id = candidateId;
      }
    }

    const newValue = [...value];
    if (editingIndex !== null) {
      newValue[editingIndex] = cleanedData;
    } else {
      newValue.push(cleanedData);
    }

    // Such an entry is committed by its own Save: the device applies it in
    // place, so making the user confirm it again on the section bar bought
    // nothing, and whoever left the page without that lost every edit.
    // The modal stays open until it lands, which keeps the next edit from
    // starting on a list the finishing save is about to replace. Refused, it
    // stays with what was typed, and the form holds nothing of it.
    if (savesFromDialog(sectionType) && onSaveSection) {
      setItemSaving(true);
      try {
        if (!await onSaveSection(sectionType, newValue)) return;
      } catch (err) {
        console.warn('Saving the section failed:', err);
        return;
      } finally {
        setItemSaving(false);
      }
    } else {
      onChange(newValue);
    }

    setIsModalOpen(false);
    setEditingItem(null);
    setEditingIndex(null);
  };

  // ─── Delete Logic ───────────────────────────────────────────────

  const getItemId = (item: ItemKeys): string => {
    if (sectionType === 'output') return item.id || item.boneio_output || '';
    if (sectionType === 'output_group' || sectionType === 'cover_group') return item.id || '';
    if (sectionType === 'cover') return item.id || (item.open_relay && item.close_relay ? `cover_${item.open_relay}_${item.close_relay}`.toLowerCase() : '');
    if (sectionType === 'remote_outputs') return remoteOutputId(item);
    if (sectionType === 'remote_inputs') {
      return item.id || (item.device_id && item.input_id ? `${item.device_id}_${item.input_id}` : '');
    }
    if (sectionType === 'remote_devices' || sectionType === 'modbus' || sectionType === 'threshold') return item.id || '';
    return '';
  };

  const isCoverItem = (item: ItemKeys): boolean =>
    sectionType === 'cover' || sectionType === 'cover_group'
    || (sectionType === 'remote_outputs' && item.output_type === 'cover');

  // Remote covers are registered apart from remote outputs: one id may name one of each.
  const claim = (item: ItemKeys): string => {
    const id = getItemId(item);
    return id && sectionType === 'remote_outputs' && isCoverItem(item) ? `cover:${id}` : id;
  };

  const handleDelete = (index: number) => {
    const item = value[index];


    if (sectionType === 'areas') {
      // An area entry always carries its id; nothing else is keyed by it.
      const affected = findItemsUsingArea(item.id as string);
      if (affected.length > 0) {
        setDeleteIndex(index);
        setAffectedActions(affected);
        setDeleteConfirmOpen(true);
        return;
      }
    }

    if (sectionType === 'remote_devices') {
      // Its entries stay, listed as without a device until moved or deleted.
      const deviceId = item.id as string;
      const entries = [
        ...allOutputs.filter((o) => o.device_id === deviceId)
          .map((o) => ({ type: t('sections.remote_outputs'), name: String(o.name || remoteOutputId(o)), actionType: '' })),
        ...allRemoteInputs.filter((i) => i.device_id === deviceId)
          .map((i) => ({ type: t('sections.remote_inputs'), name: String(i.name || i.id || ''), actionType: '' })),
      ];
      if (entries.length > 0) {
        setDeleteIndex(index);
        setAffectedActions(entries);
        setDeleteConfirmOpen(true);
        return;
      }
    }

    if (['output', 'output_group', 'cover', 'cover_group', 'remote_outputs'].includes(sectionType)) {
      const itemId = getItemId(item);
      const affected = findAffectedActions(itemId, isCoverItem(item));
      if (affected.length > 0) {
        setDeleteIndex(index);
        setAffectedActions(affected);
        setDeleteConfirmOpen(true);
        return;
      }
    }

    onChange(value.filter((_, i) => i !== index));
  };

  const confirmDelete = async () => {
    if (deleteIndex === null) return;
    const item = value[deleteIndex];

    if (sectionType === 'areas' || sectionType === 'remote_devices') {
      const newValue = value.filter((_, i) => i !== deleteIndex);
      onChange(newValue);
      setDeleteConfirmOpen(false);
      setDeleteIndex(null);
      setAffectedActions([]);
      if (onSaveSection) await onSaveSection(sectionType, newValue);
      return;
    }

    const itemId = getItemId(item);
    const hasEventActions = affectedActions.some(a => a.type === t('array_table_widget.event'));
    const hasBSActions = affectedActions.some(a => a.type === t('array_table_widget.binary_sensor'));
    const { updatedEvents, updatedSensors } = removeOrphanedActions(itemId, isCoverItem(item));

    const newValue = value.filter((_, i) => i !== deleteIndex);
    onChange(newValue);
    setDeleteConfirmOpen(false);
    setDeleteIndex(null);
    setAffectedActions([]);

    if (onSaveSection) {
      await onSaveSection(sectionType, newValue);
      if (hasEventActions && updatedEvents) await onSaveSection('event', updatedEvents);
      if (hasBSActions && updatedSensors) await onSaveSection('binary_sensor', updatedSensors);
    }
  };

  const cancelDelete = () => {
    setDeleteConfirmOpen(false);
    setDeleteIndex(null);
    setAffectedActions([]);
  };

  // ─── AI Wizard ──────────────────────────────────────────────────

  const handleAiWizard = async () => {
    try {
      const { buildAiWizardPrompt } = await import('./helpers/aiWizardPrompt');
      const entityType = sectionType === 'event' ? 'event' : 'binary_sensor';
      const getEnum = (path: string) => (path.split('.').reduce<unknown>((o, k) => (isRecord(o) ? o[k] : undefined), schema) || []) as string[];
      const actionTypeOptions = getEnum('items.properties.actions.properties.single.items.properties.action.enum') ||
        getEnum('items.properties.actions.properties.pressed.items.properties.action.enum') ||
        ACTION_TYPE_OPTIONS;
      const actionOutputOptions = getEnum('items.properties.actions.properties.single.items.properties.action_output.enum') ||
        getEnum('items.properties.actions.properties.pressed.items.properties.action_output.enum') ||
        ACTION_OUTPUT_OPTIONS;
      const actionCoverOptions = getEnum('items.properties.actions.properties.single.items.properties.action_cover.enum') ||
        getEnum('items.properties.actions.properties.pressed.items.properties.action_cover.enum') ||
        ACTION_COVER_OPTIONS;

      const prompt = buildAiWizardPrompt({
        entityType, data: {}, schema,
        allOutputs, allOutputGroups, allCovers, allAreas, allRemoteDevices,
        allConfiguredInputs: value,
        actionTypeOptions, actionOutputOptions, actionCoverOptions,
      });
      await copyToClipboard(prompt);
      setWizardCopied(true);
      setTimeout(() => setWizardCopied(false), 3000);
    } catch (err) {
      console.error('Failed to copy wizard prompt:', err);
    }
  };

  // ─── Render ─────────────────────────────────────────────────────

  const allUsed = areAllItemsUsed(sectionType, value, schema, deviceType, allBinarySensors, allEvents);

  return (
    <div className="space-y-4">
      {/* Hidden file input for import */}
      <input type="file" ref={fileInputRef} onChange={handleFileSelect} accept=".yaml,.yml,.json" className="hidden" />

      {/* Toolbar */}
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          {/* Import / Export — icon-only on mobile */}
          <div className="tooltip tooltip-bottom" data-tip={t('import_export.export')}>
            <button onClick={handleExport} className="btn btn-ghost btn-sm btn-square" disabled={value.length === 0}>
              <FaDownload />
            </button>
          </div>
          <div className="tooltip tooltip-bottom" data-tip={t('import_export.import')}>
            <button onClick={() => fileInputRef.current?.click()} className="btn btn-ghost btn-sm btn-square">
              <FaUpload />
            </button>
          </div>

          {/* Same shape as the two beside it: an icon always, the label only
              where there is room. As a full-width outline button it was the
              one text control in a row of icons, and on a phone it squeezed
              "Add new" until its label wrapped. The icon carries the copied
              confirmation so the feedback survives without the label. */}
          {isInputSection(sectionType) && (
            <div className="tooltip tooltip-bottom" data-tip={t('event_form.ai_wizard_description')}>
              <button
                onClick={handleAiWizard}
                className="btn btn-ghost btn-sm gap-2 max-sm:btn-square"
              >
                {wizardCopied ? <FaCheck className="text-success" /> : <FaWandMagicSparkles />}
                <span className="hidden sm:inline">
                  {wizardCopied ? t('event_form.ai_prompt_copied_short') : t('event_form.ai_copy_wizard')}
                </span>
              </button>
            </div>
          )}
        </div>

        {/* Section-specific actions sit beside Add New, not adrift in the
            middle of the row where justify-between would put a third child. */}
        <div className="flex items-center gap-2">
          {extraActions}

          {/* Add New — primary action */}
          <div className={`tooltip tooltip-left ${allUsed ? 'tooltip-warning' : 'tooltip-info'}`}
            data-tip={allUsed ? (sectionType === 'output' ? t('outputs.all_outputs_used') : t('inputs.all_inputs_used')) : t('settings.add_new')}>
            <button onClick={handleAdd} className="btn btn-primary btn-sm" disabled={allUsed}>
              <FaPlus className="mr-1" />
              {t('settings.add_new')}
            </button>
          </div>
        </div>
      </div>

      {/* Table or empty state */}
      {value.length > 0 || sectionType === 'remote_devices' ? (
        <TableRenderer
          sectionType={sectionType}
          items={value}
          allAreas={allAreas}
          allOutputs={allOutputs}
          allCovers={allCovers}
          allRemoteDevices={allRemoteDevices}
          onEdit={handleEdit}
          onDelete={handleDelete}
          onDuplicate={sectionType === 'template' ? handleDuplicate : undefined}
          onAddFromDiscovery={handleAddFromDiscovery}
          isDirty={isDirty}
          modbusBusIds={modbusBusIds}
        />
      ) : (
        <div className="text-center py-8 text-base-content/60">
          <p>{t('settings.no_items')}</p>
          <p className="text-sm">{t('settings.click_add_new')}</p>
        </div>
      )}

      {/* Template Platform Picker */}
      <TemplatePicker open={showTemplatePicker} onOpenChange={setShowTemplatePicker} onSelect={handleTemplatePlatformSelect} />

      {/* Edit Modal */}
      <EditItemDialog
        open={isModalOpen}
        onOpenChange={(open) => { if (!itemSaving) setIsModalOpen(open); }}
        editingItem={editingItem}
        editingIndex={editingIndex}
        sectionType={sectionType}
        schema={schema}
        uiSchema={uiSchema}
        deviceType={deviceType}
        allBinarySensors={allBinarySensors}
        allEvents={allEvents}
        allOutputs={allOutputs}
        allOutputGroups={allOutputGroups}
        allCovers={allCovers}
        expanders={expanders}
        allAreas={allAreas}
        allSensors={allSensors}
        allModbusDevices={allModbusDevices}
        modbusBusIds={modbusBusIds}
        allRemoteDevices={allRemoteDevices}
        allRemoteInputs={allRemoteInputs}
        allVirtualSwitches={allVirtualSwitches}
        savedOutputs={savedOutputs}
        savedOutputGroups={savedOutputGroups}
        savedCovers={savedCovers}
        value={value}
        interlockGroups={interlockGroups}
        availableDallasSensors={availableDallasSensors}
        onChange={setEditingItem}
        onSave={handleSave}
        isSaving={itemSaving}
        onCancel={handleCancel}
        onValidationChange={setHasValidationErrors}
        onInterlockGroupCreated={handleInterlockGroupCreated}
        attemptedSubmit={attemptedSubmit}
        saveDisabled={hasValidationErrors || (editingIndex !== null && originalItemRef.current !== null && JSON.stringify(editingItem) === originalItemRef.current)}
        saveDisabledTitle={hasValidationErrors ? undefined : t('settings.no_changes_to_save')}
      />

      {/* Delete Confirmation */}
      <DeleteConfirmDialog
        open={deleteConfirmOpen}
        onOpenChange={setDeleteConfirmOpen}
        sectionType={sectionType}
        affectedActions={affectedActions}
        onConfirm={confirmDelete}
        onCancel={cancelDelete}
      />

      {/* Import Confirmation */}
      <ImportDialog
        open={importDialogOpen}
        onOpenChange={() => cancelImport()}
        importData={importData}
        importError={importError}
        importMode={importMode}
        onModeChange={setImportMode}
        onConfirm={confirmImport}
        onCancel={cancelImport}
      />

      {/* Modbus Device Wizard */}
      {sectionType === 'modbus_devices' && (
        <AddModbusDeviceWizard
          open={isModbusWizardOpen}
          onOpenChange={setIsModbusWizardOpen}
          allAreas={allAreas}
          allModbusDevices={value}
          busIds={modbusBusIds}
          onAdd={(deviceConfig) => {
            const newValue = [...value, deviceConfig];
            onChange(newValue);
          }}
        />
      )}
    </div>
  );
};

export default ArrayTableWidget;

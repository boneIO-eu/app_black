/**
 * BindingMatrix — Read-only matrix view showing all input→output bindings.
 *
 * Desktop: full cross-reference table (inputs as rows, outputs/covers as columns).
 * Mobile: accordion list of inputs with their bindings + unconfigured sections.
 */
import React, { useMemo, useState, useCallback, useRef, useEffect } from 'react';
import { useTranslation } from '@/hooks/useTranslation';
import {
  FaFilter, FaChevronDown, FaChevronUp, FaExclamationTriangle,
  FaCheckCircle, FaTimesCircle, FaEye, FaEyeSlash, FaPen,
  FaLightbulb, FaToggleOn, FaDoorOpen, FaWindowMaximize,
} from 'react-icons/fa';
import { FaFaucetDrip } from 'react-icons/fa6';
import clsx from 'clsx';
import EditItemDialog from './components/EditItemDialog';
import { SettingsPage, SettingsCard } from './ui';
import type { Action, AreaEntity, RemoteDeviceEntity } from '@/types/config';
import type { ConfigRecord, JsonSchema } from '@/types/jsonSchema';
import type { OutputGroupRecord } from './ActionFields/types';
import { useWithLiveLists } from '@/hooks/useLiveLists';
import { melodyLabel, remoteOutputId } from './ActionFields/helpers';
import { normalizeCover, normalizeCovers } from './helpers/coverUtils';

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

/** A single parsed binding from an input to an output/cover. */
interface Binding {
  clickType: string;
  actionType: string; // 'output' | 'cover'
  targetId: string;   // boneio_output / boneio_cover
  actionValue: string; // TOGGLE / ON / OFF / OPEN / CLOSE / STOP
  /** What a buzzer plays instead of being turned on. */
  melody?: string;
}

/** Resolved input row. */
interface InputRow {
  id: string;
  name: string;
  area?: string;
  type: 'local' | 'remote';
  /** Position in local_inputs / remote_inputs, where the editor finds the entry. */
  index: number;
  /** Distinguishes event (single/double/triple/long) from binary_sensor (pressed/released). */
  inputKind: 'event' | 'binary_sensor';
  remoteDevice?: string;
  bindings: Binding[];
}

/** Resolved output/cover column. */
interface OutputColumn {
  id: string;       // unique key used in matrix
  name: string;
  area?: string;
  /** A remote output that is not a cover is 'remote'; a remote cover is a 'cover' with a remoteDevice. */
  type: 'output' | 'cover' | 'remote' | 'group';
  /** The settings section holding the entry, and its position there. */
  section: string;
  index: number;
  remoteDevice?: string;
  outputType?: string; // 'light' | 'switch' | 'valve' | 'cover' | 'none'
}

/** Icon for output_type or cover type. */
function OutputTypeIcon({ outputType, className }: { outputType?: string; className?: string }) {
  switch (outputType) {
    case 'light': return <FaLightbulb className={clsx('text-warning', className)} />;
    case 'switch': return <FaToggleOn className={clsx('text-info', className)} />;
    case 'valve': return <FaFaucetDrip className={clsx('text-accent', className)} />;
    case 'cover': return <FaDoorOpen className={clsx('text-secondary', className)} />;
    case 'shutter':
    case 'blind':
    case 'curtain': return <FaWindowMaximize className={clsx('text-secondary', className)} />;
    default: return null;
  }
}

/** The parts of a settings section the matrix reads. */
interface ConfigSection {
  name: string;
  schema?: JsonSchema;
  normalizedSchema?: JsonSchema;
  uiSchema?: ConfigRecord;
}

/** A local_inputs / remote_inputs entry — only the fields the matrix reads. */
interface RawInput {
  id?: string;
  boneio_input?: string;
  pin?: string;
  name?: string;
  area?: string;
  /** Remote inputs: owning device, the input on it, and binary_sensor (default) or event. */
  device_id?: string;
  input_id?: string;
  mode?: string;
  /** Local inputs: the yaml section the entry came from (binary_sensor / event). */
  _type?: string;
  /** Keyed by click type (single, pressed, double_then_long, ...). */
  actions?: Record<string, Action[] | undefined>;
}

/** An output / cover / remote_outputs entry — only the fields the matrix reads. */
interface RawOutput {
  id?: string;
  name?: string;
  area?: string;
  output_type?: string;
  device_class?: string;
  device_id?: string;
  output_id?: string;
  open_relay?: string;
  close_relay?: string;
}

/** Settings form data, keyed by section name. */
interface BindingFormData {
  local_inputs?: RawInput[];
  remote_inputs?: RawInput[];
  output?: RawOutput[];
  cover?: RawOutput[];
  cover_group?: RawOutput[];
  remote_outputs?: RawOutput[];
  output_group?: OutputGroupRecord[];
  remote_devices?: RemoteDeviceEntity[];
  areas?: AreaEntity[];
  [section: string]: unknown;
}

/** i18n lookup, as returned by useTranslation(). */
type TFn = (key: string, opts?: Record<string, string | number>) => string;

interface BindingMatrixProps {
  formData: BindingFormData;
  sections: ConfigSection[];
  /** Answers whether it was stored. */
  onSaveSection: (sectionName: string, dataOverride?: ConfigRecord[]) => Promise<boolean>;
  onUpdateFormData: (section: string, data: ConfigRecord[]) => void;
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const CLICK_TYPE_LABELS: Record<string, string> = {
  single: '1×',
  double: '2×',
  triple: '3×',
  long: 'L',
  pressed: 'P',
  released: 'R',
  double_then_long: '2×L',
  single_then_long: '1×L',
  double_then_single: '2×1',
};

const ACTION_SHORT_KEYS: Record<string, string> = {
  TOGGLE: 'short_toggle',
  ON: 'short_on',
  OFF: 'short_off',
  OPEN: 'short_open',
  CLOSE: 'short_close',
  STOP: 'short_stop',
  SET_POSITION: 'short_set_position',
};

/**
 * Row colours per input kind — the same pair the input settings use
 * (event = primary, binary_sensor = warning), so a row reads as the kind
 * of input it is without opening it.
 *
 * The row header is sticky and cells scroll underneath it, so its tint is
 * mixed into base-100 rather than laid over it with alpha.
 */
const INPUT_KIND_STYLE: Record<InputRow['inputKind'], { header: string; headerHover: string; card: string; dot: string; labelKey: string }> = {
  event: {
    header: 'bg-[color-mix(in_oklab,var(--color-primary)_13%,var(--color-base-100))] shadow-[inset_3px_0_0_var(--color-primary)]',
    headerHover: 'bg-[color-mix(in_oklab,var(--color-primary)_22%,var(--color-base-100))] shadow-[inset_3px_0_0_var(--color-primary)]',
    card: 'border-l-4 border-l-primary',
    dot: 'bg-primary',
    labelKey: 'sections.event',
  },
  binary_sensor: {
    header: 'bg-[color-mix(in_oklab,var(--color-warning)_15%,var(--color-base-100))] shadow-[inset_3px_0_0_var(--color-warning)]',
    headerHover: 'bg-[color-mix(in_oklab,var(--color-warning)_25%,var(--color-base-100))] shadow-[inset_3px_0_0_var(--color-warning)]',
    card: 'border-l-4 border-l-warning',
    dot: 'bg-warning',
    labelKey: 'sections.binary_sensor',
  },
};

/** Full legend items for the legend card — keys reference binding_matrix.legend_* */
const CLICK_TYPE_LEGEND: { key: string; labelKey: string; icon: string }[] = [
  { key: 'single', labelKey: 'binding_matrix.legend_single', icon: '1×' },
  { key: 'double', labelKey: 'binding_matrix.legend_double', icon: '2×' },
  { key: 'triple', labelKey: 'binding_matrix.legend_triple', icon: '3×' },
  { key: 'long', labelKey: 'binding_matrix.legend_long', icon: 'L' },
  { key: 'pressed', labelKey: 'binding_matrix.legend_pressed', icon: 'P' },
  { key: 'released', labelKey: 'binding_matrix.legend_released', icon: 'R' },
];

const ACTION_LEGEND_KEYS: { labelKey: string; shortKey: string }[] = [
  { labelKey: 'actions.toggle', shortKey: 'actions.short_toggle' },
  { labelKey: 'actions.on', shortKey: 'actions.short_on' },
  { labelKey: 'actions.off', shortKey: 'actions.short_off' },
  { labelKey: 'actions.open', shortKey: 'actions.short_open' },
  { labelKey: 'actions.close', shortKey: 'actions.short_close' },
  { labelKey: 'actions.stop', shortKey: 'actions.short_stop' },
];

/** Map binding clickType → EventForm tab name. */
const CLICK_TYPE_TO_TAB: Record<string, string> = {
  single: 'single',
  double: 'double',
  triple: 'triple',
  long: 'long',
  pressed: 'pressed',
  released: 'released',
  double_then_long: 'sequences',
  single_then_long: 'sequences',
  double_then_single: 'sequences',
};

/**
 * Get a short label for a binding cell using i18n.
 * e.g. "1× PRZ" for single-click toggle (PL).
 */
export function bindingLabel(b: Binding, t: (key: string) => string): string {
  const click = CLICK_TYPE_LABELS[b.clickType] || b.clickType;
  const shortKey = b.melody ? 'short_melody' : ACTION_SHORT_KEYS[b.actionValue];
  const act = shortKey ? t(`actions.${shortKey}`) : b.actionValue;
  return `${click} ${act}`;
}

/**
 * Get a verbose label for tooltip using i18n.
 * e.g. "single → Przełącz"
 */
export function bindingTooltip(b: Binding, t: (key: string) => string): string {
  if (b.melody) return `${b.clickType} → ${melodyLabel(b.melody, t)}`;
  const actionKey = `actions.${b.actionValue.toLowerCase()}`;
  const translated = t(actionKey);
  const actionLabel = translated !== actionKey ? translated : b.actionValue;
  return `${b.clickType} → ${actionLabel}`;
}

/**
 * Extract target ID from an action definition.
 */
function extractTargetId(action: Action): { targetId: string; actionType: string; actionValue: string } {
  const actionType = action.action || 'output';
  if (actionType === 'output') {
    return { targetId: action.boneio_output || '', actionType, actionValue: action.action_output || 'TOGGLE' };
  }
  if (actionType === 'cover') {
    return { targetId: action.boneio_cover || '', actionType, actionValue: action.action_cover || 'TOGGLE' };
  }
  // mqtt, virtual_switch — no output column to bind to
  return { targetId: '', actionType, actionValue: action.action_output || action.action_cover || '' };
}

// ---------------------------------------------------------------------------
// Data extraction
// ---------------------------------------------------------------------------

/**
 * Parse all inputs (local + remote) into InputRow[].
 */
export function extractInputs(formData: BindingFormData): InputRow[] {
  const rows: InputRow[] = [];
  const clickTypes = ['single', 'double', 'triple', 'long', 'pressed', 'released',
    'double_then_long', 'single_then_long', 'double_then_single'];

  // Local inputs (event + binary_sensor via composite section 'local_inputs')
  const localInputs = formData.local_inputs || [];
  for (let i = 0; i < localInputs.length; i++) {
    const input = localInputs[i];
    const id = input.id || input.boneio_input || input.pin || `local_${i}`;
    const bindings: Binding[] = [];
    for (const ct of clickTypes) {
      const actions = input.actions?.[ct] || [];
      for (const action of actions) {
        const { targetId, actionType, actionValue } = extractTargetId(action);
        if (targetId) {
          bindings.push({ clickType: ct, actionType, targetId, actionValue, ...(action.melody && { melody: action.melody }) });
        }
      }
    }
    rows.push({
      id,
      name: input.name || input.id || input.boneio_input || input.pin || id,
      area: input.area || undefined,
      type: 'local',
      index: i,
      inputKind: input._type === 'binary_sensor' ? 'binary_sensor' : 'event',
      bindings,
    });
  }

  // Remote inputs
  const remoteInputs = formData.remote_inputs || [];
  for (let i = 0; i < remoteInputs.length; i++) {
    const input = remoteInputs[i];
    const device = input.device_id || '';
    const inputId = input.id || input.input_id || '';
    const id = device ? `${device}/${inputId}` : (inputId || `remote_${i}`);
    const bindings: Binding[] = [];
    for (const ct of clickTypes) {
      const actions = input.actions?.[ct] || [];
      for (const action of actions) {
        const { targetId, actionType, actionValue } = extractTargetId(action);
        if (targetId) {
          bindings.push({ clickType: ct, actionType, targetId, actionValue, ...(action.melody && { melody: action.melody }) });
        }
      }
    }
    rows.push({
      id,
      name: input.name || inputId || id,
      area: input.area || undefined,
      type: 'remote',
      index: i,
      inputKind: input.mode === 'event' ? 'event' : 'binary_sensor',
      remoteDevice: device,
      bindings,
    });
  }

  return rows;
}

/**
 * Extract all outputs and covers into OutputColumn[].
 */
export function extractOutputs(formData: BindingFormData): OutputColumn[] {
  const cols: OutputColumn[] = [];

  // Local outputs (skip output_type: cover/none — cover relays and disabled outputs)
  const outputs = formData.output || [];
  for (let i = 0; i < outputs.length; i++) {
    const o = outputs[i];
    if (o.output_type === 'cover' || o.output_type === 'none') continue;
    const id = o.id || `output_${i}`;
    cols.push({
      id,
      name: o.name || o.id || id,
      area: o.area || undefined,
      type: 'output',
      section: 'output',
      index: i,
      outputType: o.output_type,
    });
  }

  // Local covers (always type 'cover'; use device_class for sub-icon), under
  // the id actions use: cover_<open>_<close> when none is set
  const covers = formData.cover || [];
  for (let i = 0; i < covers.length; i++) {
    const c = covers[i];
    const id = normalizeCover(c, i).id;
    cols.push({
      id,
      name: c.name || id,
      area: c.area || undefined,
      type: 'cover',
      section: 'cover',
      index: i,
      outputType: c.device_class || 'cover',
    });
  }

  // Remote outputs, under the id output and cover actions reach them by
  const remoteOutputs = formData.remote_outputs || [];
  for (let i = 0; i < remoteOutputs.length; i++) {
    const ro = remoteOutputs[i];
    const id = remoteOutputId(ro) || `remote_out_${i}`;
    cols.push({
      id,
      name: ro.name || id,
      area: ro.area || undefined,
      type: (ro.output_type || '').toLowerCase() === 'cover' ? 'cover' : 'remote',
      section: 'remote_outputs',
      index: i,
      remoteDevice: ro.device_id || '',
      outputType: ro.output_type,
    });
  }

  // Output and cover groups: an action on a group binds the input as much as one on an output
  for (const section of ['output_group', 'cover_group'] as const) {
    const groups = (formData[section] || []) as RawOutput[];
    groups.forEach((g, i) => {
      if (!g.id) return;
      cols.push({
        id: g.id,
        name: g.name || g.id,
        area: g.area || undefined,
        type: 'group',
        section,
        index: i,
        outputType: section === 'cover_group' ? (g.device_class || 'cover') : g.output_type,
      });
    });
  }

  return cols;
}

// ---------------------------------------------------------------------------
// Sub-components
// ---------------------------------------------------------------------------

/** Statistics banner at the top. */
function StatsBanner({ inputs, outputs, t }: {
  inputs: InputRow[];
  outputs: OutputColumn[];
  t: TFn;
}) {
  const localInputs = inputs.filter(i => i.type === 'local');
  const remoteInputs = inputs.filter(i => i.type === 'remote');
  const localOutputs = outputs.filter(o => o.type === 'output');
  // A remote cover is a 'cover' column too; remoteDevice tells it apart
  const localCovers = outputs.filter(o => o.type === 'cover' && o.remoteDevice === undefined);
  const remoteOutputs = outputs.filter(o => o.type === 'remote');
  const remoteCovers = outputs.filter(o => o.type === 'cover' && o.remoteDevice !== undefined);

  const boundLocalInputs = localInputs.filter(i => i.bindings.length > 0);
  const boundRemoteInputs = remoteInputs.filter(i => i.bindings.length > 0);

  // Outputs that appear as target in any binding
  const allTargetIds = new Set(inputs.flatMap(i => i.bindings.map(b => b.targetId)));
  const boundLocalOutputs = localOutputs.filter(o => allTargetIds.has(o.id));
  const boundLocalCovers = localCovers.filter(o => allTargetIds.has(o.id));
  const boundRemoteOutputs = remoteOutputs.filter(o => allTargetIds.has(o.id));
  const boundRemoteCovers = remoteCovers.filter(o => allTargetIds.has(o.id));

  const totalBindings = inputs.reduce((sum, i) => sum + i.bindings.length, 0);

  return (
    <div className="gap-3 grid grid-cols-1 md:grid-cols-4 mb-4">
      {/* Local */}
      <div className="stg-inset space-y-1 p-3">
        <h4 className="font-semibold text-[11px] text-base-content/50 uppercase tracking-[0.08em]">{t('binding_matrix.local')}</h4>
        <p className="text-xs text-base-content/70">
          📥 {t('binding_matrix.inputs')}: {localInputs.length}
          <span className="ml-1 text-success">({boundLocalInputs.length} ✓)</span>
          <span className="ml-1 text-warning">({localInputs.length - boundLocalInputs.length} ○)</span>
        </p>
        <p className="text-xs text-base-content/70">
          💡 {t('binding_matrix.outputs')}: {localOutputs.length}
          <span className="ml-1 text-success">({boundLocalOutputs.length} ✓)</span>
          <span className="ml-1 text-warning">({localOutputs.length - boundLocalOutputs.length} ○)</span>
        </p>
        <p className="text-xs text-base-content/70">
          🚪 {t('binding_matrix.covers')}: {localCovers.length}
          <span className="ml-1 text-success">({boundLocalCovers.length} ✓)</span>
          <span className="ml-1 text-warning">({localCovers.length - boundLocalCovers.length} ○)</span>
        </p>
      </div>

      {/* Remote */}
      {(remoteInputs.length > 0 || remoteOutputs.length > 0 || remoteCovers.length > 0) && (
        <div className="space-y-1 rounded-xl border border-info/25 bg-info/8 p-3">
          <h4 className="font-semibold text-[11px] text-info uppercase tracking-[0.08em]">{t('binding_matrix.remote')}</h4>
          <p className="text-xs text-base-content/70">
            📥 {t('binding_matrix.inputs')}: {remoteInputs.length}
            <span className="ml-1 text-success">({boundRemoteInputs.length} ✓)</span>
            <span className="ml-1 text-warning">({remoteInputs.length - boundRemoteInputs.length} ○)</span>
          </p>
          <p className="text-xs text-base-content/70">
            📡 {t('binding_matrix.outputs')}: {remoteOutputs.length}
            <span className="ml-1 text-success">({boundRemoteOutputs.length} ✓)</span>
            <span className="ml-1 text-warning">({remoteOutputs.length - boundRemoteOutputs.length} ○)</span>
          </p>
          {remoteCovers.length > 0 && (
            <p className="text-xs text-base-content/70">
              🚪 {t('binding_matrix.covers')}: {remoteCovers.length}
              <span className="ml-1 text-success">({boundRemoteCovers.length} ✓)</span>
              <span className="ml-1 text-warning">({remoteCovers.length - boundRemoteCovers.length} ○)</span>
            </p>
          )}
        </div>
      )}

      {/* Total */}
      <div className="flex flex-col justify-center rounded-xl border border-primary/25 bg-primary/8 p-3">
        <p className="font-extrabold text-primary text-2xl">{totalBindings}</p>
        <p className="font-medium text-primary/70 text-xs">{t('binding_matrix.total_bindings')}</p>
      </div>

      {/* Legend */}
      <div className="stg-inset p-3">
        <h4 className="mb-1.5 font-semibold text-[11px] text-base-content/50 uppercase tracking-[0.08em]">{t('binding_matrix.legend')}</h4>
        {/* Wrapping rows rather than a fixed column count. This cell is a
            quarter of the card, so at ordinary window widths `grid-cols-2`
            gave each label ~80px and "Pojedyncze" ran straight over
            "Podwójne". Flowing items keep every label whole and put as many
            on a line as actually fit. */}
        <div className="flex flex-wrap gap-x-3 gap-y-0.5">
          {CLICK_TYPE_LEGEND.map(item => (
            <span key={item.key} className="text-xxs text-base-content/60 whitespace-nowrap">
              <span className="font-mono font-bold text-base-content/80">{item.icon}</span> {t(item.labelKey)}
            </span>
          ))}
        </div>
        <div className="flex flex-wrap gap-x-3 gap-y-0.5 mt-1.5 pt-1.5 border-base-content/10 border-t">
          {ACTION_LEGEND_KEYS.map(item => (
            <span key={item.shortKey} className="text-xxs text-base-content/60 whitespace-nowrap">
              <span className="font-mono font-bold text-base-content/80">{t(item.shortKey)}</span> {t(item.labelKey)}
            </span>
          ))}
        </div>
        <div className="flex flex-wrap gap-x-3 gap-y-0.5 mt-1.5 pt-1.5 border-base-content/10 border-t">
          {Object.values(INPUT_KIND_STYLE).map(kind => (
            <span key={kind.labelKey} className="flex items-center gap-1 text-xxs text-base-content/60 whitespace-nowrap">
              <span className={clsx('inline-block rounded-sm w-2.5 h-2.5', kind.dot)} /> {t(kind.labelKey)}
            </span>
          ))}
        </div>
      </div>
    </div>
  );
}

/**
 * The scrolling ancestor that moves the page up and down.
 *
 * Looked up rather than passed in: the matrix does not know it is mounted in
 * the settings pane, and hard-coding that selector here would break the first
 * time it is rendered somewhere else. Walking up for the nearest element that
 * actually scrolls vertically answers the same question without the coupling.
 */
function findVerticalScroller(from: HTMLElement | null): HTMLElement | null {
  let node = from?.parentElement ?? null;
  while (node && node !== document.body) {
    const overflowY = getComputedStyle(node).overflowY;
    const scrolls = overflowY === 'auto' || overflowY === 'scroll';
    if (scrolls && node.scrollHeight > node.clientHeight) return node;
    node = node.parentElement;
  }
  return null;
}

/** Unconfigured items section (mobile + desktop). */
function UnconfiguredSection({ inputs, outputs, t }: {
  inputs: InputRow[];
  outputs: OutputColumn[];
  t: TFn;
}) {
  const [showLocal, setShowLocal] = useState(true);
  const [showRemote, setShowRemote] = useState(true);

  const allTargetIds = new Set(inputs.flatMap(i => i.bindings.map(b => b.targetId)));

  const freeLocalInputs = inputs.filter(i => i.type === 'local' && i.bindings.length === 0);
  const freeLocalOutputs = outputs.filter(o => o.type === 'output' && !allTargetIds.has(o.id));
  const freeLocalCovers = outputs.filter(o => o.type === 'cover' && o.remoteDevice === undefined && !allTargetIds.has(o.id));

  const freeRemoteInputs = inputs.filter(i => i.type === 'remote' && i.bindings.length === 0);
  const freeRemoteOutputs = outputs.filter(o => o.type === 'remote' && !allTargetIds.has(o.id));
  const freeRemoteCovers = outputs.filter(o => o.type === 'cover' && o.remoteDevice !== undefined && !allTargetIds.has(o.id));

  const hasLocalFree = freeLocalInputs.length > 0 || freeLocalOutputs.length > 0 || freeLocalCovers.length > 0;
  const hasRemoteFree = freeRemoteInputs.length > 0 || freeRemoteOutputs.length > 0 || freeRemoteCovers.length > 0;

  if (!hasLocalFree && !hasRemoteFree) return null;

  return (
    <div className="space-y-3 mt-4">
      {/* Local unconfigured */}
      {hasLocalFree && (
        <div className="bg-warning/5 border border-warning/20 rounded-xl overflow-hidden">
          <button
            className="flex justify-between items-center hover:bg-warning/10 p-3 w-full font-semibold text-warning text-sm transition-colors"
            onClick={() => setShowLocal(!showLocal)}
          >
            <span className="flex items-center gap-2">
              <FaExclamationTriangle className="w-3.5 h-3.5" />
              {t('binding_matrix.unconfigured_local')}
            </span>
            {showLocal ? <FaChevronUp className="w-3 h-3" /> : <FaChevronDown className="w-3 h-3" />}
          </button>
          {showLocal && (
            <div className="space-y-2 p-3 pt-0">
              {freeLocalInputs.length > 0 && (
                <FreeItemList
                  title={`📥 ${t('binding_matrix.free_inputs')} (${freeLocalInputs.length})`}
                  items={freeLocalInputs.map(i => ({ id: i.id, name: i.name, area: i.area }))}
                />
              )}
              {freeLocalOutputs.length > 0 && (
                <FreeItemList
                  title={`💡 ${t('binding_matrix.free_outputs')} (${freeLocalOutputs.length})`}
                  items={freeLocalOutputs.map(o => ({ id: o.id, name: o.name, area: o.area }))}
                />
              )}
              {freeLocalCovers.length > 0 && (
                <FreeItemList
                  title={`🚪 ${t('binding_matrix.free_covers')} (${freeLocalCovers.length})`}
                  items={freeLocalCovers.map(o => ({ id: o.id, name: o.name, area: o.area }))}
                />
              )}
            </div>
          )}
        </div>
      )}

      {/* Remote unconfigured */}
      {hasRemoteFree && (
        <div className="bg-info/5 border border-info/20 rounded-xl overflow-hidden">
          <button
            className="flex justify-between items-center hover:bg-info/10 p-3 w-full font-semibold text-info text-sm transition-colors"
            onClick={() => setShowRemote(!showRemote)}
          >
            <span className="flex items-center gap-2">
              <FaExclamationTriangle className="w-3.5 h-3.5" />
              {t('binding_matrix.unconfigured_remote')}
            </span>
            {showRemote ? <FaChevronUp className="w-3 h-3" /> : <FaChevronDown className="w-3 h-3" />}
          </button>
          {showRemote && (
            <div className="space-y-2 p-3 pt-0">
              {freeRemoteInputs.length > 0 && (
                <FreeItemList
                  title={`📥 ${t('binding_matrix.free_remote_inputs')} (${freeRemoteInputs.length})`}
                  items={freeRemoteInputs.map(i => ({ id: i.id, name: i.name, area: i.area, badge: i.remoteDevice }))}
                />
              )}
              {freeRemoteOutputs.length > 0 && (
                <FreeItemList
                  title={`📡 ${t('binding_matrix.free_remote_outputs')} (${freeRemoteOutputs.length})`}
                  items={freeRemoteOutputs.map(o => ({ id: o.id, name: o.name, area: o.area, badge: o.remoteDevice }))}
                />
              )}
              {freeRemoteCovers.length > 0 && (
                <FreeItemList
                  title={`🚪 ${t('binding_matrix.free_covers')} (${freeRemoteCovers.length})`}
                  items={freeRemoteCovers.map(o => ({ id: o.id, name: o.name, area: o.area, badge: o.remoteDevice }))}
                />
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

/** Simple list of free (unbound) items. */
function FreeItemList({ title, items }: {
  title: string;
  items: { id: string; name: string; area?: string; badge?: string }[];
}) {
  return (
    <div>
      <p className="mb-1 font-semibold text-xs text-base-content/60">{title}</p>
      <div className="flex flex-wrap gap-1.5">
        {items.map(item => (
          <span
            key={item.id}
            className="gap-1 font-mono text-xxs badge badge-sm badge-ghost"
            title={item.id}
          >
            {item.name}
            {item.area && <span className="text-base-content/40">({item.area})</span>}
            {item.badge && <span className="text-info/60">[{item.badge}]</span>}
          </span>
        ))}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Desktop Matrix Table
// ---------------------------------------------------------------------------

function DesktopMatrix({ inputs, outputs, areaFilter, hideEmpty, t, onEditInput, onEditOutput }: {
  inputs: InputRow[];
  outputs: OutputColumn[];
  areaFilter: Set<string>;
  hideEmpty: boolean;
  t: TFn;
  onEditInput: (input: InputRow, clickType?: string) => void;
  onEditOutput: (output: OutputColumn) => void;
}) {
  const [hoverRow, setHoverRow] = useState<string | null>(null);
  const [hoverCol, setHoverCol] = useState<string | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const isMouseDown = useRef(false);
  const isDragging = useRef(false);
  const dragStartX = useRef(0);
  const dragStartY = useRef(0);
  const scrollStartX = useRef(0);
  const scrollStartY = useRef(0);
  /** The settings pane the matrix sits in — what dragging up and down moves. */
  const pageScroller = useRef<HTMLElement | null>(null);

  // Context menu for empty cells
  const [ctxMenu, setCtxMenu] = useState<{
    x: number; y: number; row: InputRow;
  } | null>(null);
  const longPressTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const handleCellContextMenu = useCallback((e: React.MouseEvent, row: InputRow, hasBindings: boolean) => {
    if (hasBindings) return; // only empty cells
    e.preventDefault();
    setCtxMenu({ x: e.clientX, y: e.clientY, row });
  }, []);

  /** Start long-press timer on mousedown/touchstart (empty cells only). */
  const handleLongPressStart = useCallback((e: React.MouseEvent | React.TouchEvent, row: InputRow, hasBindings: boolean) => {
    if (hasBindings) return;
    const coords = 'touches' in e
      ? { x: e.touches[0].clientX, y: e.touches[0].clientY }
      : { x: (e as React.MouseEvent).clientX, y: (e as React.MouseEvent).clientY };
    longPressTimer.current = setTimeout(() => {
      setCtxMenu({ ...coords, row });
      // Prevent subsequent click from firing
      longPressTimer.current = null;
    }, 500);
  }, []);

  /** Cancel long-press timer. */
  const handleLongPressEnd = useCallback(() => {
    if (longPressTimer.current) {
      clearTimeout(longPressTimer.current);
      longPressTimer.current = null;
    }
  }, []);

  // Close context menu on any click or another right-click
  useEffect(() => {
    if (!ctxMenu) return;
    let cleanup: (() => void) | null = null;
    // Defer listener registration so the opening event doesn't close the menu
    const raf = requestAnimationFrame(() => {
      const close = () => setCtxMenu(null);
      // Use bubbling (not capture) so that e.stopPropagation() on the
      // menu container can prevent this handler from firing when
      // clicking menu items.
      window.addEventListener('click', close);
      window.addEventListener('contextmenu', close, { capture: true });
      window.addEventListener('scroll', close, true);
      cleanup = () => {
        window.removeEventListener('click', close);
        window.removeEventListener('contextmenu', close, { capture: true });
        window.removeEventListener('scroll', close, true);
      };
    });
    return () => {
      cancelAnimationFrame(raf);
      cleanup?.();
    };
  }, [ctxMenu]);

  // OR area filter: show input if its area matches OR any of its bound outputs' area matches
  // show output if its area matches OR any bound input's area matches
  const outputAreaIndex = useMemo(() => {
    const map = new Map<string, string | undefined>();
    for (const o of outputs) map.set(o.id, o.area);
    return map;
  }, [outputs]);

  const filteredInputs = useMemo(() => {
    let result = inputs;
    if (areaFilter.size > 0) {
      result = result.filter(i => {
        const inputArea = i.area || '__none__';
        if (areaFilter.has(inputArea)) return true;
        return i.bindings.some(b => {
          const outArea = outputAreaIndex.get(b.targetId) || '__none__';
          return areaFilter.has(outArea);
        });
      });
    }
    if (hideEmpty) result = result.filter(i => i.bindings.length > 0);
    return result;
  }, [inputs, areaFilter, hideEmpty, outputAreaIndex]);

  const allTargetIds = useMemo(() => {
    return new Set(inputs.flatMap(i => i.bindings.map(b => b.targetId)));
  }, [inputs]);

  const inputAreaByTarget = useMemo(() => {
    // For each output id, collect areas of inputs that bind to it (using __none__ for no area)
    const map = new Map<string, Set<string>>();
    for (const input of inputs) {
      const area = input.area || '__none__';
      for (const b of input.bindings) {
        if (!map.has(b.targetId)) map.set(b.targetId, new Set());
        map.get(b.targetId)!.add(area);
      }
    }
    return map;
  }, [inputs]);

  const filteredOutputs = useMemo(() => {
    let result = outputs;
    if (areaFilter.size > 0) {
      result = result.filter(o => {
        const outArea = o.area || '__none__';
        if (areaFilter.has(outArea)) return true;
        const boundAreas = inputAreaByTarget.get(o.id);
        if (boundAreas) {
          for (const a of boundAreas) {
            if (areaFilter.has(a)) return true;
          }
        }
        return false;
      });
    }
    if (hideEmpty) result = result.filter(o => allTargetIds.has(o.id));
    return result;
  }, [outputs, areaFilter, hideEmpty, allTargetIds, inputAreaByTarget]);

  // Build lookup: inputId → targetId → Binding[]
  const matrixLookup = useMemo(() => {
    const map = new Map<string, Map<string, Binding[]>>();
    for (const input of filteredInputs) {
      const targets = new Map<string, Binding[]>();
      for (const b of input.bindings) {
        const existing = targets.get(b.targetId) || [];
        existing.push(b);
        targets.set(b.targetId, existing);
      }
      map.set(input.id, targets);
    }
    return map;
  }, [filteredInputs]);

  if (filteredInputs.length === 0 || filteredOutputs.length === 0) {
    return (
      <div className="py-12 text-base-content/40 text-center">
        <p className="text-sm">{t('binding_matrix.no_data')}</p>
      </div>
    );
  }

  return (
    <div
      ref={scrollRef}
      className="border border-base-300 rounded-xl overflow-x-auto cursor-grab active:cursor-grabbing select-none"
      onPointerDown={(e) => {
        // Mouse only. Touch already pans this box natively, and hijacking it
        // would take away the flick-to-scroll everyone expects on a phone.
        if (e.pointerType !== 'mouse' || e.button !== 0) return;
        isMouseDown.current = true;
        isDragging.current = false;
        dragStartX.current = e.clientX;
        dragStartY.current = e.clientY;
        scrollStartX.current = scrollRef.current?.scrollLeft || 0;
        pageScroller.current = findVerticalScroller(scrollRef.current);
        scrollStartY.current = pageScroller.current?.scrollTop || 0;
      }}
      onPointerMove={(e) => {
        if (!isMouseDown.current || !scrollRef.current) return;
        const dx = e.clientX - dragStartX.current;
        const dy = e.clientY - dragStartY.current;
        // Only start dragging after a 5px threshold, so a click on a cell is
        // still a click. Either axis can cross it — the grid is wide and the
        // page is long, and the gesture is the same one.
        if (!isDragging.current && (Math.abs(dx) > 5 || Math.abs(dy) > 5)) {
          isDragging.current = true;
          // Claim the pointer only once it is a drag, so an ordinary click
          // still lands on the cell under the cursor. From here the moves
          // keep coming even when the cursor leaves the table, which is what
          // dragging the page up and down needs.
          try {
            e.currentTarget.setPointerCapture(e.pointerId);
          } catch {
            // Capture is a nicety; the drag still works inside the box.
          }
        }
        if (isDragging.current) {
          scrollRef.current.scrollLeft = scrollStartX.current - dx;
          if (pageScroller.current) {
            pageScroller.current.scrollTop = scrollStartY.current - dy;
          }
        }
      }}
      onPointerUp={(e) => {
        if (e.currentTarget.hasPointerCapture?.(e.pointerId)) {
          e.currentTarget.releasePointerCapture(e.pointerId);
        }
        isMouseDown.current = false;
        isDragging.current = false;
      }}
      onPointerCancel={() => { isMouseDown.current = false; isDragging.current = false; }}
      onPointerLeave={() => {
        // Only relevant before the drag starts; once it has, the pointer is
        // captured and leaving the box no longer ends the gesture.
        if (!isDragging.current) isMouseDown.current = false;
      }}
      onClickCapture={(e) => {
        // If we were dragging, prevent the click from firing on cells
        if (isDragging.current) {
          e.stopPropagation();
          e.preventDefault();
        }
      }}
    >
      <table className="table table-xs w-auto">
        <thead>
          <tr>
            <th className="left-0 z-20 sticky bg-base-200 border-base-300 border-r min-w-30" />
            {filteredOutputs.map(col => (
              <th
                key={col.id}
                className={clsx(
                  'group/col bg-base-200 px-2 py-2 border-base-300 border-r min-w-20 font-bold text-xxs text-center whitespace-nowrap cursor-pointer',
                  hoverCol === col.id && 'bg-primary/10',
                )}
                onMouseEnter={() => setHoverCol(col.id)}
                onMouseLeave={() => setHoverCol(null)}
                onClick={() => onEditOutput(col)}
                title={t('binding_matrix.click_to_edit')}
              >
                <div className="flex justify-center items-center gap-1">
                  <OutputTypeIcon outputType={col.outputType} className="w-3 h-3 shrink-0" />
                  <span className="whitespace-nowrap">{col.name}</span>
                  <FaPen className="opacity-0 group-hover/col:opacity-40 w-2 h-2 transition-opacity shrink-0" />
                </div>
                {col.area ? (
                  <div className="font-normal text-xxs text-base-content/40 truncate">{col.area}</div>
                ) : (
                  <div className="font-normal text-xxs text-base-content/20">—</div>
                )}
                {col.remoteDevice && (
                  <div className="font-normal text-info/50 text-xxs truncate">{col.remoteDevice}</div>
                )}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {filteredInputs.map(row => {
            const targetMap = matrixLookup.get(row.id);
            return (
              <tr
                key={row.id}
                className={clsx(
                  'hover:bg-base-200/50',
                  hoverRow === row.id && 'bg-base-200/40',
                )}
                onMouseEnter={() => setHoverRow(row.id)}
                onMouseLeave={() => setHoverRow(null)}
              >
                <td
                  className={clsx(
                    'group/row left-0 z-10 sticky border-base-300 border-r font-medium text-xs cursor-pointer',
                    hoverRow === row.id
                      ? INPUT_KIND_STYLE[row.inputKind].headerHover
                      : INPUT_KIND_STYLE[row.inputKind].header,
                    row.bindings.length === 0 && 'text-base-content/30',
                  )}
                  onClick={() => onEditInput(row)}
                  title={`${t(INPUT_KIND_STYLE[row.inputKind].labelKey)}\n${t('binding_matrix.click_to_edit')}`}
                >
                  <div className="flex items-center gap-1 max-w-30 font-bold truncate" title={row.id}>
                    {row.name}
                    <FaPen className="opacity-0 group-hover/row:opacity-40 w-2.5 h-2.5 transition-opacity shrink-0" />
                  </div>
                  {row.area && <div className="text-xxs text-base-content/40">{row.area}</div>}
                  {row.remoteDevice && <div className="text-info/50 text-xxs">{row.remoteDevice}</div>}
                </td>
                {filteredOutputs.map(col => {
                  const cellBindings = targetMap?.get(col.id) || [];
                  const isHighlighted = hoverRow === row.id || hoverCol === col.id;
                  return (
                    <td
                      key={col.id}
                      className={clsx(
                        'px-1 py-1 border-base-300 border-r text-xs text-center',
                        cellBindings.length > 0
                          ? 'bg-success/15 text-success font-medium'
                          : 'text-base-content/30',
                        isHighlighted && cellBindings.length > 0 && 'bg-success/25',
                        isHighlighted && cellBindings.length === 0 && 'bg-base-200/40',
                      )}
                      onMouseEnter={() => setHoverCol(col.id)}
                      onMouseLeave={() => { setHoverCol(null); handleLongPressEnd(); }}
                      onContextMenu={(e) => handleCellContextMenu(e, row, cellBindings.length > 0)}
                      onMouseDown={(e) => { if (e.button === 0) handleLongPressStart(e, row, cellBindings.length > 0); }}
                      onMouseUp={handleLongPressEnd}
                      onTouchStart={(e) => handleLongPressStart(e, row, cellBindings.length > 0)}
                      onTouchEnd={handleLongPressEnd}
                      onTouchMove={handleLongPressEnd}
                    >
                      {cellBindings.length > 0 && (
                        <div className="flex flex-col gap-0.5">
                          {cellBindings.map((b, i) => (
                            <button
                              key={i}
                              className="hover:bg-success/30 px-0.5 rounded text-left whitespace-nowrap transition-colors cursor-pointer"
                              onClick={() => onEditInput(row, b.clickType)}
                              title={`${bindingTooltip(b, t)}\n${t('binding_matrix.click_to_edit')}`}
                            >
                              {bindingLabel(b, t)}
                            </button>
                          ))}
                        </div>
                      )}
                    </td>
                  );
                })}
              </tr>
            );
          })}
        </tbody>
      </table>

      {/* Context menu for empty cells */}
      {ctxMenu && (
        <div
          className="z-50 fixed bg-base-100 shadow-xl py-1 border border-base-300 rounded-lg min-w-45 animate-in duration-100 fade-in zoom-in-95"
          style={{ left: ctxMenu.x, top: ctxMenu.y }}
          onClick={(e) => e.stopPropagation()}
        >
          <div className="px-3 py-1.5 font-semibold text-xxs text-base-content/40 uppercase tracking-wider">
            {t('binding_matrix.add_action')}
          </div>
          {CLICK_TYPE_LEGEND
            .filter(item => {
              // Show only relevant click types for the input kind
              if (ctxMenu.row.inputKind === 'binary_sensor') {
                return item.key === 'pressed' || item.key === 'released';
              }
              // Event inputs: show single/double/triple/long (not pressed/released)
              return item.key !== 'pressed' && item.key !== 'released';
            })
            .map(item => (
              <button
                key={item.key}
                className="flex items-center gap-2 hover:bg-primary/10 px-3 py-1.5 w-full text-sm text-left transition-colors"
                onClick={() => {
                  onEditInput(ctxMenu.row, item.key);
                  setCtxMenu(null);
                }}
              >
                <span className="font-mono text-base-content/70">{item.icon}</span>
                {t(`binding_matrix.legend_${item.key}`)}
              </button>
            ))}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Mobile Accordion
// ---------------------------------------------------------------------------

function MobileAccordion({ inputs, areaFilter, hideEmpty, t, onEditInput }: {
  inputs: InputRow[];
  areaFilter: Set<string>;
  hideEmpty: boolean;
  t: TFn;
  onEditInput: (input: InputRow, clickType?: string) => void;
}) {
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const filteredInputs = useMemo(() => {
    let result = inputs;
    if (areaFilter.size > 0) {
      result = result.filter(i => {
        const inputArea = i.area || '__none__';
        return areaFilter.has(inputArea);
      });
    }
    if (hideEmpty) result = result.filter(i => i.bindings.length > 0);
    return result;
  }, [inputs, areaFilter, hideEmpty]);

  const toggleExpand = useCallback((id: string) => {
    setExpandedId(prev => prev === id ? null : id);
  }, []);

  if (filteredInputs.length === 0) {
    return (
      <div className="py-12 text-base-content/40 text-center">
        <p className="text-sm">{t('binding_matrix.no_data')}</p>
      </div>
    );
  }

  return (
    <div className="space-y-1.5">
      {filteredInputs.map(input => {
        const isExpanded = expandedId === input.id;
        const hasBind = input.bindings.length > 0;

        // Group bindings by target
        const groupedByTarget = new Map<string, Binding[]>();
        for (const b of input.bindings) {
          const existing = groupedByTarget.get(b.targetId) || [];
          existing.push(b);
          groupedByTarget.set(b.targetId, existing);
        }

        return (
          <div
            key={input.id}
            className={clsx(
              'border rounded-xl overflow-hidden transition-colors',
              hasBind ? 'border-success/20 bg-success/5' : 'border-base-300 bg-base-200/30',
              INPUT_KIND_STYLE[input.inputKind].card,
            )}
          >
            <button
              className="flex justify-between items-center hover:bg-base-200/30 p-3 w-full text-sm transition-colors"
              // With nothing bound there is nothing to expand: open the editor to add the first action
              onClick={() => (hasBind ? toggleExpand(input.id) : onEditInput(input))}
            >
              <div className="flex items-center gap-2 min-w-0">
                {hasBind ? (
                  <FaCheckCircle className="w-3.5 h-3.5 text-success shrink-0" />
                ) : (
                  <FaTimesCircle className="w-3.5 h-3.5 text-base-content/20 shrink-0" />
                )}
                <div className="min-w-0 text-left">
                  <span className={clsx(
                    'block font-semibold truncate',
                    !hasBind && 'text-base-content/30',
                  )}>
                    {input.name}
                  </span>
                  {input.area && (
                    <span className="text-xxs text-base-content/40">{input.area}</span>
                  )}
                </div>
              </div>
              <div className="flex items-center gap-2">
                {hasBind && (
                  <span className="font-bold badge badge-sm badge-success">{input.bindings.length}</span>
                )}
                {input.type === 'remote' && (
                  <span className="font-mono badge badge-xs badge-info">{input.remoteDevice}</span>
                )}
                {hasBind && (isExpanded ? <FaChevronUp className="w-3 h-3 text-base-content/30" /> : <FaChevronDown className="w-3 h-3 text-base-content/30" />)}
              </div>
            </button>

            {isExpanded && hasBind && (
              <div className="space-y-2 bg-base-100/50 p-3 border-base-300 border-t">
                {[...groupedByTarget.entries()].map(([targetId, bindings]) => (
                  <div key={targetId} className="flex items-start gap-2 text-xs">
                    <span className="mt-0.5 font-mono font-bold text-base-content/70 shrink-0">→</span>
                    <div>
                      <span className="font-semibold">{targetId}</span>
                      <div className="flex flex-wrap gap-1 mt-0.5">
                        {bindings.map((b, i) => (
                          <span key={i} className="gap-0.5 font-mono badge badge-xs badge-success">
                            {bindingLabel(b, t)}
                          </span>
                        ))}
                      </div>
                    </div>
                  </div>
                ))}
                {/* Edit button */}
                <button
                  className="gap-1 mt-1 btn-outline btn btn-xs btn-primary"
                  onClick={(e) => { e.stopPropagation(); onEditInput(input); }}
                >
                  <FaPen className="w-2.5 h-2.5" />
                  {t('binding_matrix.edit_input')}
                </button>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Main Component
// ---------------------------------------------------------------------------

/**
 * BindingMatrix — read-only view of all input→output/cover bindings.
 * Desktop: full matrix table. Mobile: accordion list.
 */
const BindingMatrix: React.FC<BindingMatrixProps> = ({ formData, sections, onSaveSection, onUpdateFormData }) => {
  const { t } = useTranslation();
  const [areaFilter, setAreaFilter] = useState<Set<string>>(new Set());
  const [areaDropdownOpen, setAreaDropdownOpen] = useState(false);
  const [hideEmpty, setHideEmpty] = useState(false);

  // Inline edit dialog state
  const [editDialogOpen, setEditDialogOpen] = useState(false);
  const [editingItem, setEditingItem] = useState<ConfigRecord | null>(null);
  const [editingSection, setEditingSection] = useState<string>('');
  const [editingIndex, setEditingIndex] = useState<number>(-1);
  const [editingInitialTab, setEditingInitialTab] = useState<string>('basic');
  const [hasValidationErrors, setHasValidationErrors] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const originalItemRef = useRef<string | null>(null);

  // Output edit dialog state
  const [outputDialogOpen, setOutputDialogOpen] = useState(false);
  const [editingOutput, setEditingOutput] = useState<ConfigRecord | null>(null);
  const [editingOutputSection, setEditingOutputSection] = useState<string>('');
  const [editingOutputIndex, setEditingOutputIndex] = useState<number>(-1);
  const [isSavingOutput, setIsSavingOutput] = useState(false);
  const originalOutputRef = useRef<string | null>(null);

  /** Open inline edit dialog for an input, optionally on a specific tab. */
  const handleEditInput = useCallback((input: InputRow, clickType?: string) => {
    // Find the raw item in formData
    const section = input.type === 'remote' ? 'remote_inputs' : 'local_inputs';
    const items: RawInput[] = formData[section] || [];
    const idx = input.index;
    if (!items[idx]) return;

    setEditingSection(section);
    setEditingIndex(idx);
    setEditingItem(JSON.parse(JSON.stringify(items[idx])));
    originalItemRef.current = JSON.stringify(items[idx]);
    setEditingInitialTab(clickType ? (CLICK_TYPE_TO_TAB[clickType] || 'basic') : 'basic');
    setHasValidationErrors(false);
    setEditDialogOpen(true);
  }, [formData]);

  /** Save the edited input and persist via API. */
  const handleSaveEdit = useCallback(async () => {
    if (hasValidationErrors || editingIndex < 0 || !editingItem) return;

    const items = [...((formData[editingSection] || []) as ConfigRecord[])];
    items[editingIndex] = editingItem;

    setIsSaving(true);
    try {
      // Update formData first, then save
      onUpdateFormData(editingSection, items);
      if (!await onSaveSection(editingSection, items)) return;
      setEditDialogOpen(false);
      setEditingItem(null);
    } catch (err) {
      console.error('Failed to save input:', err);
    } finally {
      setIsSaving(false);
    }
  }, [editingItem, editingIndex, editingSection, formData, hasValidationErrors, onSaveSection, onUpdateFormData]);

  const handleCancelEdit = useCallback(() => {
    setEditDialogOpen(false);
    setEditingItem(null);
  }, []);

  const inputs = useMemo(() => extractInputs(formData), [formData]);
  const outputs = useMemo(() => extractOutputs(formData), [formData]);

  // Unique areas from all entities
  const allAreas = useMemo(() => {
    const areas = new Set<string>();
    inputs.forEach(i => { if (i.area) areas.add(i.area); });
    outputs.forEach(o => { if (o.area) areas.add(o.area); });
    return [...areas].sort();
  }, [inputs, outputs]);

  const hasNoArea = useMemo(() => {
    return inputs.some(i => !i.area) || outputs.some(o => !o.area);
  }, [inputs, outputs]);

  // Collect data needed by EventForm
  // Local and remote outputs, as the settings sections pass them: action and group pickers offer both
  const allOutputs = useMemo(
    () => [...(formData.output || []), ...(formData.remote_outputs || [])],
    [formData.output, formData.remote_outputs],
  );
  const allCovers = useMemo(
    () => [...(formData.cover || []), ...(formData.cover_group || [])],
    [formData.cover, formData.cover_group],
  );
  // Under the ids actions use, so an id-less cover counts as saved
  const savedCovers = useMemo(() => normalizeCovers(allCovers), [allCovers]);
  const allOutputGroups = useMemo(() => formData.output_group || [], [formData.output_group]);
  const remoteDevices = useMemo(() => formData.remote_devices || [], [formData.remote_devices]);
  const allRemoteDevices = useWithLiveLists(remoteDevices);
  const allRemoteInputs = useMemo(() => formData.remote_inputs || [], [formData.remote_inputs]);
  const allBinarySensors = useMemo(() => {
    return (formData.local_inputs || []).filter((i) => i._type === 'binary_sensor');
  }, [formData.local_inputs]);
  const allEvents = useMemo(() => {
    return (formData.local_inputs || []).filter((i) => i._type === 'event');
  }, [formData.local_inputs]);
  const allAreasData = useMemo(() => formData.areas || [], [formData.areas]);

  // Get the event/binary_sensor schema for EventForm
  const eventSchema = useMemo(() => {
    const localInputsSection = sections.find(s => s.name === 'local_inputs');
    return localInputsSection?.schema || localInputsSection?.normalizedSchema || {};
  }, [sections]);

  // The schema of whichever section the output dialog edits (output, cover, remote_outputs, groups)
  const outputDialogSchema = useMemo(() => {
    const section = sections.find(s => s.name === editingOutputSection);
    return section?.schema || section?.normalizedSchema || {};
  }, [sections, editingOutputSection]);

  const outputUiSchema = useMemo(() => {
    const outputSection = sections.find(s => s.name === 'output');
    return outputSection?.uiSchema || {};
  }, [sections]);

  /** Open inline edit dialog for an output. */
  const handleEditOutput = useCallback((output: OutputColumn) => {
    const { section, index: idx } = output;
    const items = (formData[section] || []) as RawOutput[];
    if (!items[idx]) return;

    setEditingOutputSection(section);
    setEditingOutputIndex(idx);
    setEditingOutput(JSON.parse(JSON.stringify(items[idx])));
    originalOutputRef.current = JSON.stringify(items[idx]);
    setOutputDialogOpen(true);
  }, [formData]);

  /** Save the edited output and persist via API. */
  const handleSaveOutput = useCallback(async () => {
    if (editingOutputIndex < 0 || !editingOutput) return;

    const items = [...((formData[editingOutputSection] || []) as ConfigRecord[])];
    items[editingOutputIndex] = editingOutput;

    setIsSavingOutput(true);
    try {
      onUpdateFormData(editingOutputSection, items);
      if (!await onSaveSection(editingOutputSection, items)) return;
      setOutputDialogOpen(false);
      setEditingOutput(null);
    } catch (err) {
      console.error('Failed to save output:', err);
    } finally {
      setIsSavingOutput(false);
    }
  }, [editingOutput, editingOutputIndex, editingOutputSection, formData, onSaveSection, onUpdateFormData]);

  const handleCancelOutputEdit = useCallback(() => {
    setOutputDialogOpen(false);
    setEditingOutput(null);
  }, []);

  const isInputDirty = editingItem && originalItemRef.current && JSON.stringify(editingItem) !== originalItemRef.current;
  const isOutputDirty = editingOutput && originalOutputRef.current && JSON.stringify(editingOutput) !== originalOutputRef.current;

  return (
    <SettingsPage width="full">
      {/* No inner heading: the page header above already carries the title,
          and the padding comes from the card rather than from here. */}
      <SettingsCard>
        {/* Statistics */}
        <StatsBanner inputs={inputs} outputs={outputs} t={t} />

        {/* Filters */}
        <div className="flex flex-wrap items-center gap-3 mb-4">
          <div className="relative flex items-center gap-2">
            <FaFilter className="w-3 h-3 text-base-content/40" />
            <button
              className="justify-between gap-1 btn-outline min-w-40 btn btn-sm"
              onClick={() => setAreaDropdownOpen(prev => !prev)}
            >
              <span className="text-xs truncate">
                {areaFilter.size === 0
                  ? t('binding_matrix.all_areas')
                  : areaFilter.size === 1
                    ? (areaFilter.has('__none__') ? t('binding_matrix.no_area') : [...areaFilter][0])
                    : t('binding_matrix.areas_selected', { count: areaFilter.size })}
              </span>
              <FaChevronDown className="w-2.5 h-2.5 shrink-0" />
            </button>
            {areaDropdownOpen && (
              <>
                {/* Backdrop */}
                <div className="z-40 fixed inset-0" onClick={() => setAreaDropdownOpen(false)} />
                {/* Dropdown */}
                <div className="top-full left-0 z-50 absolute bg-base-100 shadow-xl mt-1 py-1 border border-base-300 rounded-lg min-w-50 max-h-75 overflow-y-auto">
                  {/* Select all / Clear */}
                  <label className="flex items-center gap-2 hover:bg-base-200/60 px-3 py-1.5 transition-colors cursor-pointer">
                    <input
                      type="checkbox"
                      className="checkbox checkbox-xs checkbox-primary"
                      checked={areaFilter.size === 0}
                      onChange={() => setAreaFilter(new Set())}
                    />
                    <span className="font-semibold text-xs">{t('binding_matrix.all_areas')}</span>
                  </label>
                  <div className="my-0.5 border-base-300 border-t" />
                  {/* No area option */}
                  {hasNoArea && (
                    <label className="flex items-center gap-2 hover:bg-base-200/60 px-3 py-1.5 transition-colors cursor-pointer">
                      <input
                        type="checkbox"
                        className="checkbox checkbox-xs checkbox-primary"
                        checked={areaFilter.has('__none__')}
                        onChange={() => {
                          const next = new Set(areaFilter);
                          if (next.has('__none__')) next.delete('__none__');
                          else next.add('__none__');
                          setAreaFilter(next);
                        }}
                      />
                      <span className="text-xs text-base-content/50 italic">{t('binding_matrix.no_area')}</span>
                    </label>
                  )}
                  {/* Area options */}
                  {allAreas.map(area => (
                    <label key={area} className="flex items-center gap-2 hover:bg-base-200/60 px-3 py-1.5 transition-colors cursor-pointer">
                      <input
                        type="checkbox"
                        className="checkbox checkbox-xs checkbox-primary"
                        checked={areaFilter.has(area)}
                        onChange={() => {
                          const next = new Set(areaFilter);
                          if (next.has(area)) next.delete(area);
                          else next.add(area);
                          setAreaFilter(next);
                        }}
                      />
                      <span className="text-xs">{area}</span>
                    </label>
                  ))}
                </div>
              </>
            )}
          </div>
          <label className="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              className="checkbox checkbox-sm checkbox-primary"
              checked={hideEmpty}
              onChange={e => setHideEmpty(e.target.checked)}
            />
            <span className="flex items-center gap-1 font-medium text-xs text-base-content/60">
              {hideEmpty ? <FaEyeSlash className="w-3 h-3" /> : <FaEye className="w-3 h-3" />}
              {t('binding_matrix.hide_empty')}
            </span>
          </label>
        </div>

        {/* Desktop: Matrix table */}
        <div className="hidden md:block">
          <DesktopMatrix
            inputs={inputs}
            outputs={outputs}
            areaFilter={areaFilter}
            hideEmpty={hideEmpty}
            t={t}
            onEditInput={handleEditInput}
            onEditOutput={handleEditOutput}
          />
        </div>

        {/* Mobile: Accordion list */}
        <div className="md:hidden">
          <MobileAccordion
            inputs={inputs}
            areaFilter={areaFilter}
            hideEmpty={hideEmpty}
            t={t}
            onEditInput={handleEditInput}
          />
        </div>

          {/* Unconfigured items (both views) */}
          <UnconfiguredSection inputs={inputs} outputs={outputs} t={t} />
      </SettingsCard>

      {/* Input Edit Dialog — uses same EditItemDialog as ArrayTableWidget */}
      <EditItemDialog
        open={editDialogOpen}
        onOpenChange={setEditDialogOpen}
        editingItem={editingItem}
        editingIndex={editingIndex}
        sectionType={editingSection}
        schema={editingSection === 'remote_inputs'
          ? (sections.find(s => s.name === 'remote_inputs')?.schema || sections.find(s => s.name === 'remote_inputs')?.normalizedSchema || {})
          : eventSchema
        }
        allBinarySensors={allBinarySensors}
        allEvents={allEvents}
        allOutputs={allOutputs}
        allOutputGroups={allOutputGroups}
        allCovers={allCovers}
        allAreas={allAreasData}
        allRemoteDevices={allRemoteDevices}
        allRemoteInputs={allRemoteInputs}
        savedOutputs={allOutputs}
        savedOutputGroups={allOutputGroups}
        savedCovers={savedCovers}
        onChange={setEditingItem}
        onSave={handleSaveEdit}
        onCancel={handleCancelEdit}
        onValidationChange={setHasValidationErrors}
        saveDisabled={hasValidationErrors || !isInputDirty}
        saveDisabledTitle={hasValidationErrors ? undefined : t('settings.no_changes_to_save')}
        isSaving={isSaving}
        initialTab={editingInitialTab}
      />

      {/* Output/Cover Edit Dialog — uses same EditItemDialog as ArrayTableWidget */}
      <EditItemDialog
        open={outputDialogOpen}
        onOpenChange={setOutputDialogOpen}
        editingItem={editingOutput}
        editingIndex={editingOutputIndex}
        sectionType={editingOutputSection}
        schema={outputDialogSchema}
        uiSchema={editingOutputSection === 'output' ? outputUiSchema : undefined}
        allOutputs={allOutputs}
        allCovers={allCovers}
        allAreas={allAreasData}
        allRemoteDevices={allRemoteDevices}
        onChange={setEditingOutput}
        onSave={handleSaveOutput}
        onCancel={handleCancelOutputEdit}
        saveDisabled={!isOutputDirty}
        saveDisabledTitle={t('settings.no_changes_to_save')}
        isSaving={isSavingOutput}
      />
    </SettingsPage>
  );
};

export default BindingMatrix;

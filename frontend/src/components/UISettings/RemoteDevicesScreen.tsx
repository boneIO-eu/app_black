/**
 * RemoteDevicesScreen — what the configured remote devices have, live.
 *
 * Under the device list of the Remote devices section. For a Zigbee2MQTT
 * bridge: its devices and their entities with the current value, a switch for
 * what can be operated, and from each entity the entry that uses it — made
 * here ("Use as output", "Add actions") or opened when it exists. For every
 * device: its remote_outputs and remote_inputs entries, each opened in its own
 * form; the menu no longer lists those two sections.
 */
import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import axios from '@/api/axios';
import { appendSectionEntries, useLiveRemoteDevices } from '@/api/zigbee';
import { useAuth } from '@/hooks/useAuth';
import { useTranslation } from '@/hooks/useTranslation';
import { CONFIG_SAVED_ELSEWHERE, type SavedEntries } from '@/components/canNodes';
import { NumericInput } from '@/components/ui/NumericInput';
import { NoticeCallout } from './ui';
import { remoteDeviceHasInputs, remoteDeviceHasOutputs, remoteOutputId } from './ActionFields/helpers';
import type { RemoteDevice } from './ActionFields/types';
import { describeSaveError } from './helpers/pendingRemoteOutputs';
import {
  COVER_KINDS,
  INPUT_KINDS,
  OUTPUT_KINDS,
  draftRemoteInput,
  draftRemoteOutput,
  entityLabel,
  zigbeeBridgesOf,
  type ZigbeeBridge,
  type ZigbeeDevice,
  type ZigbeeEntity,
  type ZigbeeTarget,
} from './helpers/zigbeeEntries';
import type { ConfigRecord } from '@/types/jsonSchema';

interface RemoteDevicesScreenProps {
  /** remote_devices as configured. */
  devices: Array<{ id: string; name?: string; protocol?: string }>;
  remoteOutputs: Array<{ id?: string; name?: string; device_id?: string; output_id?: string }>;
  remoteInputs: ConfigRecord[];
  /** Every id an output, group or cover is reached by, so a new entry's id is free. */
  takenOutputIds: string[];
}

/** The id a remote_inputs entry is registered under. */
const inputEntryId = (e: ConfigRecord): string =>
  (e.id as string) || `${e.device_id as string}_${e.input_id as string}`;

/** What anyone may operate: switching, a cover, a head's mode and setpoint. The rest is a setting. */
const isControl = (e: ZigbeeEntity): boolean =>
  [...OUTPUT_KINDS, ...COVER_KINDS].includes(e.kind) || (e.kind === 'numeric' && e.property.includes('setpoint'));

/** The value as read, with its unit. */
function shownValue(e: ZigbeeEntity): string {
  if (e.value === null || e.value === undefined) return '—';
  const text = typeof e.value === 'object' ? JSON.stringify(e.value) : String(e.value);
  return e.unit ? `${text} ${e.unit}` : text;
}

/** Switched between two values: a toggle, not a choice. */
const isBinary = (e: ZigbeeEntity): boolean => e.value_on !== undefined && e.value_on !== null && e.kind !== 'climate';

/** The control for a settable entity: a switch, a choice, or a number. */
const EntityControl: React.FC<{ entity: ZigbeeEntity; onSet: (value: unknown) => void; label: string }> = ({ entity, onSet, label }) => {
  if (isBinary(entity)) {
    return (
      <input
        type="checkbox"
        className="toggle toggle-sm toggle-primary"
        aria-label={label}
        checked={entity.value === entity.value_on}
        onChange={(ev) => onSet(ev.target.checked ? entity.value_on : entity.value_off)}
      />
    );
  }
  if (entity.values && entity.values.length > 0) {
    return (
      <select
        className="select select-sm w-40"
        aria-label={label}
        value={typeof entity.value === 'string' ? entity.value : ''}
        onChange={(ev) => onSet(ev.target.value)}
      >
        {typeof entity.value !== 'string' && <option value="">—</option>}
        {entity.values.map((v) => <option key={v} value={v}>{v}</option>)}
      </select>
    );
  }
  if (entity.kind === 'numeric') return <NumberControl entity={entity} onSet={onSet} label={label} />;
  return null;
};

/** A number sent when the field is left or Enter is pressed. Its own draft,
 * so a poll bringing a new reading does not overwrite what is being typed. */
const NumberControl: React.FC<{ entity: ZigbeeEntity; onSet: (value: unknown) => void; label: string }> = ({ entity, onSet, label }) => {
  const [draft, setDraft] = useState<number | ''>(typeof entity.value === 'number' ? entity.value : '');
  const min = entity.value_min ?? undefined;
  const max = entity.value_max ?? undefined;
  const commit = () => {
    if (draft === '') return;
    const value = Math.min(max ?? Infinity, Math.max(min ?? -Infinity, draft));
    if (value !== entity.value) onSet(value);
  };
  return (
    <NumericInput
      decimal
      className="input-sm w-24"
      aria-label={label}
      value={draft}
      min={min}
      max={max}
      onChange={setDraft}
      onBlur={commit}
      onKeyDown={(ev) => { if (ev.key === 'Enter') commit(); }}
    />
  );
};

const RemoteDevicesScreen: React.FC<RemoteDevicesScreenProps> = ({ devices, remoteOutputs, remoteInputs, takenOutputIds }) => {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const navigate = useNavigate();
  const [open, setOpen] = useState<Record<string, boolean>>({});
  // Live values only matter while a device is unfolded to show them; rows
  // left open inside a folded one are not on screen.
  const { devices: live, refresh } = useLiveRemoteDevices(devices.some((d) => open[d.id]) ? 5000 : 0);
  const bridges = zigbeeBridgesOf(live);
  const [busy, setBusy] = useState(false);
  const toggle = (key: string) => setOpen((o) => ({ ...o, [key]: !o[key] }));

  const openEntry = (section: 'remote_outputs' | 'remote_inputs', id: string) =>
    navigate(`/settings/${section}?edit=${encodeURIComponent(id)}`);

  /** Write one entry, then let the settings page pick the change up. */
  const addEntry = async (section: 'remote_outputs' | 'remote_inputs', entry: Record<string, string>) => {
    setBusy(true);
    try {
      if (!(await appendSectionEntries(section, [entry]))) alert(t('zigbee.reload_failed'));
      window.dispatchEvent(new CustomEvent<SavedEntries>(CONFIG_SAVED_ELSEWHERE, { detail: { section, entries: [entry] } }));
      refresh();
      return true;
    } catch (error) {
      alert(`${t('remote_screen.entry_failed')}\n${describeSaveError(error, t)}`);
      return false;
    } finally {
      setBusy(false);
    }
  };

  const useAsOutput = (target: ZigbeeTarget) =>
    addEntry('remote_outputs', draftRemoteOutput(target, [...takenOutputIds, ...remoteOutputs.map((o) => remoteOutputId(o))]));

  const addActions = async (target: ZigbeeTarget, actionValue?: string) => {
    const entry = draftRemoteInput(target, remoteInputs.map(inputEntryId), actionValue);
    if (await addEntry('remote_inputs', entry)) openEntry('remote_inputs', entry.id);
  };

  const setProperty = async (bridgeId: string, ieee: string, payload: Record<string, unknown>) => {
    try {
      const { data } = await axios.post<{ ok?: boolean }>(`/api/remote-devices/${encodeURIComponent(bridgeId)}/zigbee/set`, { ieee, payload });
      if (data?.ok === false) alert(t('remote_screen.unreachable'));
    } catch (error) {
      alert(describeSaveError(error, t));
    }
    refresh();
  };

  /** What can be done from one entity: open its entry, or make one. */
  const entityActions = (bridge: ZigbeeBridge, device: ZigbeeDevice, entity: ZigbeeEntity) => {
    const target = { bridgeId: bridge.id, device, entity };
    if (entity.kind === 'action') {
      return (
        <div className="flex flex-wrap gap-1">
          {(entity.values || []).map((value) => {
            const entry = entity.entries?.[value];
            return entry ? (
              <button key={value} type="button" className="btn btn-xs btn-ghost" onClick={() => openEntry('remote_inputs', entry)}>
                {value} → {t('remote_screen.open_entry')}
              </button>
            ) : isAdmin ? (
              <button key={value} type="button" className="btn btn-xs btn-outline" disabled={busy} onClick={() => void addActions(target, value)}>
                {t('remote_screen.add_actions')}: {value}
              </button>
            ) : null;
          })}
        </div>
      );
    }
    const isOutput = entity.controllable && [...OUTPUT_KINDS, ...COVER_KINDS].includes(entity.kind);
    const isInput = INPUT_KINDS.includes(entity.kind);
    if (!isOutput && !isInput) return null;
    if (entity.entry) {
      const ownSection = remoteOutputs.some((o) => remoteOutputId(o) === entity.entry) ? 'remote_outputs' : 'remote_inputs';
      return (
        <button type="button" className="btn btn-xs btn-ghost" onClick={() => openEntry(ownSection, entity.entry!)}>
          {t('remote_screen.open_entry')}
        </button>
      );
    }
    if (!isAdmin) return null;
    return isOutput ? (
      <button type="button" className="btn btn-xs btn-outline" disabled={busy} onClick={() => void useAsOutput(target)}>
        {t('remote_screen.use_as_output')}
      </button>
    ) : (
      <button type="button" className="btn btn-xs btn-outline" disabled={busy} onClick={() => void addActions(target)}>
        {t('remote_screen.add_actions')}
      </button>
    );
  };

  const entityRow = (bridge: ZigbeeBridge, device: ZigbeeDevice, entity: ZigbeeEntity) => {
    const label = entityLabel(entity);
    const settable = entity.settable && (isAdmin || isControl(entity));
    return (
      <div key={entity.key} className="flex flex-wrap items-center gap-2 py-1 border-b border-base-200 last:border-0">
        <span className="flex-1 min-w-32">{label}</span>
        {/* A choice shows its value itself; a switch and a number keep the reading beside them. */}
        {!(settable && !isBinary(entity) && entity.values?.length) && (
          <span className="font-mono text-sm opacity-70">{shownValue(entity)}</span>
        )}
        {settable && (
          <EntityControl entity={entity} label={label} onSet={(value) => void setProperty(bridge.id, device.ieee, { [entity.property]: value })} />
        )}
        {entityActions(bridge, device, entity)}
      </div>
    );
  };

  const zigbeeDevice = (bridge: ZigbeeBridge, device: ZigbeeDevice) => {
    const key = `${bridge.id}/${device.ieee}`;
    const main = device.entities.filter((e) => !e.diagnostic);
    const diagnostics = device.entities.filter((e) => e.diagnostic);
    return (
      <div key={key} className="stg-inset p-3">
        <button type="button" className="w-full text-left flex flex-wrap items-center gap-2" onClick={() => toggle(key)} aria-expanded={!!open[key]}>
          <span className="font-medium">{device.friendly_name}</span>
          <span className="text-xs opacity-60">{[device.vendor, device.model].filter(Boolean).join(' ')}</span>
          {!device.available && <span className="badge badge-sm badge-warning">{t('remote_screen.unavailable')}</span>}
        </button>
        {open[key] && (
          <div className="mt-2">
            {main.map((e) => entityRow(bridge, device, e))}
            {diagnostics.length > 0 && (
              <>
                <button type="button" className="btn btn-xs btn-ghost mt-1" onClick={() => toggle(`${key}#diag`)} aria-expanded={!!open[`${key}#diag`]}>
                  {t('remote_screen.diagnostics')} ({diagnostics.length})
                </button>
                {open[`${key}#diag`] && diagnostics.map((e) => entityRow(bridge, device, e))}
              </>
            )}
          </div>
        )}
      </div>
    );
  };

  const entryItem = (section: 'remote_outputs' | 'remote_inputs', id: string, name: unknown) => (
    <li key={`${section}:${id}`}>
      <button type="button" className="link link-hover text-sm" onClick={() => openEntry(section, id)}>
        {(name as string) || id}
      </button>
      <span className="text-xs opacity-50 ml-2">{t(`sections.${section}`)}</span>
    </li>
  );

  // Entries naming a device no longer configured: listed so they can be reached.
  const deviceIds = new Set(devices.map((d) => d.id));
  const orphanOutputs = remoteOutputs.filter((o) => o.device_id && !deviceIds.has(o.device_id));
  const orphanInputs = remoteInputs.filter((i) => i.device_id && !deviceIds.has(i.device_id as string));

  /** The device's entries, and a new one on it in the section's own form. */
  const entryList = (device: RemoteDevice) => {
    const deviceId = device.id;
    const outputs = remoteOutputs.filter((o) => o.device_id === deviceId);
    const inputs = remoteInputs.filter((i) => i.device_id === deviceId);
    const add = (section: 'remote_outputs' | 'remote_inputs', label: string) => (
      <button type="button" className="btn btn-xs btn-outline"
        onClick={() => navigate(`/settings/${section}?add=${encodeURIComponent(deviceId)}`)}>
        {t(label)}
      </button>
    );
    const adders = isAdmin && (
      <div className="flex flex-wrap gap-2 mt-2">
        {/* Only where the section's form has something on the device to pick. */}
        {remoteDeviceHasOutputs(device) && add('remote_outputs', 'remote_screen.add_output')}
        {remoteDeviceHasInputs(device) && add('remote_inputs', 'remote_screen.add_input')}
      </div>
    );
    if (outputs.length + inputs.length === 0) {
      return <>
        <p className="text-sm opacity-60">{t('remote_screen.no_entries')}</p>
        {adders}
      </>;
    }
    return <>
      <ul className="space-y-1">
        {outputs.map((o) => entryItem('remote_outputs', remoteOutputId(o), o.name))}
        {inputs.map((i) => entryItem('remote_inputs', inputEntryId(i), i.name))}
      </ul>
      {adders}
    </>;
  };

  return (
    <div className="space-y-3">
      <h3 className="font-semibold">{t('remote_screen.title')}</h3>
      {devices.length === 0 && <p className="text-sm opacity-60">{t('remote_screen.no_devices')}</p>}
      {devices.map((device) => {
        const id = device.id;
        const bridge = bridges.find((b) => b.id === id);
        return (
          <div key={id} className="bg-base-200 rounded-lg p-3 space-y-2">
            <button type="button" className="w-full text-left flex flex-wrap items-center gap-2" onClick={() => toggle(id)} aria-expanded={!!open[id]}>
              <span className="font-semibold">{device.name || id}</span>
              <span className="badge badge-sm badge-ghost">{device.protocol || 'mqtt'}</span>
              {bridge && (
                <span className={`badge badge-sm ${bridge.bridge_online ? 'badge-success' : 'badge-warning'}`}>
                  {bridge.bridge_online ? t('remote_screen.online') : t('remote_screen.offline')}
                </span>
              )}
            </button>
            {open[id] && (
              <div className="space-y-2">
                {bridge && (bridge.overlapping_mqtt_inputs?.length ?? 0) > 0 && (
                  <NoticeCallout
                    variant="warning"
                    message={t('remote_screen.overlap_warning', { ids: bridge.overlapping_mqtt_inputs!.join(', ') })}
                  />
                )}
                {bridge && bridge.devices.length === 0 && <p className="text-sm opacity-60">{t('remote_screen.no_zigbee_devices')}</p>}
                {bridge?.devices.map((d) => zigbeeDevice(bridge, d))}
                <div>
                  <h4 className="text-sm font-medium mb-1">{t('remote_screen.entries')}</h4>
                  {entryList(device as RemoteDevice)}
                </div>
              </div>
            )}
          </div>
        );
      })}
      {orphanOutputs.length + orphanInputs.length > 0 && (
        <div className="bg-base-200 rounded-lg p-3 space-y-2">
          <h4 className="font-semibold">{t('remote_screen.orphans')}</h4>
          <p className="text-sm opacity-60">{t('remote_screen.orphans_hint')}</p>
          <ul className="space-y-1">
            {orphanOutputs.map((o) => entryItem('remote_outputs', remoteOutputId(o), o.name))}
            {orphanInputs.map((i) => entryItem('remote_inputs', inputEntryId(i), i.name))}
          </ul>
        </div>
      )}
    </div>
  );
};

export default RemoteDevicesScreen;

/**
 * RemoteDevicesScreen — what the configured remote devices have, live.
 *
 * Under the device list of the Remote devices section. For a Zigbee2MQTT
 * bridge: its devices and their entities with the current value, a switch for
 * what can be operated, and from each entity the entry that uses it — made
 * here ("Use as output", "Add actions") or opened when it exists. For another
 * boneIO Black over its API: how it is reached, and the pairing that adds one
 * or mends its link. For every device: its remote_outputs and remote_inputs
 * entries, each opened in its own form; the menu no longer lists those two
 * sections.
 */
import React, { useEffect, useState } from 'react';
import { FaPlus } from 'react-icons/fa';
import { useNavigate, useSearchParams } from 'react-router-dom';
import axios from '@/api/axios';
import { DEFAULT_PORT, sameSerial, useControllerLinks, type ControllerLink } from '@/api/controllers';
import { appendSectionEntries, useLiveRemoteDevices } from '@/api/zigbee';
import { useAuth } from '@/hooks/useAuth';
import { useTranslation } from '@/hooks/useTranslation';
import { CONFIG_SAVED_ELSEWHERE, type SavedEntries } from '@/components/canNodes';
import { ChoiceControl, CoverControl, StepperControl, isCoverCommand } from './ZigbeeControls';
import { shownLabel, valueText } from './helpers/zigbeeLook';
import { NoticeCallout } from './ui';
import ControllerLinkStatus from './ControllerLinkStatus';
import PairControllerDialog, { type PairTarget } from './PairControllerDialog';
import { protocolLabel } from './helpers/remoteProtocols';
import { remoteDeviceHasInputs, remoteDeviceHasOutputs, remoteOutputId } from './ActionFields/helpers';
import type { RemoteDevice } from './ActionFields/types';
import { describeSaveError } from './helpers/pendingRemoteOutputs';
import {
  COVER_KINDS,
  INPUT_KINDS,
  OUTPUT_KINDS,
  draftRemoteInput,
  draftRemoteOutput,
  zigbeeBridgesOf,
  type ZigbeeBridge,
  type ZigbeeDevice,
  type ZigbeeEntity,
  type ZigbeeTarget,
} from './helpers/zigbeeEntries';
import type { ConfigRecord } from '@/types/jsonSchema';

interface RemoteDevicesScreenProps {
  /** remote_devices as configured. */
  devices: Array<{ id: string; name?: string; protocol?: string; boneio_api?: { host: string; port?: number; serial?: string } }>;
  remoteOutputs: Array<{ id?: string; name?: string; device_id?: string; output_id?: string; output_type?: string }>;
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

/** The value as read, with its unit; a known word in the panel's language. */
function shownValue(e: ZigbeeEntity, t: (key: string) => string): string {
  if (e.value === null || e.value === undefined) return '—';
  const text = typeof e.value === 'object' ? JSON.stringify(e.value)
    : typeof e.value === 'string' ? valueText(t, e.value) : String(e.value);
  return e.unit ? `${text} ${e.unit}` : text;
}

/** Switched between two values: a toggle, not a choice. */
const isBinary = (e: ZigbeeEntity): boolean => e.value_on !== undefined && e.value_on !== null && e.kind !== 'climate';

/** The control shows the value itself, so the reading is not repeated beside it. */
const showsItsValue = (e: ZigbeeEntity): boolean =>
  !isBinary(e) && (!!e.values?.length || e.kind === 'numeric' || isCoverCommand(e));

/** The control for a settable entity: a switch, cover buttons, a choice, or a number. */
const EntityControl: React.FC<{ entity: ZigbeeEntity; onSet: (value: unknown) => void; label: string }> = ({ entity, onSet, label }) => {
  if (isBinary(entity)) {
    return (
      <input
        type="checkbox"
        className="toggle toggle-primary"
        aria-label={label}
        checked={entity.value === entity.value_on}
        onChange={(ev) => onSet(ev.target.checked ? entity.value_on : entity.value_off)}
      />
    );
  }
  if (isCoverCommand(entity)) return <CoverControl entity={entity} onSet={onSet} label={label} />;
  if (entity.values && entity.values.length > 0) return <ChoiceControl entity={entity} onSet={onSet} label={label} />;
  if (entity.kind === 'numeric') return <StepperControl entity={entity} onSet={onSet} label={label} />;
  return null;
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
  // The links are for administrators; anyone else sees the state the device list has, without since when.
  const { links, refresh: refreshLinks } = useControllerLinks(isAdmin && devices.some((d) => d.protocol === 'boneio_api'));
  // Kept while the dialog closes, which gives the focus back.
  const [pairing, setPairing] = useState<{ open: boolean; target: PairTarget }>({ open: false, target: {} });
  const pair = (target: PairTarget) => setPairing({ open: true, target });

  // The link an AI agent gives: which controller, for the person to type its
  // code. Taken once, so going back to this page does not open it again.
  const [searchParams, setSearchParams] = useSearchParams();
  const asked = isAdmin && searchParams.get('add') === 'boneio_api';
  useEffect(() => {
    if (!asked) return;
    const port = Number(searchParams.get('port'));
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setPairing({
      open: true,
      target: {
        host: searchParams.get('host') || undefined,
        port: Number.isInteger(port) && port > 0 && port < 65536 ? port : undefined,
        name: searchParams.get('name') || undefined,
      },
    });
    setSearchParams({}, { replace: true });
  }, [asked, searchParams, setSearchParams]);
  const [busy, setBusy] = useState(false);
  const toggle = (key: string) => setOpen((o) => ({ ...o, [key]: !o[key] }));

  // A remote cover and output may share an id; the link says which one is meant.
  const openEntry = (section: 'remote_outputs' | 'remote_inputs', id: string, cover = false) =>
    navigate(`/settings/${section}?edit=${encodeURIComponent(cover ? `cover:${id}` : id)}`);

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
        <button type="button" className="btn btn-xs btn-ghost" onClick={() => openEntry(ownSection, entity.entry!, ownSection === 'remote_outputs' && COVER_KINDS.includes(entity.kind))}>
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
    const label = shownLabel(t, entity);
    const settable = entity.settable && (isAdmin || isControl(entity));
    return (
      <div key={entity.key} className="flex flex-wrap items-center gap-x-3 gap-y-2 py-2 border-b border-base-200 last:border-0">
        <span className="flex-1 min-w-32">{label}</span>
        {/* A choice shows its value itself; a switch and a number keep the reading beside them. */}
        {!(settable && showsItsValue(entity)) && (
          <span className="font-mono text-sm opacity-70">{shownValue(entity, t)}</span>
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

  const entryItem = (section: 'remote_outputs' | 'remote_inputs', id: string, name: unknown, cover = false) => (
    <li key={`${section}:${cover ? 'cover:' : ''}${id}`}>
      <button type="button" className="link link-hover text-sm" onClick={() => openEntry(section, id, cover)}>
        {(name as string) || id}
      </button>
      <span className="text-xs opacity-50 ml-2">{t(`sections.${section}`)}</span>
    </li>
  );

  // Entries naming a device no longer configured: listed so they can be reached.
  const deviceIds = new Set(devices.map((d) => d.id));
  const orphanOutputs = remoteOutputs.filter((o) => o.device_id && !deviceIds.has(o.device_id));
  const orphanInputs = remoteInputs.filter((i) => i.device_id && !deviceIds.has(i.device_id as string));

  /** The state of a controller's link: by its serial, as its ID may be changed here and not saved, or as the device list tells it. */
  const linkOf = ({ id, boneio_api }: (typeof devices)[number]): ControllerLink | undefined => {
    const link = live.find((d) => d.id === id)?.link;
    return links[id] ?? Object.values(links).find((l) => sameSerial(l.serial, boneio_api?.serial))
      ?? (typeof link === 'string' ? { id, link } : undefined);
  };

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
        {outputs.map((o) => entryItem('remote_outputs', remoteOutputId(o), o.name, o.output_type === 'cover'))}
        {inputs.map((i) => entryItem('remote_inputs', inputEntryId(i), i.name))}
      </ul>
      {adders}
    </>;
  };

  return (
    <div className="space-y-3">
      <PairControllerDialog
        open={pairing.open}
        target={pairing.target}
        onClose={() => setPairing((p) => ({ ...p, open: false }))}
        onPaired={({ id }) => {
          setOpen((o) => ({ ...o, [id]: true }));
          refresh();
          refreshLinks();
        }}
      />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold">{t('remote_screen.title')}</h3>
        {isAdmin && (
          <button type="button" className="btn btn-outline btn-sm gap-2" onClick={() => pair({})}>
            <FaPlus className="w-3 h-3" />
            {t('pair_controller.button')}
          </button>
        )}
      </div>
      {devices.length === 0 && <p className="text-sm opacity-60">{t('remote_screen.no_devices')}</p>}
      {devices.map((device) => {
        const id = device.id;
        const bridge = bridges.find((b) => b.id === id);
        const link = device.protocol === 'boneio_api' ? linkOf(device) : undefined;
        return (
          <div key={id} className="bg-base-200 rounded-lg p-3 space-y-2">
            <button type="button" className="w-full text-left flex flex-wrap items-center gap-2" onClick={() => toggle(id)} aria-expanded={!!open[id]}>
              <span className="font-semibold">{device.name || id}</span>
              <span className="badge badge-sm badge-ghost">{protocolLabel(device.protocol)}</span>
              {bridge && (
                <span className={`badge badge-sm ${bridge.bridge_online ? 'badge-success' : 'badge-warning'}`}>
                  {bridge.bridge_online ? t('remote_screen.online') : t('remote_screen.offline')}
                </span>
              )}
            </button>
            {link && (
              <ControllerLinkStatus
                link={link}
                onPairAgain={isAdmin ? () => pair({
                  ...(link.address ?? { host: device.boneio_api?.host, port: device.boneio_api?.port ?? DEFAULT_PORT }),
                  again: { serial: device.boneio_api?.serial ?? '', name: device.name || id },
                }) : undefined}
              />
            )}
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
                  {remoteDeviceHasOutputs(device as RemoteDevice) && <p className="text-sm opacity-60 mb-1">{t('remote_screen.entries_hint')}</p>}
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
            {orphanOutputs.map((o) => entryItem('remote_outputs', remoteOutputId(o), o.name, o.output_type === 'cover'))}
            {orphanInputs.map((i) => entryItem('remote_inputs', inputEntryId(i), i.name))}
          </ul>
        </div>
      )}
    </div>
  );
};

export default RemoteDevicesScreen;

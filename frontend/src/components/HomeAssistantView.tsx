import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { FaBroadcastTower, FaHome, FaKey, FaLink } from 'react-icons/fa';
import axios from '@/api/axios';
import { apiErrorMessage } from '@/api/errorMessage';
import { updateSection, type Section } from '@/api/webSection';
import { useTranslation } from '@/hooks/useTranslation';
import { LoadingState } from '@/components/ui/LoadingState';
import { copyToClipboard } from '@/utils/clipboard';
import { NoticeCallout, SettingsCard, SettingsPage, ToggleRow } from './UISettings/ui';
import KeyPermissionsButton, { permissionSummary, type KeyPermissions } from './KeyPermissions';
import type { StandaloneSectionProps } from './UISettings/constants/standaloneSections';

/** What GET /api/native/pairing told, in the words the page uses. */
type Pairing =
  | { state: 'ready'; trust: 'pinned' | 'hostname'; code: string | null }
  | { state: 'off' | 'https' | 'not_ready' }
  /** `message` null: an answer that is not pairing details at all. */
  | { state: 'error'; message: string | null };

interface IntegrationKey {
  id: string;
  name: string;
  scope: string;
  last_used: string;
  permissions?: KeyPermissions;
}

interface Connection {
  key_id: string;
  address: string;
  since: string;
}

type Step = 'remove' | 'save' | 'restart';

/** Saves and the discovery removal take seconds on the controller. */
const SLOW = { timeout: 30000 };

function asSection(value: unknown): Section {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Section) : {};
}

function status(err: unknown): number | undefined {
  return (err as { response?: { status?: number } })?.response?.status;
}

function readPairing(result: PromiseSettledResult<{ data: unknown }>): Pairing {
  if (result.status === 'fulfilled') {
    const data: unknown = result.value.data;
    const { trust, code } = data && typeof data === 'object' ? (data as Record<string, unknown>) : {};
    // Only the two trusts the controller names: anything else (a page instead
    // of JSON, a field missing) would otherwise read as pinned with no code.
    if (trust !== 'pinned' && trust !== 'hostname') return { state: 'error', message: null };
    return { state: 'ready', trust, code: typeof code === 'string' ? code : null };
  }
  switch (status(result.reason)) {
    case 404:
      return { state: 'off' };
    case 403:
      return { state: 'https' };
    case 503:
      return { state: 'not_ready' };
    default:
      return { state: 'error', message: apiErrorMessage(result.reason) };
  }
}

/** A pairing code as POST /api/native/pairing-code gave it, and when the controller stops taking it. */
interface IssuedCode {
  code: string;
  expiresAt: number;
}

/** How long the controller takes a code, as docs/NATIVE_API.md says. */
const CODE_LIFETIME_MS = 10 * 60 * 1000;

/** Seconds as m:ss. */
function clock(seconds: number): string {
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}

/** An address on the controller's own network: an IP address or an mDNS name. */
function isLocalAddress(name: string): boolean {
  return name.endsWith('.local') || /^\d{1,3}(\.\d{1,3}){3}$/.test(name) || name.includes(':');
}

/**
 * Settings → Home Assistant: the two ways Home Assistant reaches this
 * controller, the native API and MQTT discovery, and the clients paired with
 * the native API.
 *
 * Pairing is one code: the button asks the controller for it and shows it for
 * its ten minutes, to be pasted into Home Assistant. It is never kept beyond
 * this page's state and never reformatted. The comparison code is for clients
 * that ask for a pasted key instead; it is shown exactly as the controller sends it: a person
 * compares it character by character with what Home Assistant shows, so the
 * page never builds or reformats it. The page never sees a key's secret
 * either; pairing makes keys, this page only lists and revokes them.
 *
 * Turning MQTT discovery off takes three requests and stops at the first that
 * fails, sending nothing after it: the retained discovery is removed while
 * the running app still has discovery on (it refuses once it is off), then
 * the setting is saved, then the app restarts, because until then it would
 * announce everything again.
 */
export default function HomeAssistantView({ onRestartRequired, onSectionSaved }: StandaloneSectionProps) {
  const { t } = useTranslation();
  const [config, setConfig] = useState<Section | null>(null);
  const [pairing, setPairing] = useState<Pairing | null>(null);
  const [addresses, setAddresses] = useState<string[]>([]);
  // null until the list has been read: not read is not the same as none paired.
  const [keys, setKeys] = useState<IntegrationKey[] | null>(null);
  const [connections, setConnections] = useState<Connection[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<'native' | 'discovery' | null>(null);
  const [revoking, setRevoking] = useState<string | null>(null);

  const loadClients = useCallback(async () => {
    const [listed, live] = await Promise.allSettled([
      axios.get('/api/api-keys', SLOW),
      axios.get('/api/native/clients', SLOW),
    ]);
    if (listed.status === 'fulfilled') {
      const all: IntegrationKey[] = listed.value.data?.keys ?? [];
      setKeys(all.filter((key) => key.scope === 'integration'));
    } else {
      setError(apiErrorMessage(listed.reason));
    }
    // 404 while the native API is off: nobody can be connected.
    setConnections(live.status === 'fulfilled' ? (live.value.data?.clients ?? []) : []);
  }, []);

  // Each part is shown as soon as it answers: the pairing answer can take a
  // root helper call of seconds, and the switches need not wait for it.
  const load = useCallback(async () => {
    setError(null);
    // Right after the controller starts, the first reads can take longer than
    // the panel's usual 5 s while it builds what it serves.
    const stored = axios.get('/api/config', SLOW).then(
      ({ data }) => setConfig(asSection(data?.config)),
      (err) => setError(apiErrorMessage(err)),
    );
    const paired = Promise.allSettled([axios.get('/api/native/pairing', SLOW)]).then(([result]) =>
      setPairing(readPairing(result)),
    );
    const certificate = axios.get('/api/security/certificate', SLOW).then(({ data }) => {
      const reached: unknown = data?.reached_by;
      setAddresses(Array.isArray(reached) ? reached.filter((a): a is string => typeof a === 'string' && isLocalAddress(a)) : []);
    }, () => undefined);
    await Promise.all([stored, paired, certificate, loadClients()]);
  }, [loadClients]);

  useEffect(() => {
    // load sets state only after its requests answer.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  const nativeOn = asSection(config?.native_api).enabled === true;
  const mqtt = config && 'mqtt' in config ? asSection(config.mqtt) : null;
  const discoveryOn = mqtt !== null && asSection(mqtt.ha_discovery).enabled !== false;

  const setNativeApi = async (enabled: boolean) => {
    setBusy('native');
    setError(null);
    setNotice(null);
    try {
      await updateSection('native_api', (section) => ({ ...section, enabled }), SLOW);
      setConfig((current) => ({ ...current, native_api: { ...asSection(current?.native_api), enabled } }));
      onSectionSaved?.('native_api');
      setNotice(t('home_assistant.native_saved'));
      onRestartRequired?.();
    } catch (err) {
      setError(apiErrorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const setDiscovery = async (enabled: boolean) => {
    if (!window.confirm(t(enabled ? 'home_assistant.discovery_on_confirm' : 'home_assistant.discovery_off_confirm'))) {
      return;
    }
    setBusy('discovery');
    setError(null);
    setNotice(null);
    let step: Step = enabled ? 'save' : 'remove';
    try {
      if (!enabled) await axios.post('/api/config/remove_ha_discovery', null, SLOW);
      step = 'save';
      await updateSection(
        'mqtt',
        (section) => ({ ...section, ha_discovery: { ...asSection(section.ha_discovery), enabled } }),
        SLOW,
      );
      setConfig((current) => {
        const stored = asSection(current?.mqtt);
        return { ...current, mqtt: { ...stored, ha_discovery: { ...asSection(stored.ha_discovery), enabled } } };
      });
      onSectionSaved?.('mqtt');
      step = 'restart';
      const { data } = await axios.post('/api/restart');
      // Not run as a service (a development run), the app cannot restart itself.
      if (data?.status !== 'success') throw new Error(String(data?.status));
      setNotice(t('home_assistant.restarting'));
    } catch (err) {
      const failed = step === 'save' && !enabled ? 'save_after_remove' : step;
      setError(t(`home_assistant.failed_${failed}`, { error: apiErrorMessage(err) }));
    } finally {
      setBusy(null);
    }
  };

  const paired = useCallback(
    (name: string) => {
      setNotice(t('home_assistant.paired', { name }));
      void loadClients();
    },
    [t, loadClients],
  );

  const revoke = async (key: IntegrationKey) => {
    setError(null);
    setNotice(null);
    try {
      await axios.delete(`/api/api-keys/${encodeURIComponent(key.id)}`);
      setNotice(t('api_keys.revoked', { name: key.name }));
      await loadClients();
    } catch (err) {
      setError(`${t('api_keys.revoke_failed')} ${apiErrorMessage(err)}`);
    } finally {
      setRevoking(null);
    }
  };

  if (config === null && error === null) {
    return (
      <SettingsPage>
        <LoadingState className="py-10" />
      </SettingsPage>
    );
  }

  return (
    <SettingsPage>
      {error && (
        <NoticeCallout
          variant="error"
          message={error}
          action={
            <button type="button" className="btn btn-outline btn-sm" onClick={() => void load()}>
              {t('home_assistant.retry')}
            </button>
          }
        />
      )}
      {notice && <NoticeCallout variant="success" message={notice} />}
      {nativeOn && discoveryOn && <NoticeCallout variant="warning" message={t('home_assistant.duplicates')} />}

      <SettingsCard icon={<FaHome />} title={t('home_assistant.native_title')} description={t('home_assistant.native_description')}>
        <ToggleRow
          checked={nativeOn}
          onChange={(on) => void setNativeApi(on)}
          label={t('home_assistant.native_toggle')}
          description={t('home_assistant.native_toggle_help')}
          busy={busy === 'native' || (config === null && error === null)}
          disabled={busy !== null || config === null}
        />
      </SettingsCard>

      <SettingsCard icon={<FaLink />} title={t('home_assistant.pairing_title')} description={t('home_assistant.pairing_description')}>
        <PairingDetails pairing={pairing} addresses={addresses} onPaired={paired} />
      </SettingsCard>

      <SettingsCard icon={<FaKey />} title={t('home_assistant.clients_title')} description={t('home_assistant.clients_description')}>
        <div className="space-y-3">
          {keys === null ? (
            error === null && <span className="loading loading-spinner loading-sm text-primary" />
          ) : keys.length === 0 ? (
            <p className="text-sm text-base-content/60">{t('home_assistant.no_clients')}</p>
          ) : (
            <ul className="stg-inset divide-y divide-base-content/10">
              {keys.map((key) => {
                const live = connections.find((c) => c.key_id === key.id);
                return (
                  <li key={key.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2.5">
                    <div className="min-w-0 flex-1">
                      <span className="block font-medium truncate">{key.name}</span>
                      <span className="block text-xs text-base-content/60">
                        {live ? (
                          <span className="text-success">
                            {t('home_assistant.connected', {
                              address: live.address,
                              since: new Date(live.since).toLocaleString(),
                            })}
                          </span>
                        ) : (
                          <>
                            {t('home_assistant.not_connected')}
                            {' · '}
                            {key.last_used
                              ? t('api_keys.last_used', { date: new Date(key.last_used).toLocaleDateString() })
                              : t('api_keys.never_used')}
                          </>
                        )}
                      </span>
                      <span className="block text-xs text-base-content/60">
                        {permissionSummary(t, key.scope, key.permissions)}
                      </span>
                    </div>
                    <KeyPermissionsButton
                      keyId={key.id}
                      keyName={key.name}
                      scope={key.scope}
                      permissions={key.permissions}
                      onSaved={() => void loadClients()}
                    />
                    {revoking === key.id ? (
                      <div className="flex flex-wrap items-center gap-1">
                        <span className="text-xs">{t('home_assistant.revoke_confirm')}</span>
                        <button type="button" className="btn btn-error btn-sm" onClick={() => void revoke(key)}>
                          {t('api_keys.revoke')}
                        </button>
                        <button type="button" className="btn btn-outline btn-sm" onClick={() => setRevoking(null)}>
                          {t('common.cancel')}
                        </button>
                      </div>
                    ) : (
                      <button
                        type="button"
                        className="btn btn-outline btn-error btn-sm"
                        onClick={() => setRevoking(key.id)}
                      >
                        {t('api_keys.revoke')}
                      </button>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
          <p className="text-xs text-base-content/60">
            {t('home_assistant.make_key_hint')}{' '}
            <Link to="/settings/accounts" className="link link-primary">
              {t('home_assistant.make_key')}
            </Link>
          </p>
        </div>
      </SettingsCard>

      {mqtt !== null && (
        <SettingsCard
          icon={<FaBroadcastTower />}
          title={t('home_assistant.discovery_title')}
          description={t('home_assistant.discovery_description')}
        >
          <ToggleRow
            checked={discoveryOn}
            onChange={(on) => void setDiscovery(on)}
            label={t('home_assistant.discovery_toggle')}
            description={t(discoveryOn ? 'home_assistant.discovery_off_confirm' : 'home_assistant.discovery_on_confirm')}
            busy={busy === 'discovery'}
            disabled={busy !== null}
          />
        </SettingsCard>
      )}
    </SettingsPage>
  );
}

function PairingDetails({
  pairing,
  addresses,
  onPaired,
}: {
  pairing: Pairing | null;
  addresses: string[];
  onPaired: (name: string) => void;
}) {
  const { t } = useTranslation();
  if (pairing === null) return <LoadingState className="py-6" />;
  switch (pairing.state) {
    case 'off':
      return <NoticeCallout variant="neutral" message={t('home_assistant.pairing_off')} />;
    case 'https':
      return <NoticeCallout variant="warning" message={t('home_assistant.pairing_https')} />;
    case 'not_ready':
      return <NoticeCallout variant="info" message={t('home_assistant.pairing_not_ready')} />;
    case 'error':
      return <NoticeCallout variant="error" message={pairing.message ?? t('home_assistant.pairing_unreadable')} />;
  }
  return (
    <div className="space-y-4">
      <PairWithCode onPaired={onPaired} />
      {pairing.trust === 'hostname' ? (
        <p className="text-sm">{t('home_assistant.trust_hostname')}</p>
      ) : (
        pairing.code && (
          <div className="space-y-1.5 border-t border-base-content/10 pt-4">
            <div className="text-[13px] font-medium">{t('home_assistant.other_clients')}</div>
            <p className="text-xs text-base-content/60">{t('home_assistant.code_help')}</p>
            {/* Never wrapped: a group cut in two is misread. A narrow screen scrolls it. */}
            <div className="overflow-x-auto">
              <span className="text-xs text-base-content/60">{t('home_assistant.code_label')}: </span>
              <code className="font-mono text-sm font-semibold tracking-wider whitespace-nowrap select-all">{pairing.code}</code>
            </div>
          </div>
        )
      )}
      {pairing.trust === 'pinned' && addresses.length > 0 && (
        <div className="space-y-1.5">
          <div className="text-[13px] font-medium">{t('home_assistant.addresses')}</div>
          <ul className="flex flex-wrap gap-2">
            {addresses.map((address) => (
              <li key={address}>
                <code className="rounded bg-base-content/5 px-2 py-1 text-xs">{address}</code>
              </li>
            ))}
          </ul>
        </div>
      )}
      {pairing.trust === 'pinned' && <p className="text-xs text-base-content/60">{t('home_assistant.no_cloud_name')}</p>}
    </div>
  );
}

/** "Pair Home Assistant": asks for a code, shows it large with the time it has left. */
function PairWithCode({ onPaired }: { onPaired: (name: string) => void }) {
  const { t } = useTranslation();
  const [issued, setIssued] = useState<IssuedCode | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (issued === null) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [issued]);

  // While a code is shown, look for the key it makes: an integration key
  // made after the code was (by the controller's clock: its expiry minus the
  // code's lifetime). Seen, the code is gone and the page says who paired.
  // In a ref: a callback that changes with every render would restart the timer before it ever fires.
  const notify = useRef(onPaired);
  useEffect(() => {
    notify.current = onPaired;
  });
  const shown = issued !== null && issued.expiresAt > now ? issued : null;
  useEffect(() => {
    if (shown === null) return;
    const since = shown.expiresAt - CODE_LIFETIME_MS;
    const timer = window.setInterval(async () => {
      try {
        const { data } = await axios.get('/api/api-keys');
        const made = ((data?.keys ?? []) as { name: string; scope: string; created_at: string }[]).find(
          (key) => key.scope === 'integration' && Date.parse(key.created_at) >= since - 1000,
        );
        if (made) {
          setIssued(null);
          notify.current(made.name);
        }
      } catch {
        // Asked again in three seconds.
      }
    }, 3000);
    return () => window.clearInterval(timer);
  }, [shown]);

  const issue = async () => {
    setBusy(true);
    setError(null);
    setCopied(false);
    try {
      const { data } = await axios.post('/api/native/pairing-code');
      const expiresAt = Date.parse(String(data?.expires_at));
      if (typeof data?.code !== 'string' || Number.isNaN(expiresAt)) throw new Error(t('home_assistant.pairing_unreadable'));
      setNow(Date.now());
      setIssued({ code: data.code, expiresAt });
    } catch (err) {
      setError(apiErrorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const left = issued === null ? 0 : Math.max(0, Math.ceil((issued.expiresAt - now) / 1000));
  const live = issued !== null && left > 0;

  return (
    <div className="space-y-3">
      {error && <NoticeCallout variant="error" message={error} />}
      {live ? (
        <div className="stg-inset p-4 text-center space-y-2 overflow-x-auto">
          <div className="text-xs font-medium text-base-content/60">{t('home_assistant.pair_code_label')}</div>
          {/* Never wrapped: a group cut in two is misread. A narrow screen scrolls it. */}
          <p className="font-mono text-xl sm:text-3xl font-semibold tracking-wider whitespace-nowrap select-all text-base-content">
            {issued.code}
          </p>
          <div className="flex flex-wrap items-center justify-center gap-2">
            <button type="button" className="btn btn-sm" onClick={async () => setCopied(await copyToClipboard(issued.code))}>
              {copied ? t('api_keys.copied') : t('api_keys.copy')}
            </button>
            <span className="text-xs text-base-content/60">{t('home_assistant.pair_expires', { time: clock(left) })}</span>
          </div>
        </div>
      ) : (
        issued !== null && <NoticeCallout variant="warning" message={t('home_assistant.pair_expired')} />
      )}
      <p className="text-sm">{t('home_assistant.pair_help')}</p>
      <button type="button" className="btn btn-primary btn-sm" disabled={busy} onClick={() => void issue()}>
        {issued === null ? t('home_assistant.pair_button') : t('home_assistant.pair_new')}
      </button>
    </div>
  );
}

import { useCallback, useEffect, useState, FormEvent } from 'react';
import type { AxiosError } from 'axios';
import { FaKey } from 'react-icons/fa';
import axios from '@/api/axios';
import { copyToClipboard } from '@/utils/clipboard';
import { useTranslation } from '../hooks/useTranslation';
import { SettingsCard, FormField, FormActions, NoticeCallout } from './UISettings/ui';
import { LoadingState } from '@/components/ui/LoadingState';
import { MCP_CLIENTS } from './mcpClients';
import KeyPermissionsButton, {
  PermissionChips,
  PermissionFields,
  defaultPermissions,
  hasPermissions,
  type KeyPermissions,
} from './KeyPermissions';

type Scope = 'read' | 'propose' | 'write' | 'integration';

interface ApiKey {
  id: string;
  name: string;
  owner: string;
  scope: Scope;
  created_at: string;
  expires_at: string;
  last_used: string;
  last_ip?: string;
  last_agent?: string;
  permissions?: KeyPermissions;
}

// An integration key lives in another system's settings, so it lasts a year unless the person picks otherwise.
const INTEGRATION_DAYS = 365;
// What the server accepts (boneio/core/auth/api_keys.py LIFETIMES_DAYS).
const LIFETIMES = [7, 30, 90, 365];

function errorMessage(err: unknown, fallback: string): string {
  return (err as AxiosError<{ detail?: string }>)?.response?.data?.detail || fallback;
}

/** A client connected over the native API now, as /api/native/clients lists it. */
interface Connection {
  key_id: string;
  address?: string;
}

/** The scopes an AI agent uses over MCP; the rest are integrations. */
const AGENT_SCOPES: Scope[] = ['read', 'propose', 'write'];

interface Props {
  /** Whether the MCP server answers; null while not known. Agent keys do nothing while it is off. */
  mcpEnabled?: boolean | null;
  /** Turns the MCP server on, from the notice over the agent keys. */
  onEnableMcp?: () => void;
}

function day(iso: string): string {
  return new Date(iso).toLocaleDateString();
}

/**
 * API keys: the credentials an AI agent, Home Assistant or a script uses
 * instead of a login, in one list grouped by who uses them, each with what it
 * may do in view.
 *
 * The secret is in the response that makes a key and nowhere else, so it is
 * shown here once, until the card is left. Making a key asks for the password
 * again (the axios interceptor handles that); revoking one does not — taking
 * access away is never the risky direction.
 */
export default function ApiKeysCard({ mcpEnabled = null, onEnableMcp }: Props = {}) {
  const { t } = useTranslation();
  const [keys, setKeys] = useState<ApiKey[]>([]);
  const [connections, setConnections] = useState<Connection[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [name, setName] = useState('');
  const [scope, setScope] = useState<Scope>('read');
  const [days, setDays] = useState(30);
  const [permissions, setPermissions] = useState<KeyPermissions>({});
  const [isCreating, setIsCreating] = useState(false);
  const [secret, setSecret] = useState<string | null>(null);
  // The kind of the key just made: an integration key cannot reach MCP, so it gets no MCP snippet.
  const [secretScope, setSecretScope] = useState<Scope>('read');
  const [copied, setCopied] = useState(false);
  const [revoking, setRevoking] = useState<string | null>(null);
  const [clientId, setClientId] = useState(MCP_CLIENTS[0].id);
  const [copiedSnippet, setCopiedSnippet] = useState(false);
  const client = MCP_CLIENTS.find((c) => c.id === clientId) ?? MCP_CLIENTS[0];
  const snippet = secret ? client.snippet(`${window.location.origin}/api/mcp`, secret) : '';

  const load = useCallback(async () => {
    try {
      const [listed, live] = await Promise.allSettled([
        axios.get('/api/api-keys', { timeout: 30000 }),
        axios.get('/api/native/clients', { timeout: 30000 }),
      ]);
      if (listed.status === 'rejected') throw listed.reason;
      setKeys(listed.value.data.keys ?? []);
      // 404 while the native API is off: nobody can be connected.
      setConnections(live.status === 'fulfilled' ? (live.value.data?.clients ?? []) : []);
      setError(null);
    } catch (err: unknown) {
      setError(errorMessage(err, t('api_keys.load_failed')));
    } finally {
      setIsLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleCreate = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setIsCreating(true);
    try {
      const { data } = await axios.post('/api/api-keys', {
        name,
        scope,
        days,
        ...(hasPermissions(scope) && { permissions }),
      });
      setSecret(data.secret);
      setSecretScope(scope);
      setCopied(false);
      setName('');
      await load();
    } catch (err: unknown) {
      setError(errorMessage(err, t('api_keys.create_failed')));
    } finally {
      setIsCreating(false);
    }
  };

  const handleRevoke = async (key: ApiKey) => {
    setError(null);
    setNotice(null);
    try {
      await axios.delete(`/api/api-keys/${encodeURIComponent(key.id)}`);
      setNotice(t('api_keys.revoked', { name: key.name }));
      await load();
    } catch (err: unknown) {
      setError(errorMessage(err, t('api_keys.revoke_failed')));
    } finally {
      setRevoking(null);
    }
  };

  return (
    <>
      <SettingsCard icon={<FaKey />} title={t('api_keys.title')} description={t('api_keys.intro')}>
        {error && <NoticeCallout variant="error" message={error} />}
        {notice && <NoticeCallout variant="success" message={notice} />}
        {secret && (
          <div className="alert alert-warning flex-col items-stretch gap-2">
            <span className="font-medium">{t('api_keys.created_title')}</span>
            <div className="flex gap-2">
              <code className="flex-1 break-all rounded bg-base-100 px-2 py-1 text-xs">{secret}</code>
              <button
                type="button"
                className="btn btn-sm"
                onClick={async () => setCopied(await copyToClipboard(secret))}
              >
                {copied ? t('api_keys.copied') : t('api_keys.copy')}
              </button>
            </div>
            {secretScope !== 'integration' && (
              <>
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <span>{t('api_keys.mcp_title')}</span>
                  <select
                    className="select select-bordered select-xs"
                    value={client.id}
                    onChange={(e) => {
                      setClientId(e.target.value);
                      setCopiedSnippet(false);
                    }}
                  >
                    {MCP_CLIENTS.map((c) => (
                      <option key={c.id} value={c.id}>{c.label}</option>
                    ))}
                  </select>
                </div>
                <span className="text-xs">{t(`api_keys.mcp_where_${client.where}`)}</span>
                <div className="flex items-start gap-2">
                  <pre className="flex-1 overflow-x-auto whitespace-pre-wrap break-all rounded bg-base-100 px-2 py-1 text-xs">{snippet}</pre>
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={async () => setCopiedSnippet(await copyToClipboard(snippet))}
                  >
                    {copiedSnippet ? t('api_keys.copied') : t('api_keys.copy')}
                  </button>
                </div>
                <span className="text-xs">{t(`api_keys.mcp_ca_${client.ca}`)}</span>
                <span className="text-xs text-base-content/70">{t('api_keys.mcp_web_apps')}</span>
              </>
            )}
          </div>
        )}
        {isLoading ? (
          <LoadingState className="py-6" />
        ) : keys.length === 0 ? (
          <p className="text-sm text-base-content/60">{t('api_keys.empty')}</p>
        ) : (
          (['agents', 'integrations'] as const).map((group) => {
            const members = keys.filter((key) => AGENT_SCOPES.includes(key.scope) === (group === 'agents'));
            if (members.length === 0) return null;
            return (
              <section key={group} className="space-y-2">
                <h4 className="text-xs font-semibold uppercase tracking-wide text-base-content/60">
                  {t(`api_keys.group_${group}`)}
                </h4>
                {group === 'agents' && mcpEnabled === false && (
                  <NoticeCallout
                    variant="warning"
                    message={t('api_keys.mcp_off_notice')}
                    action={
                      onEnableMcp && (
                        <button type="button" className="btn btn-outline btn-sm" onClick={onEnableMcp}>
                          {t('api_keys.mcp_turn_on')}
                        </button>
                      )
                    }
                  />
                )}
                <ul className="stg-inset divide-y divide-base-content/10">
                  {members.map((key) => {
                    const live = connections.filter((c) => c.key_id === key.id);
                    return (
                      <li key={key.id} className="flex flex-col gap-3 px-3 py-3 sm:flex-row sm:items-center">
                        <div className="min-w-0 flex-1 space-y-1.5">
                          <div className="flex items-center gap-2">
                            <span className="font-medium truncate">{key.name}</span>
                            <span className="badge badge-ghost badge-sm shrink-0">{t(`api_keys.scope_${key.scope}`)}</span>
                          </div>
                          {live.length > 0 && (
                            <div className="text-xs text-success">
                              {t('api_keys.connected_from', { address: live.map((c) => c.address).filter(Boolean).join(', ') })}
                            </div>
                          )}
                          <PermissionChips scope={key.scope} permissions={key.permissions} />
                          <div className="text-xs text-base-content/60">
                            {t('api_keys.owner', { owner: key.owner })}
                            {' · '}
                            {t('api_keys.expires', { date: day(key.expires_at) })}
                            {' · '}
                            {key.last_used ? t('api_keys.last_used', { date: day(key.last_used) }) : t('api_keys.never_used')}
                            {key.last_ip && (
                              <span title={key.last_agent || undefined}>
                                {' · '}
                                {t('api_keys.last_from', { ip: key.last_ip })}
                              </span>
                            )}
                          </div>
                        </div>
                        {/* Under the text on a phone, beside it from sm up. */}
                        <div className="flex flex-wrap items-center gap-2 sm:shrink-0">
                          <KeyPermissionsButton
                            keyId={key.id}
                            keyName={key.name}
                            scope={key.scope}
                            permissions={key.permissions}
                            onSaved={() => void load()}
                          />
                          {revoking === key.id ? (
                            <div className="flex items-center gap-1">
                              <span className="text-xs">{t('api_keys.revoke_confirm')}</span>
                              <button className="btn btn-error btn-sm" onClick={() => handleRevoke(key)}>
                                {t('api_keys.revoke')}
                              </button>
                              <button className="btn btn-outline btn-sm" onClick={() => setRevoking(null)}>
                                {t('common.cancel')}
                              </button>
                            </div>
                          ) : (
                            <button className="btn btn-outline btn-error btn-sm" onClick={() => setRevoking(key.id)}>
                              {t('api_keys.revoke')}
                            </button>
                          )}
                        </div>
                      </li>
                    );
                  })}
                </ul>
              </section>
            );
          })
        )}
      </SettingsCard>

      <form onSubmit={handleCreate}>
        <SettingsCard
          icon={<FaKey />}
          title={t('api_keys.add_title')}
          footer={
            <FormActions>
              <button type="submit" className="btn btn-primary btn-sm gap-2" disabled={isCreating || !name.trim()}>
                {isCreating && <span className="loading loading-spinner loading-xs" />}
                {t('api_keys.create_button')}
              </button>
            </FormActions>
          }
        >
          <div className="grid grid-cols-1 sm:grid-cols-[1fr_auto_auto] gap-3">
            <FormField label={t('api_keys.name')}>
              <input
                type="text"
                className="input input-bordered w-full"
                placeholder={t('api_keys.name_placeholder')}
                maxLength={64}
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </FormField>
            <FormField label={t('api_keys.scope')} className="sm:w-40">
              <select
                className="select select-bordered w-full"
                value={scope}
                onChange={(e) => {
                  const next = e.target.value as Scope;
                  setScope(next);
                  setPermissions(defaultPermissions(next));
                  if (next === 'integration') setDays(INTEGRATION_DAYS);
                }}
              >
                {/* Grouped as the key list is, so "write" and "integration" are not read as two strengths of one thing. */}
                <optgroup label={t('api_keys.group_agents')}>
                  {AGENT_SCOPES.map((s) => (
                    <option key={s} value={s}>{t(`api_keys.scope_${s}`)}</option>
                  ))}
                </optgroup>
                <optgroup label={t('api_keys.group_integrations')}>
                  <option value="integration">{t('api_keys.scope_integration')}</option>
                </optgroup>
              </select>
            </FormField>
            <FormField label={t('api_keys.days')} className="sm:w-32">
              <select
                className="select select-bordered w-full"
                value={days}
                onChange={(e) => setDays(Number(e.target.value))}
              >
                {LIFETIMES.map((d) => (
                  <option key={d} value={d}>{t('api_keys.days_option', { days: d })}</option>
                ))}
              </select>
            </FormField>
          </div>
          <p className="mt-3 text-xs text-base-content/70">{t(`api_keys.scope_${scope}_hint`)}</p>
          {hasPermissions(scope) && (
            <div className="mt-3 space-y-3">
              <PermissionFields scope={scope} value={permissions} onChange={setPermissions} />
            </div>
          )}
          {AGENT_SCOPES.includes(scope) && mcpEnabled === false && (
            <NoticeCallout className="mt-3" variant="warning" message={t('api_keys.mcp_off_create')} />
          )}
        </SettingsCard>
      </form>
    </>
  );
}

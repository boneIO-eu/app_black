import { useCallback, useEffect, useState } from 'react';
import type { AxiosError } from 'axios';
import { FaKey } from 'react-icons/fa';
import axios from '@/api/axios';
import { useTranslation } from '../hooks/useTranslation';
import { SettingsCard, NoticeCallout } from './UISettings/ui';
import { LoadingState } from '@/components/ui/LoadingState';
import KeyPermissionsButton, { PermissionChips, type KeyPermissions } from './KeyPermissions';
import NewApiKeyDialog from './NewApiKeyDialog';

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
 * A key is made in NewApiKeyDialog, which shows its secret once. Making a
 * key asks for the password again (the axios interceptor handles that);
 * revoking one does not — taking access away is never the risky direction.
 */
export default function ApiKeysCard({ mcpEnabled = null, onEnableMcp }: Props = {}) {
  const { t } = useTranslation();
  const [keys, setKeys] = useState<ApiKey[]>([]);
  const [connections, setConnections] = useState<Connection[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState<string | null>(null);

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
    // load sets state only after its request answers.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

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
      <SettingsCard
        icon={<FaKey />}
        title={t('api_keys.title')}
        description={t('api_keys.intro')}
        action={
          <button type="button" className="btn btn-outline btn-sm" onClick={() => setCreating(true)}>
            {t('api_keys.add_title')}
          </button>
        }
      >
        {error && <NoticeCallout variant="error" message={error} />}
        {notice && <NoticeCallout variant="success" message={notice} />}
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

      <NewApiKeyDialog
        open={creating}
        onClose={() => setCreating(false)}
        onCreated={() => void load()}
        mcpEnabled={mcpEnabled}
        onEnableMcp={onEnableMcp}
      />
    </>
  );
}

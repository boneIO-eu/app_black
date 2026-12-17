import { useState } from 'react';
import type { AxiosError } from 'axios';
import axios from '@/api/axios';
import { copyToClipboard } from '@/utils/clipboard';
import { useTranslation } from '../hooks/useTranslation';
import { FormField, NoticeCallout } from './UISettings/ui';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from './ui/dialog';
import { MCP_CLIENTS } from './mcpClients';
import { PermissionFields, defaultPermissions, hasPermissions, type KeyPermissions } from './KeyPermissions';

type Kind = 'agent' | 'integration';
type AgentScope = 'read' | 'propose' | 'write';
/** Both are integration keys; which one only names the key. */
type Target = 'home_assistant' | 'boneio';

// What the server accepts (boneio/core/auth/api_keys.py LIFETIMES_DAYS).
const LIFETIMES = [7, 30, 90, 365];
// An integration key lives in another system's settings, so it lasts a year unless the person picks otherwise.
const DAYS: Record<Kind, number> = { agent: 30, integration: 365 };
const AGENT_SCOPES: AgentScope[] = ['read', 'propose', 'write'];
const TARGETS: Target[] = ['home_assistant', 'boneio'];

/** The bordered radio card the onboarding wizard uses. */
const CARD =
  'flex items-start gap-3 px-3.5 py-3 rounded-xl border border-base-content/10 bg-base-100 cursor-pointer select-none transition-colors hover:border-base-content/20 has-[:checked]:border-primary/50 has-[:checked]:bg-primary/5 has-[:checked]:ring-1 has-[:checked]:ring-primary/20 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-primary/40';

function Choice({ name, checked, onSelect, title, hint }: {
  name: string;
  checked: boolean;
  onSelect: () => void;
  title: string;
  hint: string;
}) {
  return (
    <label className={CARD}>
      <input type="radio" name={name} className="radio radio-primary radio-sm mt-0.5 shrink-0" checked={checked} onChange={onSelect} />
      <span>
        <span className="block text-sm font-medium">{title}</span>
        <span className="block text-xs text-base-content/60">{hint}</span>
      </span>
    </label>
  );
}

function Step({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="space-y-2">
      <h4 className="text-xs font-semibold uppercase tracking-wide text-base-content/60">{title}</h4>
      {children}
    </section>
  );
}

interface Props {
  open: boolean;
  onClose: () => void;
  /** A key was made: the list loads again. */
  onCreated: () => void;
  mcpEnabled?: boolean | null;
  onEnableMcp?: () => void;
}

/**
 * Makes an API key by asking, in order, who it is for, what it may do, and
 * then its name and lifetime, which are filled in already. The secret is
 * shown here once, with the MCP client setup for an agent; closing the
 * dialog forgets it.
 */
export default function NewApiKeyDialog({ open, onClose, onCreated, mcpEnabled = null, onEnableMcp }: Props) {
  const { t } = useTranslation();
  const [kind, setKind] = useState<Kind | null>(null);
  const [agentScope, setAgentScope] = useState<AgentScope | null>(null);
  const [target, setTarget] = useState<Target | null>(null);
  const [permissions, setPermissions] = useState<KeyPermissions>({});
  const [name, setName] = useState('');
  const [nameEdited, setNameEdited] = useState(false);
  const [days, setDays] = useState(30);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [secret, setSecret] = useState<string | null>(null);
  const [mcpName, setMcpName] = useState('boneio');
  const [copied, setCopied] = useState(false);
  const [clientId, setClientId] = useState(MCP_CLIENTS[0].id);
  const [copiedSnippet, setCopiedSnippet] = useState(false);

  const scope = kind === 'integration' ? (target && 'integration') : agentScope;
  const client = MCP_CLIENTS.find((c) => c.id === clientId) ?? MCP_CLIENTS[0];
  const snippet = secret ? client.snippet(`${window.location.origin}/api/mcp`, secret, mcpName) : '';

  const reset = () => {
    setKind(null);
    setAgentScope(null);
    setTarget(null);
    setPermissions({});
    setName('');
    setNameEdited(false);
    setDays(30);
    setError(null);
    setSecret(null);
    setCopied(false);
    setCopiedSnippet(false);
  };

  const close = () => {
    if (creating) return;
    reset();
    onClose();
  };

  /** The name follows the choices until the person types their own. */
  const suggest = (next: string) => {
    if (!nameEdited) setName(next);
  };

  const chooseKind = (next: Kind) => {
    setKind(next);
    setAgentScope(null);
    setTarget(null);
    setPermissions({});
    setDays(DAYS[next]);
    suggest(next === 'agent' ? t('api_keys.new.default_agent') : '');
  };

  const chooseAgentScope = (next: AgentScope) => {
    setAgentScope(next);
    setPermissions(defaultPermissions(next));
  };

  const chooseTarget = (next: Target) => {
    setTarget(next);
    setPermissions(defaultPermissions('integration'));
    suggest(t(`api_keys.new.default_${next}`));
  };

  const create = async () => {
    if (!scope) return;
    setCreating(true);
    setError(null);
    try {
      const { data } = await axios.post('/api/api-keys', {
        name: name.trim(),
        scope,
        days,
        ...(hasPermissions(scope) && { permissions }),
      });
      setSecret(data.secret);
      setMcpName(data.mcp_name || 'boneio');
      onCreated();
    } catch (err: unknown) {
      setError((err as AxiosError<{ detail?: string }>)?.response?.data?.detail || t('api_keys.create_failed'));
    } finally {
      setCreating(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(next) => !next && close()}>
      <DialogContent className="sm:max-w-lg max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="pr-8">{t('api_keys.add_title')}</DialogTitle>
          {!secret && <DialogDescription>{t('api_keys.new.intro')}</DialogDescription>}
        </DialogHeader>

        {secret ? (
          <div className="space-y-3">
            <NoticeCallout variant="warning" message={t('api_keys.created_title')} />
            <div className="flex gap-2">
              <code className="flex-1 break-all rounded bg-base-200 px-2 py-1 text-xs">{secret}</code>
              <button type="button" className="btn btn-outline btn-sm" onClick={async () => setCopied(await copyToClipboard(secret))}>
                {copied ? t('api_keys.copied') : t('api_keys.copy')}
              </button>
            </div>
            {kind === 'agent' && (
              <>
                {mcpEnabled === false && (
                  <NoticeCallout
                    variant="warning"
                    message={t('api_keys.mcp_off_create')}
                    action={
                      onEnableMcp && (
                        <button type="button" className="btn btn-outline btn-sm" onClick={onEnableMcp}>
                          {t('api_keys.mcp_turn_on')}
                        </button>
                      )
                    }
                  />
                )}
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
                <p className="text-xs">{t(`api_keys.mcp_where_${client.where}`)}</p>
                <div className="flex items-start gap-2">
                  <pre className="flex-1 overflow-x-auto whitespace-pre-wrap break-all rounded bg-base-200 px-2 py-1 text-xs">{snippet}</pre>
                  <button type="button" className="btn btn-outline btn-sm" onClick={async () => setCopiedSnippet(await copyToClipboard(snippet))}>
                    {copiedSnippet ? t('api_keys.copied') : t('api_keys.copy')}
                  </button>
                </div>
                <p className="text-xs">{t(`api_keys.mcp_ca_${client.ca}`)}</p>
                <p className="text-xs text-base-content/70">{t('api_keys.mcp_web_apps')}</p>
              </>
            )}
          </div>
        ) : (
          <div className="space-y-4">
            {error && <NoticeCallout variant="error" message={error} />}
            <Step title={t('api_keys.new.who')}>
              <div className="grid gap-2 sm:grid-cols-2">
                {(['agent', 'integration'] as const).map((k) => (
                  <Choice
                    key={k}
                    name="new-key-kind"
                    checked={kind === k}
                    onSelect={() => chooseKind(k)}
                    title={t(`api_keys.new.kind_${k}`)}
                    hint={t(`api_keys.new.kind_${k}_hint`)}
                  />
                ))}
              </div>
            </Step>

            {kind === 'agent' && (
              <Step title={t('api_keys.new.what')}>
                <div className="space-y-2">
                  {AGENT_SCOPES.map((s) => (
                    <Choice
                      key={s}
                      name="new-key-scope"
                      checked={agentScope === s}
                      onSelect={() => chooseAgentScope(s)}
                      title={t(`api_keys.new.scope_${s}`)}
                      hint={t(`api_keys.scope_${s}_hint`)}
                    />
                  ))}
                </div>
              </Step>
            )}

            {kind === 'integration' && (
              <Step title={t('api_keys.new.for_what')}>
                <div className="grid gap-2 sm:grid-cols-2">
                  {TARGETS.map((x) => (
                    <Choice
                      key={x}
                      name="new-key-target"
                      checked={target === x}
                      onSelect={() => chooseTarget(x)}
                      title={t(`api_keys.new.target_${x}`)}
                      hint={t(`api_keys.new.target_${x}_hint`)}
                    />
                  ))}
                </div>
              </Step>
            )}

            {scope && hasPermissions(scope) && (
              <Step title={t('key_permissions.button')}>
                <div className="space-y-3">
                  <PermissionFields scope={scope} value={permissions} onChange={setPermissions} />
                </div>
              </Step>
            )}

            {scope && (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_auto]">
                <FormField label={t('api_keys.name')}>
                  <input
                    type="text"
                    className="input input-bordered w-full"
                    placeholder={t('api_keys.name_placeholder')}
                    maxLength={64}
                    value={name}
                    onChange={(e) => {
                      setName(e.target.value);
                      setNameEdited(true);
                    }}
                  />
                </FormField>
                <FormField label={t('api_keys.days')} className="sm:w-32">
                  <select className="select select-bordered w-full" value={days} onChange={(e) => setDays(Number(e.target.value))}>
                    {LIFETIMES.map((d) => (
                      <option key={d} value={d}>{t('api_keys.days_option', { days: d })}</option>
                    ))}
                  </select>
                </FormField>
              </div>
            )}
          </div>
        )}

        <DialogFooter>
          {secret ? (
            <button type="button" className="btn btn-primary btn-sm max-sm:btn-lg" onClick={close}>
              {t('api_keys.new.done')}
            </button>
          ) : (
            <>
              <button type="button" className="btn btn-outline btn-sm max-sm:btn-lg" disabled={creating} onClick={close}>
                {t('common.cancel')}
              </button>
              <button
                type="button"
                className="btn btn-primary btn-sm max-sm:btn-lg gap-2"
                disabled={!scope || !name.trim() || creating}
                onClick={() => void create()}
              >
                {creating && <span className="loading loading-spinner loading-xs" />}
                {t('api_keys.create_button')}
              </button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

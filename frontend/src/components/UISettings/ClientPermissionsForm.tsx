import { useTranslation } from '@/hooks/useTranslation';
import { NoticeCallout } from './ui';
import type { ConfigRecord } from '@/types/jsonSchema';

type Client = 'home_assistant' | 'mcp' | 'boneio_black';
type Action = 'control' | 'system' | 'config' | 'areas' | 'area_names' | 'names';

interface Props {
  data: ConfigRecord | undefined;
  onChange: (data: ConfigRecord) => void;
}

const CLIENTS: Client[] = ['home_assistant', 'mcp', 'boneio_black'];

/** The controller's own defaults for each field a client has; the file may leave any out. */
export const DEFAULTS: Record<Client, Partial<Record<Action, boolean>>> = {
  home_assistant: { control: true, system: true, areas: true, area_names: true, names: false },
  mcp: { control: true, config: true, areas: true, names: true },
  boneio_black: { control: true, names: false, areas: false },
};

/** Rows of the table; a client without a field for a row has an unavailable cell. */
const ROWS: Action[] = ['control', 'system', 'config', 'areas', 'area_names', 'names'];

/** Fields another controller cannot be given until a configuration sent over CAN is signed. */
const NEEDS_SIGNING: Partial<Record<Client, Action[]>> = { boneio_black: ['names', 'areas'] };

/** What turning a field off in an agent's column takes with it: a save is a configuration change first. */
const NEEDS_CONFIG: Partial<Record<Client, Action[]>> = { mcp: ['names', 'areas'] };

function valueOf(data: ConfigRecord | undefined, client: Client, action: Action): boolean {
  const column = data?.[client] as Record<string, unknown> | undefined;
  const set = column?.[action];
  return typeof set === 'boolean' ? set : (DEFAULTS[client][action] ?? false);
}

/**
 * What each kind of client may change: Home Assistant over the native API, an
 * agent over MCP, another boneIO Black over CAN.
 *
 * Every change writes the whole table, so the file says what is allowed
 * instead of leaning on defaults. Saving asks for the password: that is the
 * server's rule, and the panel's usual prompt answers it.
 */
export default function ClientPermissionsForm({ data, onChange }: Props) {
  const { t } = useTranslation();

  const toggle = (client: Client, action: Action, checked: boolean) => {
    const next: Record<string, Record<string, boolean>> = {};
    for (const c of CLIENTS) {
      next[c] = {};
      for (const a of Object.keys(DEFAULTS[c]) as Action[]) next[c][a] = valueOf(data, c, a);
    }
    next[client][action] = checked;
    onChange({ ...data, ...next });
  };

  return (
    <div className="space-y-4">
      <p className="text-sm text-base-content/70">{t('client_permissions.intro')}</p>
      <NoticeCallout variant="info" message={t('client_permissions.scope_note')} />
      <div className="overflow-x-auto rounded-[var(--radius-field)] border border-base-300 bg-base-100">
        <table className="table">
          <thead>
            <tr>
              <th>{t('client_permissions.action')}</th>
              {CLIENTS.map((client) => (
                <th key={client} className="text-center">
                  {t(`client_permissions.clients.${client}`)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {ROWS.map((action) => (
              <tr key={action}>
                <td>
                  <div className="text-sm font-medium">{t(`client_permissions.rows.${action}`)}</div>
                  <div className="text-xs text-base-content/50 mt-0.5">{t(`client_permissions.rows.${action}_hint`)}</div>
                </td>
                {CLIENTS.map((client) => {
                  const has = action in DEFAULTS[client];
                  const signing = NEEDS_SIGNING[client]?.includes(action) ?? false;
                  const dependent = (NEEDS_CONFIG[client]?.includes(action) ?? false) && !valueOf(data, client, 'config');
                  const hint = !has
                    ? t('client_permissions.unavailable')
                    : signing
                      ? t('client_permissions.needs_signing')
                      : dependent
                        ? t('client_permissions.needs_config')
                        : undefined;
                  return (
                    <td key={client} className="text-center" title={hint}>
                      <input
                        type="checkbox"
                        className="toggle toggle-primary"
                        aria-label={`${t(`client_permissions.rows.${action}`)}: ${t(`client_permissions.clients.${client}`)}`}
                        checked={has && valueOf(data, client, action)}
                        disabled={!has || signing || dependent}
                        onChange={(e) => toggle(client, action, e.target.checked)}
                      />
                      {hint && <div className="text-xs text-base-content/50 mt-1">{hint}</div>}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <NoticeCallout variant="warning" message={t('client_permissions.can_note')} />
    </div>
  );
}

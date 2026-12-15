import { useTranslation } from '@/hooks/useTranslation';
import { NoticeCallout } from './ui';
import type { ConfigRecord } from '@/types/jsonSchema';

interface Props {
  data: ConfigRecord | undefined;
  onChange: (data: ConfigRecord) => void;
  /** False inside a card that already carries the title and description. */
  showHeading?: boolean;
}

/** The controller's own defaults; the file may leave any out. */
export const DEFAULTS = { control: true, names: false, areas: false };

/** Fields another controller cannot be given until a configuration sent over CAN is signed. */
const NEEDS_SIGNING = ['names', 'areas'] as const;

function valueOf(data: ConfigRecord | undefined, field: keyof typeof DEFAULTS): boolean {
  const column = data?.boneio_black as Record<string, unknown> | undefined;
  const set = column?.[field];
  return typeof set === 'boolean' ? set : DEFAULTS[field];
}

/**
 * What another boneIO Black may do to this controller over CAN. Home Assistant
 * and agents are not here: their permissions belong to each API key.
 *
 * Every change writes the whole column, so the file says what is allowed
 * instead of leaning on defaults. Saving asks for the password: that is the
 * server's rule, and the panel's usual prompt answers it.
 */
export default function ClientPermissionsForm({ data, onChange, showHeading = true }: Props) {
  const { t } = useTranslation();

  const toggle = (field: keyof typeof DEFAULTS, checked: boolean) => {
    const next = {
      control: valueOf(data, 'control'),
      names: valueOf(data, 'names'),
      areas: valueOf(data, 'areas'),
      [field]: checked,
    };
    onChange({ ...data, boneio_black: next });
  };

  return (
    <div className="space-y-4">
      <div className="rounded-[var(--radius-field)] border border-base-300 bg-base-100 p-4 space-y-3">
        {showHeading && (
          <>
            <h3 className="text-sm font-semibold">{t('client_permissions.can_title')}</h3>
            <p className="text-xs text-base-content/60">{t('client_permissions.can_description')}</p>
          </>
        )}
        {(['control', 'names', 'areas'] as const).map((field) => {
          const signing = (NEEDS_SIGNING as readonly string[]).includes(field);
          return (
            <label key={field} className="flex items-start gap-3">
              <input
                type="checkbox"
                className="toggle toggle-primary"
                aria-label={t(`client_permissions.fields.${field}`)}
                checked={valueOf(data, field)}
                disabled={signing}
                onChange={(e) => toggle(field, e.target.checked)}
              />
              <span>
                <span className="block text-sm font-medium">{t(`client_permissions.fields.${field}`)}</span>
                <span className="block text-xs text-base-content/60">
                  {signing ? t('client_permissions.needs_signing') : t(`client_permissions.hints.${field}`)}
                </span>
              </span>
            </label>
          );
        })}
      </div>
      <NoticeCallout variant="info" message={t('client_permissions.scope_note')} />
      <NoticeCallout variant="warning" message={t('client_permissions.can_note')} />
    </div>
  );
}

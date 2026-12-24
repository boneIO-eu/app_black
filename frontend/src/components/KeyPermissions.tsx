import { useState } from 'react';
import type { AxiosError } from 'axios';
import axios from '@/api/axios';
import { useTranslation } from '@/hooks/useTranslation';
import { NoticeCallout } from './UISettings/ui';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from './ui/dialog';

export type KeyPermissions = Record<string, boolean>;

/** Which permissions a key of this scope has, with the default of each; read and propose keys have none (the server agrees). */
const DEFAULTS: Record<string, KeyPermissions> = {
  integration: { control: true, alarm: true, system: true, areas: true, area_names: true, names: true },
  controller: { control: true },
  write: { control: true, areas: true, names: true },
};
const FIELDS: Record<string, string[]> = Object.fromEntries(
  Object.entries(DEFAULTS).map(([scope, fields]) => [scope, Object.keys(fields)]),
);

/** The permissions a new key of this scope starts with. */
export function defaultPermissions(scope: string): KeyPermissions {
  return { ...(DEFAULTS[scope] ?? {}) };
}

/**
 * The dialog's groups, by kind of action rather than kind of device: a device
 * type that gains, say, renaming joins the field that is already there.
 */
const GROUPS: { id: string; fields: string[] }[] = [
  { id: 'control', fields: ['control', 'alarm', 'system'] },
  { id: 'organise', fields: ['areas', 'area_names', 'names'] },
];

/** One checkbox per permission of ``scope``, grouped; for a new key's form and for the dialog. */
export function PermissionFields({ scope, value, onChange }: {
  scope: string;
  value: KeyPermissions;
  onChange: (next: KeyPermissions) => void;
}) {
  const { t } = useTranslation();
  const fields = FIELDS[scope] ?? [];
  return (
    <>
      {GROUPS.filter((group) => group.fields.some((field) => fields.includes(field))).map((group) => (
        <section key={group.id} className="space-y-2">
          <h4 className="text-xs font-semibold uppercase tracking-wide text-base-content/60">
            {t(`key_permissions.groups.${group.id}`)}
          </h4>
          <ul className="space-y-2">
            {group.fields.filter((field) => fields.includes(field)).map((field) => (
              <li key={field}>
                <label className="flex items-start gap-3 cursor-pointer">
                  <input
                    type="checkbox"
                    className="checkbox checkbox-sm mt-0.5"
                    checked={value[field] === true}
                    onChange={(e) => onChange({ ...value, [field]: e.target.checked })}
                  />
                  <span>
                    <span className="block text-sm font-medium">{t(`key_permissions.fields.${field}`)}</span>
                    <span className="block text-xs text-base-content/60">
                      {/* Another controller reaches less with the same permission. */}
                      {t(`key_permissions.hints.${scope === 'controller' ? `${field}_controller` : field}`)}
                    </span>
                  </span>
                </label>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </>
  );
}

/** A key has permissions to set when its scope has fields. */
export function hasPermissions(scope: string): boolean {
  return scope in FIELDS;
}

/**
 * What a key may do, in a list of keys: one chip per permission of its scope,
 * coloured when on and struck through when off, so nobody has to open the
 * dialog to see it. Nothing for a scope without permissions.
 */
export function PermissionChips({ scope, permissions }: { scope: string; permissions: KeyPermissions | undefined }) {
  const { t } = useTranslation();
  const fields = FIELDS[scope];
  if (!fields) return null;
  return (
    <ul className="flex flex-wrap gap-1" aria-label={t('key_permissions.button')}>
      {fields.map((field) => {
        const on = permissions?.[field] === true;
        return (
          <li
            key={field}
            className={
              on
                ? 'badge badge-sm badge-success badge-soft'
                : 'badge badge-sm badge-ghost line-through text-base-content/50'
            }
            aria-label={`${t(`key_permissions.fields.${field}`)}: ${t(on ? 'key_permissions.on' : 'key_permissions.off')}`}
          >
            {t(`key_permissions.chips.${field}`)}
          </li>
        );
      })}
    </ul>
  );
}

/** A short line for a list of keys: what is turned off, or that nothing is. */
export function permissionSummary(
  t: (key: string, options?: Record<string, string | number>) => string,
  scope: string,
  permissions: KeyPermissions | undefined,
): string | null {
  if (!hasPermissions(scope)) return null;
  const off = FIELDS[scope].filter((field) => permissions?.[field] === false);
  if (off.length === 0) return t('key_permissions.summary_all');
  return off.map((field) => `${t(`key_permissions.fields.${field}`)}: ${t('key_permissions.off')}`).join(', ');
}

interface Props {
  keyId: string;
  keyName: string;
  scope: string;
  permissions: KeyPermissions | undefined;
  /** Called with nothing once the controller has stored the change, so the list can load again. */
  onSaved: () => void;
}

/**
 * The "Permissions" button of an API key and the dialog it opens: a checkbox
 * for each thing the key's scope lets it be allowed.
 *
 * Saving asks for the password the panel's usual way: the controller answers
 * reauth_required and the axios interceptor prompts and retries.
 */
export default function KeyPermissionsButton({ keyId, keyName, scope, permissions, onSaved }: Props) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<KeyPermissions>({});
  const [initial, setInitial] = useState<KeyPermissions>({});
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fields = FIELDS[scope];
  if (!fields) return null;

  const show = () => {
    const stored = Object.fromEntries(fields.map((field) => [field, permissions?.[field] === true]));
    setDraft(stored);
    setInitial(stored);
    setError(null);
    setOpen(true);
  };

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await axios.put(`/api/api-keys/${encodeURIComponent(keyId)}/permissions`, { permissions: draft });
      setOpen(false);
      onSaved();
    } catch (err: unknown) {
      setError(
        (err as AxiosError<{ detail?: string }>)?.response?.data?.detail || t('key_permissions.save_failed'),
      );
    } finally {
      setSaving(false);
    }
  };

  const changed = fields.some((field) => draft[field] !== initial[field]);

  return (
    <>
      <button type="button" className="btn btn-outline btn-sm" onClick={show}>
        {t('key_permissions.button')}
      </button>
      <Dialog open={open} onOpenChange={(next) => !next && !saving && setOpen(false)}>
        <DialogContent className="sm:max-w-lg overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="pr-8">{t('key_permissions.title', { name: keyName })}</DialogTitle>
            <DialogDescription>{t('key_permissions.intro')}</DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            {error && <NoticeCallout variant="error" message={error} />}
            <PermissionFields scope={scope} value={draft} onChange={setDraft} />
            <p className="text-xs text-base-content/60">{t('key_permissions.new_note')}</p>
            <p className="text-xs text-base-content/60">{t('key_permissions.mqtt_note')}</p>
          </div>
          <DialogFooter>
            <button type="button" className="btn btn-outline btn-sm max-sm:btn-lg" disabled={saving} onClick={() => setOpen(false)}>
              {t('common.cancel')}
            </button>
            <button
              type="button"
              className="btn btn-primary btn-sm max-sm:btn-lg gap-2"
              disabled={saving || !changed}
              onClick={() => void save()}
            >
              {saving && <span className="loading loading-spinner loading-xs" />}
              {t('common.save')}
            </button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

/**
 * "Import areas from Home Assistant" beside Add New in Settings → Areas.
 *
 * Shown while a Home Assistant connected over the native API, with a key that
 * may set areas, has told the controller its areas. The ones ticked are added
 * to the areas and the section is saved at once, as deleting an area saves it.
 */
import { useState } from 'react';
import { useTranslation } from '@/hooks/useTranslation';
import type { AreaEntity } from '@/types/config';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { missingHaAreas, useHaAreas, withAreas } from './helpers/haAreas';

interface HaAreasImportProps {
  /** The areas being edited. */
  value: Partial<AreaEntity>[];
  /** Saves the areas given; the section is updated by the caller. */
  onImport: (areas: Partial<AreaEntity>[]) => Promise<void>;
}

export default function HaAreasImport({ value, onImport }: HaAreasImportProps) {
  const { t } = useTranslation();
  const ha = useHaAreas();
  const [open, setOpen] = useState(false);
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const [saving, setSaving] = useState(false);

  if (!ha || ha.areas.length === 0) return null;

  const missing = new Set(missingHaAreas(ha.areas, value).map((area) => area.name));
  // Which Home Assistant an area came from matters only when more than one is connected.
  const several = new Set(ha.areas.flatMap((area) => area.clients)).size > 1;

  const show = () => {
    setTicked(new Set(missing));
    setOpen(true);
  };

  const save = async () => {
    setSaving(true);
    try {
      const names = ha.areas.map((area) => area.name).filter((name) => ticked.has(name) && missing.has(name));
      await onImport(withAreas(value, names).areas);
      setOpen(false);
    } finally {
      setSaving(false);
    }
  };

  return (
    <>
      <button type="button" className="btn btn-outline btn-sm" onClick={show}>
        {t('areas.import_button')}
      </button>
      <Dialog open={open} onOpenChange={(next) => !next && !saving && setOpen(false)}>
        <DialogContent className="sm:max-w-lg overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="pr-8">{t('areas.import_title')}</DialogTitle>
            <DialogDescription>{t('areas.import_intro')}</DialogDescription>
          </DialogHeader>
          {missing.size === 0 && <p className="text-sm text-base-content/70">{t('areas.import_nothing')}</p>}
          <ul className="space-y-2">
            {ha.areas.map((area) => {
              const here = !missing.has(area.name);
              return (
                <li key={area.name}>
                  <label className={`flex items-start gap-3 ${here ? 'opacity-60' : 'cursor-pointer'}`}>
                    <input
                      type="checkbox"
                      className="checkbox checkbox-sm mt-0.5"
                      checked={here || ticked.has(area.name)}
                      disabled={here}
                      onChange={(e) => {
                        const next = new Set(ticked);
                        if (e.target.checked) next.add(area.name);
                        else next.delete(area.name);
                        setTicked(next);
                      }}
                    />
                    <span>
                      <span className="block text-sm font-medium">
                        {area.name}
                        {here && <span className="ml-2 text-xs font-normal text-base-content/60">{t('areas.import_exists')}</span>}
                      </span>
                      {several && (
                        <span className="block text-xs text-base-content/60">
                          {t('areas.import_from', { clients: area.clients.join(', ') })}
                        </span>
                      )}
                    </span>
                  </label>
                </li>
              );
            })}
          </ul>
          <DialogFooter>
            <button type="button" className="btn btn-outline btn-sm max-sm:btn-lg" disabled={saving} onClick={() => setOpen(false)}>
              {t('common.cancel')}
            </button>
            <button
              type="button"
              className="btn btn-primary btn-sm max-sm:btn-lg gap-2"
              disabled={saving || ![...ticked].some((name) => missing.has(name))}
              onClick={() => void save()}
            >
              {saving && <span className="loading loading-spinner loading-xs" />}
              {t('areas.import_confirm')}
            </button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

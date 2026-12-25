import { clearNotApplied, reloadName, useNotApplied } from '@/api/notApplied';
import { ALL_SECTIONS } from '@/components/UISettings/constants/sectionDefinitions';
import { useTranslation } from '@/hooks/useTranslation';

/** What is saved and does not run, with the reason; stays until closed or saved well. */
export default function NotAppliedNotice() {
  const { t } = useTranslation();
  const items = useNotApplied();
  if (items.length === 0) return null;

  // As the menu names it; the two kinds of input are one screen there.
  const nameOf = (section: string) => {
    const shown = reloadName(section) === 'input' ? 'local_inputs' : section;
    // Irrigation has no menu entry of its own.
    return t(ALL_SECTIONS.find((s) => s.name === shown)?.translationKey ?? `${shown}.title`);
  };
  // The inputs' two keys get the same reason: said once.
  const lines = [...new Set(items.map((i) => `${nameOf(i.section)}: ${i.error || t('not_applied.no_answer')}`))];

  return (
    <div role="alert" className="alert alert-warning rounded-none shrink-0 items-start">
      <div className="min-w-0 max-h-40 overflow-y-auto text-left">
        <p className="font-bold">{t('not_applied.title')}</p>
        <ul className="text-sm wrap-anywhere">
          {lines.map((line) => <li key={line}>{line}</li>)}
        </ul>
      </div>
      <button type="button" className="btn btn-sm whitespace-nowrap justify-self-end ml-auto" onClick={clearNotApplied}>
        {t('common.close')}
      </button>
    </div>
  );
}

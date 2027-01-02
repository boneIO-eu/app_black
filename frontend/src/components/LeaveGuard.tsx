import { useEffect } from 'react';
import { useBlocker, useLocation } from 'react-router-dom';
import { useTranslation } from '@/hooks/useTranslation';
import { losesUnsaved } from '@/utils/unsavedChanges';
import { ConfirmDialog } from './ui/confirm-dialog';

/** Asks before unsaved settings are lost: by a link, Back, or closing and reloading the browser's tab. */
export default function LeaveGuard() {
  const { t } = useTranslation();
  const { pathname } = useLocation();
  const blocker = useBlocker(({ currentLocation, nextLocation }) => losesUnsaved(currentLocation.pathname, nextLocation.pathname));

  useEffect(() => {
    // The browser asks in its own words.
    const ask = (event: BeforeUnloadEvent) => { if (losesUnsaved(pathname, null)) event.preventDefault(); };
    window.addEventListener('beforeunload', ask);
    return () => window.removeEventListener('beforeunload', ask);
  }, [pathname]);

  return (
    <ConfirmDialog
      open={blocker.state === 'blocked'}
      title={t('settings.leave_unsaved_title')}
      description={t('settings.leave_unsaved_message')}
      confirmLabel={t('settings.leave_unsaved_confirm')}
      danger
      onConfirm={() => blocker.proceed?.()}
      onCancel={() => blocker.reset?.()}
    />
  );
}

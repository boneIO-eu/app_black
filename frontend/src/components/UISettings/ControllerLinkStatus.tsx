import type { ControllerLink } from '@/api/controllers';
import { LINK_STATES, NEEDS_PAIRING } from '@/api/controllers';
import { useTranslation } from '@/hooks/useTranslation';
import { NoticeCallout } from './ui';

/**
 * How a controller used over its API is reached: one sentence, what to do
 * about it, and since when. A link only a new pairing mends has a button for it.
 */
export default function ControllerLinkStatus({ link, onPairAgain }: {
  link: Pick<ControllerLink, 'link' | 'since' | 'address'>;
  /** Opens the pairing; without it there is no button. */
  onPairAgain?: () => void;
}) {
  const { t } = useTranslation();
  // One this panel is too old to know is shown as it is.
  const text = (LINK_STATES as readonly string[]).includes(link.link) ? t(`controller_link.${link.link}`) : link.link;
  const since = link.since && (
    <span className="text-xs text-base-content/60"> {t('controller_link.since', { since: new Date(link.since).toLocaleString() })}</span>
  );
  const elsewhere = link.address && (
    <p className="text-xs text-base-content/60">
      {t('controller_link.followed', { address: `${link.address.host}:${link.address.port}` })}
    </p>
  );
  if (link.link === 'connected' || link.link === 'connecting') {
    return (
      <div className="text-sm">
        <span className={link.link === 'connected' ? 'text-success' : 'text-base-content/75'}>{text}</span>
        {since}
        {elsewhere}
      </div>
    );
  }
  return (
    <NoticeCallout
      variant="warning"
      message={
        <>
          <p>{text}{since}</p>
          {elsewhere}
          {onPairAgain && NEEDS_PAIRING.includes(link.link) && (
            <button type="button" className="btn btn-outline btn-sm mt-2" onClick={onPairAgain}>
              {t('controller_link.pair_again_button')}
            </button>
          )}
        </>
      }
    />
  );
}

import { useContext, useState } from 'react';
import { Link } from 'react-router-dom';
import { FaExclamationTriangle } from 'react-icons/fa';
import { WebSocketContext } from '@/contexts/WebSocketContext';
import { useAuth } from '@/hooks/useAuth';
import { useTranslation } from '@/hooks/useTranslation';
import type { ControllerAlarm } from '@/hooks/useWebSocket';
import { alarmWords } from '@/utils/controllerAlarms';

const TOGGLED = 'controllerAlarmsToggled';
const SMALL_SCREEN = '(max-width: 639px), (max-height: 499px)';
/** One rise of one alarm: the same alarm rising again is a new one. */
const riseOf = (alarm: ControllerAlarm) => `${alarm.id}@${alarm.raised_at}`;

type Told = { rise: string } & NonNullable<ReturnType<typeof alarmWords>>;

/** The supply is too low or the controller overheats: said on every page for as long as it is so. */
export default function ControllerAlarmBanner() {
  const { t } = useTranslation();
  const { alarms } = useContext(WebSocketContext);
  const told = alarms.flatMap((alarm) => {
    const words = alarmWords(alarm.id, alarm.value, alarm.threshold, t);
    return words ? [{ rise: riseOf(alarm), ...words }] : [];
  });
  return told.length > 0 ? <Banner told={told} /> : null;
}

/**
 * Stays in view under the navigation while the page scrolls: a line for each
 * alarm, and what to do about it.
 *
 * It folds to those lines and does not close: on a small screen it is folded
 * to begin with, elsewhere it is not. What the person chose is kept for the
 * browser tab, since the layout is mounted anew with some pages, and only for
 * the alarms that stood then: one that rises later starts as any other.
 */
function Banner({ told }: { told: Told[] }) {
  const { t } = useTranslation();
  const { isAdmin, isAuthRequired } = useAuth();
  const [isSmall] = useState(() => window.matchMedia(SMALL_SCREEN).matches);
  const [toggled, setToggled] = useState<string[]>(() => JSON.parse(sessionStorage.getItem(TOGGLED) ?? '[]'));

  const isToggled = told.every(({ rise }) => toggled.includes(rise));
  const isFolded = isToggled !== isSmall;
  const toggle = () => {
    const next = isToggled ? [] : told.map(({ rise }) => rise);
    sessionStorage.setItem(TOGGLED, JSON.stringify(next));
    setToggled(next);
  };

  return (
    // Below the one navigation bar, or from xl the two; a pixel under their edge.
    <div role="alert" className="sticky top-16 xl:top-25 z-20 shrink-0 bg-error px-4 py-1.5 text-error-content text-sm">
      <div className="flex items-center gap-3">
        <FaExclamationTriangle className="h-4 w-4 shrink-0 max-sm:hidden" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          {told.map(({ rise, title, value }) => (
            <p key={rise} className="flex gap-1">
              <strong className="truncate">{title}:</strong>
              {/* A new value is no new alarm: a screen reader would read it all again. */}
              <span aria-live="off" className="shrink-0">{value}</span>
            </p>
          ))}
        </div>
        <button type="button" className="btn btn-outline btn-sm shrink-0" aria-expanded={!isFolded} onClick={toggle}>
          {isFolded ? t('controller_alarm.unfold') : t('controller_alarm.fold')}
        </button>
      </div>
      {!isFolded && (
        <div className="flex flex-col items-start gap-2 pt-1 sm:flex-row sm:pl-7">
          <div className="min-w-0 flex-1 space-y-1">
            {told.map(({ rise, text }) => <p key={rise}>{text}</p>)}
          </div>
          {/* Settings open for an administrator, or for everyone when no account is needed. */}
          {(isAdmin || !isAuthRequired) && (
            <Link to="/settings/hardware_errors" className="btn btn-outline btn-sm shrink-0">
              {t('controller_alarm.details')}
            </Link>
          )}
        </div>
      )}
    </div>
  );
}

import { useContext, useState } from 'react';
import { Link } from 'react-router-dom';
import { FaExclamationTriangle } from 'react-icons/fa';
import { WebSocketContext } from '@/contexts/WebSocketContext';
import { useAuth } from '@/hooks/useAuth';
import { useTranslation } from '@/hooks/useTranslation';
import type { ControllerAlarm } from '@/hooks/useWebSocket';
import { alarmWords } from '@/utils/controllerAlarms';

const FOLDED = 'controllerAlarmsFolded';
/** One rise of one alarm: the same alarm rising again is a new one. */
const riseOf = (alarm: ControllerAlarm) => `${alarm.id}@${alarm.raised_at}`;

/**
 * The supply is too low or the controller overheats: said on every page for
 * as long as it is so.
 *
 * It folds to its title and does not close. What was folded is kept for the
 * browser tab, since the layout is mounted anew with some pages, and only for
 * the alarms that stood then: one that rises later unfolds it.
 */
export default function ControllerAlarmBanner() {
  const { t } = useTranslation();
  const { isAdmin, isAuthRequired } = useAuth();
  const { alarms } = useContext(WebSocketContext);
  const [folded, setFolded] = useState<string[]>(() => JSON.parse(sessionStorage.getItem(FOLDED) ?? '[]'));

  if (alarms.length === 0) return null;

  const isFolded = alarms.every((alarm) => folded.includes(riseOf(alarm)));
  const toggle = () => {
    const next = isFolded ? [] : alarms.map(riseOf);
    sessionStorage.setItem(FOLDED, JSON.stringify(next));
    setFolded(next);
  };

  return (
    <div role="alert" className="alert alert-error rounded-none shrink-0 items-start py-2 px-4 text-sm">
      <FaExclamationTriangle className="h-4 w-4 shrink-0 mt-0.5" aria-hidden="true" />
      <div className="min-w-0 text-left space-y-1">
        {alarms.map((alarm) => {
          const { title, value, text } = alarmWords(alarm.id, alarm.value, alarm.threshold, t);
          return (
            <div key={alarm.id}>
              <p>
                <strong>{title}:</strong>{' '}
                {/* A new value is no new alarm: a screen reader would read it all again. */}
                <span aria-live="off" className="whitespace-nowrap">{value}</span>
              </p>
              {!isFolded && <p>{text}</p>}
            </div>
          );
        })}
      </div>
      <div className="flex flex-col sm:flex-row justify-end gap-2 ml-auto">
        {/* Settings open for an administrator, or for everyone when no account is needed. */}
        {!isFolded && (isAdmin || !isAuthRequired) && (
          <Link to="/settings/hardware_errors" className="btn btn-outline btn-sm">{t('controller_alarm.details')}</Link>
        )}
        <button type="button" className="btn btn-outline btn-sm" aria-expanded={!isFolded} onClick={toggle}>
          {isFolded ? t('controller_alarm.unfold') : t('controller_alarm.fold')}
        </button>
      </div>
    </div>
  );
}

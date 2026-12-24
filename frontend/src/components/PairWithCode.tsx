import { useEffect, useRef, useState } from 'react';
import axios from '@/api/axios';
import { apiErrorMessage } from '@/api/errorMessage';
import { useTranslation } from '@/hooks/useTranslation';
import { copyToClipboard } from '@/utils/clipboard';
import { NoticeCallout } from './UISettings/ui';

/** A pairing code as POST /api/native/pairing-code gave it, and when the controller stops taking it. */
interface IssuedCode {
  code: string;
  expiresAt: number;
}

/** How long the controller takes a code, as docs/NATIVE_API.md says. */
const CODE_LIFETIME_MS = 10 * 60 * 1000;

/** Seconds as m:ss. */
function clock(seconds: number): string {
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}

/** What is said around the code: who it is for differs, the rest does not. */
const WORDS = {
  integration: { button: 'home_assistant.pair_button', help: 'home_assistant.pair_help' },
  controller: { button: 'paired_controllers.show_code', help: 'paired_controllers.code_help' },
};

/**
 * Asks the controller for a pairing code and shows it large with the time it
 * has left. ``scope`` is the kind of key the code makes: Home Assistant's or
 * another controller's. The code is kept in this component's state alone.
 */
export default function PairWithCode({ scope, onPaired }: {
  scope: keyof typeof WORDS;
  onPaired: (name: string, keyId: string) => void;
}) {
  const { t } = useTranslation();
  const [issued, setIssued] = useState<IssuedCode | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (issued === null) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [issued]);

  // While a code is shown, look for the key it makes: one of its kind
  // made after the code was (by the controller's clock: its expiry minus the
  // code's lifetime). Seen, the code is gone and the page says who paired.
  // In a ref: a callback that changes with every render would restart the timer before it ever fires.
  const notify = useRef(onPaired);
  useEffect(() => {
    notify.current = onPaired;
  });
  const shown = issued !== null && issued.expiresAt > now ? issued : null;
  useEffect(() => {
    if (shown === null) return;
    const since = shown.expiresAt - CODE_LIFETIME_MS;
    const timer = window.setInterval(async () => {
      try {
        const { data } = await axios.get('/api/api-keys');
        const made = ((data?.keys ?? []) as { id: string; name: string; scope: string; created_at: string }[]).find(
          (key) => key.scope === scope && Date.parse(key.created_at) >= since - 1000,
        );
        if (made) {
          setIssued(null);
          notify.current(made.name, made.id);
        }
      } catch {
        // Asked again in three seconds.
      }
    }, 3000);
    return () => window.clearInterval(timer);
  }, [shown, scope]);

  const issue = async () => {
    setBusy(true);
    setError(null);
    setCopied(false);
    try {
      const { data } = await axios.post('/api/native/pairing-code', ...(scope === 'integration' ? [] : [{ scope }]));
      const expiresAt = Date.parse(String(data?.expires_at));
      if (typeof data?.code !== 'string' || Number.isNaN(expiresAt)) throw new Error(t('home_assistant.pairing_unreadable'));
      setNow(Date.now());
      setIssued({ code: data.code, expiresAt });
    } catch (err) {
      setError(apiErrorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const left = issued === null ? 0 : Math.max(0, Math.ceil((issued.expiresAt - now) / 1000));
  const live = issued !== null && left > 0;

  return (
    <div className="space-y-3">
      {error && <NoticeCallout variant="error" message={error} />}
      {live ? (
        <div className="stg-inset p-4 text-center space-y-2 overflow-x-auto">
          <div className="text-xs font-medium text-base-content/60">{t('home_assistant.pair_code_label')}</div>
          {/* Never wrapped: a group cut in two is misread. A narrow screen scrolls it. */}
          <p className="font-mono text-xl sm:text-3xl font-semibold tracking-wider whitespace-nowrap select-all text-base-content">
            {issued.code}
          </p>
          <div className="flex flex-wrap items-center justify-center gap-2">
            <button type="button" className="btn btn-sm" onClick={async () => setCopied(await copyToClipboard(issued.code))}>
              {copied ? t('api_keys.copied') : t('api_keys.copy')}
            </button>
            <span className="text-xs text-base-content/60">{t('home_assistant.pair_expires', { time: clock(left) })}</span>
          </div>
        </div>
      ) : (
        issued !== null && <NoticeCallout variant="warning" message={t('home_assistant.pair_expired')} />
      )}
      <p className="text-sm">{t(WORDS[scope].help)}</p>
      <button type="button" className="btn btn-primary btn-sm" disabled={busy} onClick={() => void issue()}>
        {issued === null ? t(WORDS[scope].button) : t('home_assistant.pair_new')}
      </button>
    </div>
  );
}

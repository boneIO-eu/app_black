import { useCallback, useEffect, useRef, useState } from 'react';
import { FaQuestion } from 'react-icons/fa';
import { useTranslation } from '@/hooks/useTranslation';
import { DOCS_ORIGIN, hasHelp, helpUrl } from './helpUrl';

const OPEN_KEY = 'boneio.docs.open';
const WIDTH_KEY = 'boneio.docs.width';
const DEFAULT_WIDTH = 440;
const MIN_WIDTH = 320;
const MAX_WIDTH = 720;
/** Beside the content from here up; an overlay drawer below. */
const DOCKED_QUERY = '(min-width: 1280px)';
/** Below this there is no dock, only a link to the page. */
const PHONE_QUERY = '(max-width: 767px)';
const READY_TIMEOUT_MS = 6000;

function useMedia(query: string): boolean {
  const [matches, setMatches] = useState(() => window.matchMedia(query).matches);
  useEffect(() => {
    const mql = window.matchMedia(query);
    const update = () => setMatches(mql.matches);
    update();
    mql.addEventListener('change', update);
    return () => mql.removeEventListener('change', update);
  }, [query]);
  return matches;
}

function readWidth(): number {
  const saved = Number(localStorage.getItem(WIDTH_KEY));
  return saved >= MIN_WIDTH && saved <= MAX_WIDTH ? saved : DEFAULT_WIDTH;
}

/** Open state and width of the dock; both survive reloads and section changes. */
export function useDocsDock() {
  const [open, setOpen] = useState(() => localStorage.getItem(OPEN_KEY) === '1');
  const toggle = useCallback(() => {
    setOpen((v) => {
      localStorage.setItem(OPEN_KEY, v ? '0' : '1');
      return !v;
    });
  }, []);
  const close = useCallback(() => {
    localStorage.setItem(OPEN_KEY, '0');
    setOpen(false);
  }, []);
  return { open, toggle, close };
}

/** "How it works" button for the section header; renders nothing without an entry. */
export function DocsHelpButton({
  section,
  open,
  onToggle,
}: {
  section: string;
  open: boolean;
  onToggle: () => void;
}) {
  const { t, language } = useTranslation();
  const phone = useMedia(PHONE_QUERY);
  if (!hasHelp(section)) return null;
  const label = t('docs_dock.button');
  const cls = 'btn btn-outline btn-sm gap-2';
  if (phone) {
    return (
      <a
        className={cls}
        href={helpUrl(section, language) ?? undefined}
        target="_blank"
        rel="noopener noreferrer"
      >
        <FaQuestion aria-hidden="true" />
        {label}
      </a>
    );
  }
  return (
    <button type="button" className={cls} aria-expanded={open} onClick={onToggle}>
      <FaQuestion aria-hidden="true" />
      {label}
    </button>
  );
}

/**
 * Documentation from boneio.eu next to the settings. The frame exists only
 * while the dock is open, so a panel nobody asked for help in never contacts
 * the site. The page can only tell us it loaded (see the ready message); no
 * other message from it is read.
 */
export function DocsDock({
  section,
  open,
  onClose,
}: {
  section: string;
  open: boolean;
  onClose: () => void;
}) {
  const { t, language } = useTranslation();
  const docked = useMedia(DOCKED_QUERY);
  const phone = useMedia(PHONE_QUERY);
  const [width, setWidth] = useState(readWidth);
  const [dragging, setDragging] = useState(false);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const dragStart = useRef({ x: 0, width: 0 });

  const src = helpUrl(section, language, { embed: true });
  const tabUrl = helpUrl(section, language);
  const active = open && !phone;

  // A frame gives no load-error event, so "never said ready" is the offline signal.
  useEffect(() => {
    if (!active || !src) return;
    setFailed(false);
    const timer = window.setTimeout(() => setFailed(true), READY_TIMEOUT_MS);
    const onMessage = (event: MessageEvent) => {
      if (event.origin === DOCS_ORIGIN && event.data?.type === 'boneio-docs-ready') {
        window.clearTimeout(timer);
        // A slow link answers after the wait: the page is there after all.
        setFailed(false);
      }
    };
    window.addEventListener('message', onMessage);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener('message', onMessage);
    };
  }, [active, src, attempt]);

  useEffect(() => {
    if (!active || docked) return;
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [active, docked, onClose]);

  if (!active) return null;

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    e.currentTarget.setPointerCapture(e.pointerId);
    dragStart.current = { x: e.clientX, width };
    setDragging(true);
  };
  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragging) return;
    const next = dragStart.current.width + dragStart.current.x - e.clientX;
    setWidth(Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, next)));
  };
  const onPointerUp = () => {
    setDragging(false);
    localStorage.setItem(WIDTH_KEY, String(width));
  };

  return (
    <aside
      role="complementary"
      aria-label={t('docs_dock.title')}
      style={{ width }}
      className={
        docked
          ? 'relative shrink-0 flex flex-col border-l border-base-300 bg-base-100'
          : 'fixed inset-y-0 right-0 z-40 max-w-full flex flex-col border-l border-base-300 bg-base-100 shadow-xl'
      }
      onKeyDown={(e) => e.key === 'Escape' && onClose()}
    >
      <div
        className="absolute inset-y-0 -left-1 w-2 cursor-col-resize z-10 hover:bg-primary/20"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
      />
      <div className="flex items-center gap-2 px-3 py-2 border-b border-base-300">
        <h2 className="font-semibold flex-1 truncate">{t('docs_dock.title')}</h2>
        {tabUrl && (
          <a className="btn btn-outline btn-sm" href={tabUrl} target="_blank" rel="noopener noreferrer">
            {t('docs_dock.open_in_tab')}
          </a>
        )}
        <button
          type="button"
          className="btn btn-outline btn-sm btn-square"
          onClick={onClose}
          aria-label={t('docs_dock.close')}
        >
          ×
        </button>
      </div>
      <div className="relative flex-1 min-h-0">
        {!src ? (
          <p className="p-4 text-sm text-base-content/70">{t('docs_dock.no_page')}</p>
        ) : (
          <>
            {failed && (
              <div className="p-4 text-sm flex flex-col items-start gap-3">
                <p>{t('docs_dock.offline')}</p>
                <a className="link break-all" href={tabUrl ?? undefined} target="_blank" rel="noopener noreferrer">
                  {tabUrl}
                </a>
                <button type="button" className="btn btn-outline btn-sm" onClick={() => setAttempt((n) => n + 1)}>
                  {t('docs_dock.retry')}
                </button>
              </div>
            )}
            {/* Kept while the fallback shows, so a page that loads late still appears;
                not lazy, or the hidden frame would never load. */}
            <iframe
              key={`${src}#${attempt}`}
              src={src}
              title={t('docs_dock.title')}
              className={failed ? 'hidden' : 'w-full h-full border-0'}
              referrerPolicy="no-referrer"
              sandbox="allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox"
            />
          </>
        )}
        {/* The frame would swallow the pointer events of a drag in progress. */}
        {dragging && <div className="absolute inset-0" />}
      </div>
    </aside>
  );
}

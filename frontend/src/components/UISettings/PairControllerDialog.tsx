/**
 * "Add a boneIO Black controller": which one, found on the network or typed
 * by its address, and the pairing code its own panel shows. One whose key is
 * stored already needs no code. Also pairs again with one configured already.
 *
 * It cannot be closed while a request is under way, the question for the
 * password over it included, so a code typed is never lost to it.
 */
import { useCallback, useEffect, useRef, useState, type FormEvent, type RefObject } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  DEFAULT_PORT,
  PAIR_ERRORS,
  codeProblem,
  pairController,
  readPairFailure,
  sameSerial,
  scanControllers,
  takeWrittenController,
  type FoundController,
  type PairFailure,
  type PairRequest,
  type PairedController,
} from '@/api/controllers';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { NumericInput } from '@/components/ui/NumericInput';
import { useTranslation } from '@/hooks/useTranslation';
import { NoticeCallout } from './ui';

/** What the dialog opens filled in with. */
export interface PairTarget {
  host?: string;
  port?: number;
  name?: string;
  /** The configured device being paired again. */
  again?: { serial: string; name: string };
}

/** What a pairing came to: a device added, the same one with a new key, or another in the place of the one paired again. */
type Outcome = PairedController & { how: 'added' | 'repaired' | 'replaced' };

type Translate = ReturnType<typeof useTranslation>['t'];

/** Failures of this panel's own, beside those the controller names. */
const TEXTS: readonly string[] = [...PAIR_ERRORS, 'ha_code', 'no_answer'];

/** Why it failed and what to do about it, in the panel's language when it knows the reason. */
function failureText(failure: PairFailure, t: Translate): string {
  if (!TEXTS.includes(failure.code)) return failure.detail || t('pair_controller.errors.no_answer');
  return t(`pair_controller.errors.${failure.code}`, {
    minutes: Math.max(1, Math.ceil((failure.retryAfter ?? 60) / 60)),
    id: failure.id ?? '',
    address: failure.host ? `${failure.host}:${failure.port ?? DEFAULT_PORT}` : '',
  });
}

/** Why a found controller cannot be picked, or null when it can. */
function obstacle(found: FoundController, t: Translate): string | null {
  if (found.configured) return t('pair_controller.found_configured');
  if (found.over_mqtt) return t('pair_controller.found_over_mqtt', { id: found.over_mqtt });
  if (found.paired) return null;
  if (!found.api) return t('pair_controller.found_api_off');
  return found.https ? null : t('pair_controller.found_no_https');
}

interface Props {
  target: PairTarget;
  onClose: () => void;
  /** Its device is configured and starting to connect. */
  onPaired: (paired: PairedController) => void;
}

export default function PairControllerDialog({ open, ...props }: Props & { open: boolean }) {
  const [busy, setBusy] = useState(false);
  const codeField = useRef<HTMLInputElement>(null);
  return (
    <Dialog open={open} onOpenChange={(next) => !next && !busy && props.onClose()}>
      {/* With the address known the code is next. Not by autoFocus: the dialog then could not give the focus back. */}
      <DialogContent className="sm:max-w-lg overflow-y-auto" initialFocus={() => (props.target.host ? codeField.current : true)}>
        {/* Mounted only while open: each time starts afresh, and the code goes with it. */}
        <Pairing {...props} busy={busy} setBusy={setBusy} codeField={codeField} />
      </DialogContent>
    </Dialog>
  );
}

function Pairing({ target, onClose, onPaired, busy, setBusy, codeField }: Props & {
  busy: boolean;
  setBusy: (busy: boolean) => void;
  codeField: RefObject<HTMLInputElement | null>;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [host, setHost] = useState(target.host ?? '');
  const [port, setPort] = useState<number | ''>(target.port ?? DEFAULT_PORT);
  const [code, setCode] = useState('');
  const [name, setName] = useState(target.name ?? '');
  const [failure, setFailure] = useState<PairFailure | null>(null);
  const [done, setDone] = useState<Outcome | null>(null);
  // Without an address the search is what the dialog starts with.
  const [scanning, setScanning] = useState(!target.host);
  const [found, setFound] = useState<FoundController[] | 'failed' | null>(null);

  // Sets state only after its request answers.
  const search = useCallback(
    () => scanControllers().then(setFound, () => setFound('failed')).finally(() => setScanning(false)),
    [],
  );
  useEffect(() => {
    if (!target.host) void search();
  }, [target.host, search]);

  // One paired again may have moved since: looked for beside, and nothing waits for it.
  const [moved, setMoved] = useState<{ host: string; port: number } | null>(null);
  const isMoved = moved !== null && (host.trim() !== moved.host || (port || DEFAULT_PORT) !== moved.port);
  const takeMovedAddress = () => {
    setHost(moved!.host);
    setPort(moved!.port);
    setFailure(null);
    codeField.current?.focus();
  };
  // Not to be changed under the person's hands: an address typed, or one a request goes to.
  const addressIsTheirs = useRef(false);
  addressIsTheirs.current ||= busy || host !== (target.host ?? '') || port !== (target.port ?? DEFAULT_PORT);
  const lookFor = target.again?.serial;
  useEffect(() => {
    if (!lookFor) return;
    let gone = false;
    scanControllers().then((all) => {
      const one = all.find((each) => sameSerial(each.serial, lookFor));
      if (gone || !one?.https) return;
      const known = (one.addresses ?? [one]).some((at) => at.host === target.host && at.port === (target.port ?? DEFAULT_PORT));
      if (known) return;
      setMoved({ host: one.host, port: one.port });
      // A name is kept: its certificate may be for that name.
      if (addressIsTheirs.current || !/^[\d.]*$/.test(target.host ?? '')) return;
      setHost(one.host);
      setPort(one.port);
    }, () => undefined);
    return () => {
      gone = true;
    };
  }, [lookFor, target.host, target.port]);

  const send = async (request: PairRequest) => {
    setBusy(true);
    setFailure(null);
    try {
      const paired = await pairController(request);
      setCode('');
      // By the serial: an entry written by a try that failed after it is found there by the next one, and is new all the same.
      const again = target.again ? sameSerial(paired.serial, target.again.serial) : paired.repaired && 'code' in request;
      setDone({ ...paired, how: again ? 'repaired' : target.again ? 'replaced' : 'added' });
      onPaired(paired);
    } catch (err) {
      const refused = readPairFailure(err);
      // The one address the key is good at: typed back, so trying again is enough.
      if (refused.code === 'other_address' && refused.host) {
        setHost(refused.host);
        setPort(refused.port ?? DEFAULT_PORT);
      }
      // Its key is stored still, whatever stopped it this time: no code brings it further.
      if ('serial' in request && refused.code !== 'not_paired') refused.serial ??= request.serial;
      if (refused.code === 'not_applied' && refused.serial) void takeWrittenController(refused.serial);
      setFailure(refused);
    } finally {
      setBusy(false);
    }
  };

  const named = name.trim() ? { name: name.trim() } : {};
  // Its key is stored: what is left needs neither the address nor the code.
  const finish = failure?.serial && failure.code !== 'configured_over_mqtt' ? failure.serial : null;
  const submitButton = useRef<HTMLButtonElement>(null);
  // The fields are off while a request is under way; what is wrong then is mostly the code.
  useEffect(() => {
    if (failure && !busy) (finish ? submitButton : codeField).current?.focus();
  }, [failure, busy, finish, codeField]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (finish) {
      void send({ serial: finish, ...named });
      return;
    }
    const problem = codeProblem(code);
    if (problem) {
      setFailure({ code: problem, detail: '', keyKept: false });
      return;
    }
    void send({ host: host.trim(), port: port || DEFAULT_PORT, code: code.trim(), ...named });
  };

  /** What is typed anew has not failed yet. */
  const typed = (set: (value: string) => void) => (e: { target: { value: string } }) => {
    set(e.target.value);
    setFailure(null);
  };

  const pick = (one: FoundController) => {
    setHost(one.host);
    setPort(one.port);
    setFailure(null);
    codeField.current?.focus();
  };

  const addTo = (section: 'remote_outputs' | 'remote_inputs') => {
    onClose();
    navigate(`/settings/${section}?add=${encodeURIComponent(done!.id)}`);
  };

  const label = 'mb-1.5 block text-[13px] font-medium text-base-content/85';
  const hint = 'mt-1.5 text-xs text-base-content/60 leading-relaxed';

  return (
    <>
      <DialogHeader>
        <DialogTitle className="pr-8">
          {target.again ? t('pair_controller.again_title', { name: target.again.name }) : t('pair_controller.title')}
        </DialogTitle>
        <DialogDescription>{t(target.again ? 'pair_controller.again_intro' : 'pair_controller.intro')}</DialogDescription>
      </DialogHeader>

      {done ? (
        <>
          <div role="status">
            <NoticeCallout
              variant={done.how === 'replaced' ? 'warning' : 'success'}
              message={
                <>
                  <p>{t(done.how === 'repaired' ? 'pair_controller.repaired' : 'pair_controller.added', { name: done.name || done.id })}</p>
                  {done.how === 'added' && <p>{t('pair_controller.next')}</p>}
                  {done.how === 'repaired' && <p>{t('pair_controller.old_key')}</p>}
                  {done.how === 'replaced' && <p>{t('pair_controller.replaced', { old: target.again!.name })}</p>}
                </>
              }
            />
          </div>
          <DialogFooter>
            <button type="button" className="btn btn-outline btn-sm max-sm:btn-lg" autoFocus onClick={() => addTo('remote_outputs')}>
              {t('remote_screen.add_output')}
            </button>
            <button type="button" className="btn btn-outline btn-sm max-sm:btn-lg" onClick={() => addTo('remote_inputs')}>
              {t('remote_screen.add_input')}
            </button>
            <button type="button" className="btn btn-primary btn-sm max-sm:btn-lg" onClick={onClose}>
              {t('pair_controller.done')}
            </button>
          </DialogFooter>
        </>
      ) : (
        <form onSubmit={submit} className="space-y-4">
          {!target.again && (
            <section className="space-y-2" aria-label={t('pair_controller.found_title')}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h4 className="text-[13px] font-medium text-base-content/85">{t('pair_controller.found_title')}</h4>
                <button
                  type="button"
                  className="btn btn-outline btn-sm"
                  disabled={scanning || busy}
                  onClick={() => {
                    setScanning(true);
                    void search();
                  }}
                >
                  {t(found === null && !scanning ? 'pair_controller.search' : 'pair_controller.search_again')}
                </button>
              </div>
              <div aria-live="polite">
                {scanning ? (
                  <p className="flex items-center gap-2 py-2 text-sm text-base-content/60">
                    <span className="loading loading-spinner loading-sm" />
                    {t('pair_controller.searching')}
                  </p>
                ) : found === 'failed' ? (
                  <NoticeCallout variant="warning" message={t('pair_controller.search_failed')} />
                ) : found?.length === 0 ? (
                  <NoticeCallout variant="neutral" message={t('pair_controller.none_found')} />
                ) : (
                  found && (
                    <ul className="stg-inset divide-y divide-base-content/10">
                      {found.map((one) => {
                        const why = obstacle(one, t);
                        return (
                          <li key={one.serial} className="flex items-center gap-3 px-3 py-2.5">
                            <div className="min-w-0 flex-1">
                              <span className="block text-sm font-medium truncate">{one.name}</span>
                              <span className="block text-xs text-base-content/60 break-words">
                                {[one.serial, ...(one.addresses ?? [one]).map((a) => a.host)].join(' · ')}
                              </span>
                              {(why || one.paired) && (
                                <span className="block text-xs text-base-content/75">{why ?? t('pair_controller.found_paired')}</span>
                              )}
                            </div>
                            {why === null && (
                              <button
                                type="button"
                                className="btn btn-outline btn-sm shrink-0"
                                disabled={busy}
                                aria-label={`${t(one.paired ? 'pair_controller.add' : 'pair_controller.pick')}: ${one.name}`}
                                onClick={() => (one.paired ? void send({ serial: one.serial, ...named }) : pick(one))}
                              >
                                {t(one.paired ? 'pair_controller.add' : 'pair_controller.pick')}
                              </button>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  )
                )}
              </div>
            </section>
          )}

          <div className="grid grid-cols-[minmax(0,1fr)_6rem] gap-3">
            <div>
              <label htmlFor="pair-host" className={label}>{t('pair_controller.host')}</label>
              <input
                id="pair-host"
                type="text"
                className="input input-bordered w-full"
                placeholder="192.168.1.50"
                autoCapitalize="none"
                autoCorrect="off"
                spellCheck={false}
                required
                disabled={busy || !!finish}
                value={host}
                onChange={typed(setHost)}
              />
            </div>
            <div>
              <label htmlFor="pair-port" className={label}>{t('pair_controller.port')}</label>
              <NumericInput
                id="pair-port"
                min={1}
                max={65535}
                disabled={busy || !!finish}
                placeholder={String(DEFAULT_PORT)}
                value={port}
                onChange={(value) => {
                  setPort(value);
                  setFailure(null);
                }}
              />
            </div>
          </div>

          <div aria-live="polite" className={moved ? undefined : 'sr-only'}>
            {moved && (
              <p className="flex flex-wrap items-center gap-2 text-xs text-base-content/75">
                <span>{t('pair_controller.moved', { address: `${moved.host}:${moved.port}` })}</span>
                {isMoved && (
                  <button type="button" className="btn btn-outline btn-sm" disabled={busy || !!finish} onClick={takeMovedAddress}>
                    {t('pair_controller.use_address')}
                  </button>
                )}
              </p>
            )}
          </div>

          <div>
            <label htmlFor="pair-code" className={label}>{t('pair_controller.code')}</label>
            <input
              id="pair-code"
              ref={codeField}
              type="text"
              className="input input-bordered w-full font-mono"
              placeholder="BB-"
              autoComplete="off"
              autoCapitalize="none"
              autoCorrect="off"
              spellCheck={false}
              required
              disabled={busy || !!finish}
              aria-describedby="pair-code-hint"
              value={code}
              onChange={typed(setCode)}
            />
            <p id="pair-code-hint" className={hint}>{t('pair_controller.code_hint')}</p>
          </div>

          <div role="alert">
            {failure && (
              <NoticeCallout
                variant="error"
                message={
                  <>
                    <p>{failureText(failure, t)}</p>
                    {/* What went wrong on this controller, for whoever has to look into it; the other texts say it all. */}
                    {['not_saved', 'not_applied'].includes(failure.code) && failure.detail && (
                      <p className="mt-1 text-xs break-words">{failure.detail}</p>
                    )}
                    {failure.keyKept && <p className="mt-1">{t('pair_controller.key_kept')}</p>}
                  </>
                }
              />
            )}
          </div>

          {!target.again && (
            <div>
              <label htmlFor="pair-name" className={label}>{t('pair_controller.name')}</label>
              <input
                id="pair-name"
                type="text"
                className="input input-bordered w-full"
                maxLength={64}
                disabled={busy}
                aria-describedby="pair-name-hint"
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
              <p id="pair-name-hint" className={hint}>{t('pair_controller.name_hint')}</p>
            </div>
          )}

          <DialogFooter>
            <button type="button" className="btn btn-outline btn-sm max-sm:btn-lg" disabled={busy} onClick={onClose}>
              {t('common.cancel')}
            </button>
            <button
              ref={submitButton}
              type="submit"
              className="btn btn-primary btn-sm max-sm:btn-lg gap-2"
              // Sent again it would be refused again, until that entry is gone.
              disabled={busy || failure?.code === 'configured_over_mqtt'}
            >
              {busy && <span className="loading loading-spinner loading-xs" />}
              {t(finish ? 'pair_controller.finish' : failure?.keyKept ? 'pair_controller.retry' : 'pair_controller.pair')}
            </button>
          </DialogFooter>
        </form>
      )}
    </>
  );
}

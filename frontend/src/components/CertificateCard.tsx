import { useCallback, useEffect, useRef, useState } from 'react';
import { FaLock } from 'react-icons/fa';
import axios from '../api/axios';
import { apiErrorMessage } from '../api/errorMessage';
import { useTranslation } from '../hooks/useTranslation';
import { useConfirm } from '@/components/ui/confirm-dialog';
import { SettingsCard, FormField, FormActions } from './UISettings/ui';

interface CertificateDetails {
  subject: string;
  issuer: string;
  not_after: string;
  days_left: number;
  names: string[];
  uncovered: string[];
}

interface CertificateState {
  custom: boolean;
  certificate: CertificateDetails | null;
  reached_by: string[];
  /** The address to hand people: a name, which survives a new DHCP lease. */
  preferred_url: string;
  /** What Home Assistant shows on this device's page. */
  home_assistant_url: string;
  /** Whether the panel's own port still answers on the local network. */
  exposed_on_lan: boolean;
  root_ca_available: boolean;
}

/**
 * Accept only a payload that actually looks like a certificate state.
 *
 * The dev server answers an unknown /api path with index.html at status 200,
 * so a panel talking to a device that predates this endpoint gets HTML where
 * it expected JSON — `reached_by` arrives undefined, `.join` throws during
 * render, and the whole Security page goes blank. FrameAncestorsCard learned
 * this first; the same guard belongs here.
 */
function normalize(raw: unknown): CertificateState | null {
  if (!raw || typeof raw !== 'object') return null;
  const data = raw as Partial<CertificateState>;
  if (typeof data.custom !== 'boolean') return null;
  return {
    custom: data.custom,
    certificate: normalizeDetails(data.certificate),
    reached_by: Array.isArray(data.reached_by) ? data.reached_by : [],
    preferred_url: typeof data.preferred_url === 'string' ? data.preferred_url : '',
    home_assistant_url:
      typeof data.home_assistant_url === 'string' ? data.home_assistant_url : '',
    exposed_on_lan: data.exposed_on_lan !== false,
    root_ca_available: Boolean(data.root_ca_available),
  };
}

function normalizeDetails(raw: unknown): CertificateDetails | null {
  if (!raw || typeof raw !== 'object') return null;
  const data = raw as Partial<CertificateDetails>;
  return {
    subject: String(data.subject ?? ''),
    issuer: String(data.issuer ?? ''),
    not_after: String(data.not_after ?? ''),
    days_left: Number(data.days_left ?? 0),
    names: Array.isArray(data.names) ? data.names : [],
    uncovered: Array.isArray(data.uncovered) ? data.uncovered : [],
  };
}

/**
 * The certificate this device serves, and how to replace it.
 *
 * Three routes to a panel a browser accepts, in the order they cost the
 * operator anything: cloud registration (elsewhere on this page), trusting
 * this device's own authority, or uploading a certificate of their own. The
 * device never talks to an ACME server itself — doing that from behind a
 * router would mean making the controller reachable from the internet, which
 * is a far larger hole than the warning it would close.
 */
export default function CertificateCard() {
  const { t } = useTranslation();
  const [ask, confirmDialog] = useConfirm();
  const [state, setState] = useState<CertificateState | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const certInput = useRef<HTMLInputElement>(null);
  const keyInput = useRef<HTMLInputElement>(null);

  const load = useCallback(async () => {
    try {
      const { data } = await axios.get('/api/security/certificate');
      setState(normalize(data));
    } catch {
      setState(null);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const detail = apiErrorMessage;

  const upload = async () => {
    const cert = certInput.current?.files?.[0];
    const key = keyInput.current?.files?.[0];
    if (!cert || !key) return;

    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const body = new FormData();
      body.append('certificate', cert);
      body.append('key', key);
      const { data } = await axios.post('/api/security/certificate', body);
      // Said out loud rather than left to be discovered in a browser: a
      // certificate that does not cover the address people type leaves exactly
      // the warning it was meant to remove.
      const uncovered: string[] = data?.certificate?.uncovered ?? [];
      setNotice(
        uncovered.length
          ? t('security.cert.installed_uncovered', { names: uncovered.join(', ') })
          : t('security.cert.installed'),
      );
      if (certInput.current) certInput.current.value = '';
      if (keyInput.current) keyInput.current.value = '';
      await load();
    } catch (err) {
      setError(detail(err));
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    if (!(await ask({ title: t('security.cert.remove'), description: t('security.cert.remove_confirm'), danger: true }))) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await axios.delete('/api/security/certificate');
      setNotice(t('security.cert.removed'));
      await load();
    } catch (err) {
      setError(detail(err));
    } finally {
      setBusy(false);
    }
  };

  const downloadRootCa = async () => {
    try {
      const { data } = await axios.get('/api/security/root-ca', { responseType: 'blob' });
      const url = URL.createObjectURL(new Blob([data]));
      const link = document.createElement('a');
      link.href = url;
      link.download = 'boneio-root-ca.crt';
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(detail(err));
    }
  };

  if (!state) return null;

  const cert = state.certificate;

  return (
    <SettingsCard title={t('security.cert.title')} icon={<FaLock />}>
      {confirmDialog}
      <p className="text-sm text-base-content/70">
        {state.custom ? t('security.cert.using_custom') : t('security.cert.using_internal')}
      </p>

      {cert && (
        <dl className="text-xs mt-2 space-y-1">
          <div>
            <dt className="inline font-semibold">{t('security.cert.issuer')}: </dt>
            <dd className="inline break-all">{cert.issuer}</dd>
          </div>
          <div>
            <dt className="inline font-semibold">{t('security.cert.valid_for')}: </dt>
            <dd className="inline break-all">{cert.names.join(', ') || '—'}</dd>
          </div>
          <div>
            <dt className="inline font-semibold">{t('security.cert.expires')}: </dt>
            <dd className="inline">
              {new Date(cert.not_after).toLocaleDateString()} ({cert.days_left} d)
            </dd>
          </div>
          {cert.uncovered.length > 0 && (
            <div className="text-warning">
              {t('security.cert.uncovered', { names: cert.uncovered.join(', ') })}
            </div>
          )}
        </dl>
      )}

      {state.preferred_url && (
        <p className="text-xs mt-2">
          <span className="font-semibold">{t('security.cert.use_this')}: </span>
          <a className="link break-all" href={state.preferred_url}>
            {state.preferred_url}
          </a>
          <span className="block text-base-content/60">{t('security.cert.use_this_why')}</span>
        </p>
      )}

      <p className="text-xs text-base-content/60 mt-2">
        {t('security.cert.reached_by', { names: state.reached_by.join(', ') })}
      </p>

      {state.home_assistant_url && (
        <p className="text-xs text-base-content/60 mt-1">
          {t('security.cert.home_assistant_url', { url: state.home_assistant_url })}
        </p>
      )}

      <p className="text-xs mt-1">
        <span className={state.exposed_on_lan ? 'text-warning' : 'text-success'}>
          {t(state.exposed_on_lan ? 'security.cert.on_lan' : 'security.cert.proxy_only')}
        </span>
      </p>

      {error && <div className="alert alert-error text-sm mt-3">{error}</div>}
      {notice && <div className="alert alert-success text-sm mt-3">{notice}</div>}

      <FormField label={t('security.cert.file_cert')} help={t('security.cert.file_cert_help')}>
        <input ref={certInput} type="file" accept=".pem,.crt,.cer" className="file-input file-input-bordered w-full" />
      </FormField>
      <FormField label={t('security.cert.file_key')} help={t('security.cert.file_key_help')}>
        <input ref={keyInput} type="file" accept=".pem,.key" className="file-input file-input-bordered w-full" />
      </FormField>

      <FormActions>
        <button className="btn btn-primary" disabled={busy} onClick={() => void upload()}>
          {t('security.cert.upload')}
        </button>
        {state.custom && (
          <button className="btn btn-outline" disabled={busy} onClick={() => void remove()}>
            {t('security.cert.remove')}
          </button>
        )}
        {state.root_ca_available && !state.custom && (
          <button className="btn btn-ghost" onClick={() => void downloadRootCa()}>
            {t('security.cert.download_root_ca')}
          </button>
        )}
      </FormActions>

      {state.root_ca_available && !state.custom && (
        <p className="text-xs text-base-content/60">{t('security.cert.root_ca_help')}</p>
      )}
    </SettingsCard>
  );
}

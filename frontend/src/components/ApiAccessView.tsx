import { useCallback, useEffect, useState } from 'react';
import { FaNetworkWired, FaPlug } from 'react-icons/fa';
import axios from '@/api/axios';
import { apiErrorMessage } from '@/api/errorMessage';
import { updateSection, type Section } from '@/api/webSection';
import { useTranslation } from '@/hooks/useTranslation';
import { NoticeCallout, SettingsCard, SettingsPage, ToggleRow } from './UISettings/ui';
import ClientPermissionsForm from './UISettings/ClientPermissionsForm';
import ApiKeysCard from './ApiKeysCard';
import type { ConfigRecord } from '@/types/jsonSchema';
import type { StandaloneSectionProps } from './UISettings/constants/standaloneSections';

/** Reads right after a restart can take longer than the panel's usual 5 s. */
const SLOW = { timeout: 30000 };

function asSection(value: unknown): Section {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Section) : {};
}

/**
 * Settings → Access → API access: who reaches the controller other than a
 * person in the panel, on one page.
 *
 * - Channels: the native API (Home Assistant, another boneIO Black) and the
 *   MCP server (AI agents), each switched on here. The panel itself is always
 *   on and wants a login.
 * - Every API key in one list, with what it may do in view.
 * - What another boneIO Black may do over CAN.
 *
 * Turning a channel on, and the CAN table, want the password again; the axios
 * interceptor asks for it.
 */
export default function ApiAccessView({ onRestartRequired, onSectionSaved }: StandaloneSectionProps) {
  const { t } = useTranslation();
  const [config, setConfig] = useState<Section | null>(null);
  const [can, setCan] = useState<ConfigRecord | undefined>(undefined);
  const [canDirty, setCanDirty] = useState(false);
  const [busy, setBusy] = useState<'native' | 'mcp' | 'can' | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const { data } = await axios.get('/api/config', SLOW);
      const stored = asSection(data?.config);
      setConfig(stored);
      setCan(asSection(stored.client_permissions) as ConfigRecord);
      setCanDirty(false);
    } catch (err) {
      setError(apiErrorMessage(err));
    }
  }, []);

  useEffect(() => {
    // load sets state only after its request answers.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  const nativeOn = asSection(config?.native_api).enabled === true;
  const mcpOn = asSection(config?.mcp).enabled === true;

  const setChannel = async (channel: 'native' | 'mcp', enabled: boolean) => {
    const section = channel === 'native' ? 'native_api' : 'mcp';
    setBusy(channel);
    setError(null);
    setNotice(null);
    try {
      const saved = await updateSection<{ restart_pending?: boolean }>(section, (stored) => ({ ...stored, enabled }), SLOW);
      setConfig((current) => ({ ...current, [section]: { ...asSection(current?.[section]), enabled } }));
      onSectionSaved?.(section);
      if (channel === 'native') {
        const pending = saved?.restart_pending ?? true;
        setNotice(t(pending ? 'api_access.native_saved' : 'api_access.native_back'));
        onRestartRequired?.(pending);
      } else {
        setNotice(t(enabled ? 'api_access.mcp_on_saved' : 'api_access.mcp_off_saved'));
      }
    } catch (err) {
      setError(apiErrorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const saveCan = async () => {
    setBusy('can');
    setError(null);
    setNotice(null);
    try {
      await axios.put('/api/config/client_permissions', can ?? {}, SLOW);
      setCanDirty(false);
      onSectionSaved?.('client_permissions');
      setNotice(t('api_access.can_saved'));
    } catch (err) {
      setError(apiErrorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const loading = config === null && error === null;

  return (
    <SettingsPage>
      {error && (
        <NoticeCallout
          variant="error"
          message={error}
          action={
            <button type="button" className="btn btn-outline btn-sm" onClick={() => void load()}>
              {t('api_access.retry')}
            </button>
          }
        />
      )}
      {notice && <NoticeCallout variant="success" message={notice} />}

      <SettingsCard icon={<FaPlug />} title={t('api_access.channels_title')} description={t('api_access.channels_description')}>
        <div className="space-y-3">
          <div className="rounded-[var(--radius-field)] border border-base-300 px-4 py-3">
            <div className="text-sm font-medium">{t('api_access.panel_label')}</div>
            <div className="text-xs text-base-content/60">{t('api_access.panel_help')}</div>
          </div>
          <ToggleRow
            checked={nativeOn}
            onChange={(on) => void setChannel('native', on)}
            label={t('api_access.native_label')}
            description={t('api_access.native_help')}
            busy={busy === 'native' || loading}
            disabled={busy !== null || config === null}
          />
          <ToggleRow
            checked={mcpOn}
            onChange={(on) => void setChannel('mcp', on)}
            label={t('api_access.mcp_label')}
            description={t('api_access.mcp_help')}
            busy={busy === 'mcp' || loading}
            disabled={busy !== null || config === null}
          />
        </div>
      </SettingsCard>

      <ApiKeysCard
        mcpEnabled={config === null ? null : mcpOn}
        onEnableMcp={() => void setChannel('mcp', true)}
      />

      <SettingsCard
        icon={<FaNetworkWired />}
        title={t('api_access.can_title')}
        description={t('api_access.can_description')}
        footer={
          <div className="flex justify-end">
            <button
              type="button"
              className="btn btn-primary btn-sm gap-2"
              disabled={!canDirty || busy !== null}
              onClick={() => void saveCan()}
            >
              {busy === 'can' && <span className="loading loading-spinner loading-xs" />}
              {t('common.save')}
            </button>
          </div>
        }
      >
        {config !== null && (
          <ClientPermissionsForm
            showHeading={false}
            data={can}
            onChange={(next) => {
              setCan(next);
              setCanDirty(true);
            }}
          />
        )}
        <a
          className="link link-primary mt-3 inline-block text-sm"
          href={t('api_access.can_help_url')}
          target="_blank"
          rel="noreferrer"
        >
          {t('api_access.can_help')}
        </a>
      </SettingsCard>
    </SettingsPage>
  );
}

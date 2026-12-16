import { useState } from 'react';
import {
  FaSpinner,
  FaPowerOff,
  FaRedo,
} from 'react-icons/fa';
import { useTranslation } from '@/hooks/useTranslation';
import axios from '@/api/axios';
import type { AxiosError } from 'axios';
import { SettingsPage, SettingsCard, FormActions, NoticeCallout } from '../ui';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';

type ApiError = AxiosError<{ detail?: string }>;
type Action = 'restart' | 'reboot' | 'shutdown';

/**
 * Restarting the application, rebooting and shutting down the controller,
 * from the mildest to the one that needs someone at the controller.
 */
export default function DeviceControlSection() {
  const { t } = useTranslation();
  const [asking, setAsking] = useState<Action | null>(null);
  const [isRestarting, setIsRestarting] = useState(false);
  const [isRebooting, setIsRebooting] = useState(false);
  const [rebootResult, setRebootResult] = useState<{ status: string; message: string } | null>(null);
  const [isShuttingDown, setIsShuttingDown] = useState(false);
  const [shutdownResult, setShutdownResult] = useState<{ status: string; message: string } | null>(null);

  const handleRestart = async () => {
    setIsRestarting(true);
    try {
      await axios.post('/api/restart');
    } catch {
      // Expected: the application stops before it answers.
    }
  };

  const rebootDevice = async () => {
    setIsRebooting(true);
    setRebootResult(null);
    try {
      const { data } = await axios.post('/api/reboot');
      setRebootResult({ status: 'success', message: data.message || t('settings.device_rebooting') });
    } catch (err: unknown) {
      const apiErr = err as ApiError;
      setRebootResult({ status: 'error', message: apiErr.message || t('settings.reboot_failed') });
      setIsRebooting(false);
    }
  };

  const shutdownDevice = async () => {
    setIsShuttingDown(true);
    setShutdownResult(null);
    try {
      const { data } = await axios.post('/api/shutdown');
      setShutdownResult({ status: 'success', message: data.message || t('settings.device_shutting_down') });
    } catch (err: unknown) {
      const apiErr = err as ApiError;
      setShutdownResult({ status: 'error', message: apiErr.message || t('settings.shutdown_failed') });
      setIsShuttingDown(false);
    }
  };

  // What each question says and does; the button is named for the action.
  const questions: Record<Action, { title: string; description: string; danger?: boolean; run: () => Promise<void> }> = {
    restart: { title: t('device_management.restart_app'), description: t('device_management.restart_app_confirm'), run: handleRestart },
    reboot: { title: t('settings.reboot_device'), description: t('settings.confirm_reboot'), run: rebootDevice },
    shutdown: { title: t('settings.shutdown_device'), description: t('settings.confirm_shutdown'), danger: true, run: shutdownDevice },
  };
  const question = asking ? questions[asking] : null;

  return (
    <SettingsPage>
      <ConfirmDialog
        open={question !== null}
        title={question?.title ?? ''}
        description={question?.description ?? ''}
        confirmLabel={question?.title ?? ''}
        danger={question?.danger}
        onCancel={() => setAsking(null)}
        onConfirm={() => {
          setAsking(null);
          void question?.run();
        }}
      />
      {/* Restart application */}
      <SettingsCard
        icon={<FaRedo />}
        title={t('device_management.restart_app')}
        description={t('device_management.restart_app_description')}
        footer={
          <FormActions>
            <button
              className="btn btn-warning btn-sm gap-2"
              onClick={() => setAsking('restart')}
              disabled={isRestarting}
            >
              {isRestarting ? (
                <>
                  <FaSpinner className="animate-spin" />
                  {t('settings.restarting')}
                </>
              ) : (
                <>
                  <FaRedo />
                  {t('device_management.restart_app')}
                </>
              )}
            </button>
          </FormActions>
        }
      >
        <NoticeCallout variant="warning" message={t('device_management.restart_app_warning')} />
      </SettingsCard>

      {/* Reboot */}
      <SettingsCard
        icon={<FaRedo />}
        title={t('settings.reboot_device')}
        description={t('settings.reboot_description')}
        footer={
          <FormActions>
            <button
              className="btn btn-warning btn-sm gap-2"
              onClick={() => setAsking('reboot')}
              disabled={isRebooting}
            >
              {isRebooting ? (
                <>
                  <FaSpinner className="animate-spin" />
                  {t('settings.rebooting')}
                </>
              ) : (
                <>
                  <FaRedo />
                  {t('settings.reboot_device')}
                </>
              )}
            </button>
          </FormActions>
        }
      >
        <div className="space-y-3">
          <NoticeCallout variant="warning" message={t('settings.reboot_warning')} />
          {rebootResult && (
            <NoticeCallout
              variant={rebootResult.status === 'success' ? 'success' : 'error'}
              message={rebootResult.message}
            />
          )}
        </div>
      </SettingsCard>

      {/* Shutdown */}
      <SettingsCard
        variant="danger"
        icon={<FaPowerOff />}
        title={t('settings.shutdown_device')}
        description={t('settings.shutdown_description')}
        footer={
          <FormActions>
            <button
              className="btn btn-error btn-sm gap-2"
              onClick={() => setAsking('shutdown')}
              disabled={isShuttingDown}
            >
              {isShuttingDown ? (
                <>
                  <FaSpinner className="animate-spin" />
                  {t('settings.shutting_down')}
                </>
              ) : (
                <>
                  <FaPowerOff />
                  {t('settings.shutdown_device')}
                </>
              )}
            </button>
          </FormActions>
        }
      >
        <div className="space-y-3">
          <NoticeCallout variant="error" message={t('settings.shutdown_warning')} />
          {shutdownResult && (
            <NoticeCallout
              variant={shutdownResult.status === 'success' ? 'success' : 'error'}
              message={shutdownResult.message}
            />
          )}
        </div>
      </SettingsCard>
    </SettingsPage>
  );
}

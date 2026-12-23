import { useState, useCallback, useEffect, useRef } from 'react';
import {
  FaExclamationTriangle,
  FaSpinner,
  FaDownload,
  FaUpload,
  FaFileArchive,
  FaUndo,
  FaTrash,
} from 'react-icons/fa';
import { useTranslation } from '@/hooks/useTranslation';
import { useConfirm } from '@/components/ui/confirm-dialog';
import axios from '@/api/axios';
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogFooter,
} from '@/components/ui/dialog';
import {
  SettingsPage,
  SettingsCard,
  FormActions,
  NoticeCallout,
} from '../ui';
import YamlImportCard from './YamlImportCard';

/** `backup_meta` of an inspected backup, as far as the mismatch dialog reads it. */
interface BackupMeta {
  effective_serial?: string;
  hostname?: string;
  created_at?: string;
}

/** `hardware` of an inspected backup: its controller against this one. */
interface HardwareCompare {
  backup_version?: string | null;
  current_version?: string | null;
  backup_device_type?: string | null;
  current_device_type?: string | null;
  version_mismatch?: boolean;
  device_type_mismatch?: boolean;
}

/** Answer of the restore endpoints. */
interface RestoreResponse {
  status: string;
  message?: string;
  backup_path?: string;
  // the on-disk restore answers with backup_created instead
  backup_created?: string;
  hardware_kept?: string[];
  adc_range_changed?: boolean;
  validation_status?: string;
  validation_message?: string;
}

/** One entry of `/api/config/backups`. */
interface AvailableBackup {
  path: string;
  filename: string;
  version: string;
  timestamp: string;
  file_count: number;
  /** Taken by the controller before an API key changed the configuration. */
  before_key?: boolean;
}

interface MismatchData {
  backupMeta: BackupMeta | null | undefined;
  currentSerial: string;
  serialMismatch: boolean;
  hardware: HardwareCompare | undefined;
  onConfirm: (keepOldSerial: boolean, keepHardware: boolean) => void;
  onCancel: () => void;
}

/** Inspect answer as the restore dialog needs it. */
interface InspectResponse {
  backup_meta?: BackupMeta | null;
  current_serial: string;
  serial_mismatch?: boolean;
  hardware?: HardwareCompare;
}

const needsDialog = (data: InspectResponse) =>
  Boolean(data.serial_mismatch || data.hardware?.version_mismatch || data.hardware?.device_type_mismatch);

/**
 * Section for configuration backup, restore, download, and management.
 */
export default function BackupSection() {
  const { t } = useTranslation();
  const [ask, confirmDialog] = useConfirm();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [isDownloading, setIsDownloading] = useState(false);
  const [isRestoring, setIsRestoring] = useState(false);
  const [restoreResult, setRestoreResult] = useState<RestoreResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [availableBackups, setAvailableBackups] = useState<AvailableBackup[]>([]);
  const [showAvailableBackups, setShowAvailableBackups] = useState(false);
  const [mismatchData, setMismatchData] = useState<MismatchData | null>(null);
  const [keepHardware, setKeepHardware] = useState(true);

  const fetchAvailableBackups = useCallback(async () => {
    try {
      const { data } = await axios.get('/api/config/backups');
      setAvailableBackups(data.backups || []);
    } catch (err) {
      console.error('Error fetching available backups:', err);
    }
  }, []);

  useEffect(() => {
    fetchAvailableBackups();
  }, [fetchAvailableBackups]);

  const createBackupOnDisk = async () => {
    setIsDownloading(true);
    setError(null);
    try {
      const { data } = await axios.post('/api/config/create_backup');
      if (data.status === 'success') {
        await fetchAvailableBackups();
        alert(data.message);
      } else {
        setError(data.message);
      }
    } catch (err) {
      setError(t('backup.error'));
      console.error('Error creating backup:', err);
    } finally {
      setIsDownloading(false);
    }
  };

  const downloadBackupFromDisk = async (backupPath: string, filename: string) => {
    try {
      const response = await axios.get(`/api/config/download_backup?backup_path=${encodeURIComponent(backupPath)}`, { responseType: 'blob' });
      const blob = response.data;
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      window.URL.revokeObjectURL(url);
      document.body.removeChild(a);
    } catch (err) {
      setError(t('backup.error'));
      console.error('Error downloading backup:', err);
    }
  };

  const deleteBackup = async (backupPath: string, filename: string) => {
    const asked = await ask({
      title: t('device_management.confirm_delete_backup') || 'Delete backup',
      description: `${t('device_management.confirm_delete_backup') || 'Delete backup'} ${filename}?`,
      confirmLabel: t('device_management.delete'),
      danger: true,
    });
    if (!asked) return;
    try {
      const { data } = await axios.delete('/api/config/delete_backup', { data: { backup_path: backupPath } });
      if (data.status === 'success') {
        await fetchAvailableBackups();
        alert(data.message);
      } else {
        setError(data.message);
      }
    } catch (err) {
      setError(t('backup.error'));
      console.error('Error deleting backup:', err);
    }
  };

  const handleRestoreResponse = async (data: RestoreResponse) => {
    if (data.status === 'success') {
      setRestoreResult(data);
      // The page reloads after a restart, so what was kept is said here too.
      const kept = data.hardware_kept ?? [];
      const notes = [
        ...(kept.length ? [t('device_management.hardware_kept_title'), ...kept.map((c) => `• ${c}`)] : []),
        ...(data.adc_range_changed ? [t('device_management.adc_range_note')] : []),
      ];
      const restart = await ask({
        title: t('device_management.restart_app'),
        description: [...notes, ...(notes.length ? [''] : []), t('device_management.restore_success_restart')].join('\n'),
      });
      if (restart) {
        await axios.post('/api/restart');
        setTimeout(() => window.location.reload(), 3000);
      }
    } else {
      setError(data.message || t('device_management.restore_failed'));
    }
  };

  const performPathRestore = async (backupPath: string, keepOld: boolean, keepHw = true) => {
    setIsRestoring(true);
    try {
      const { data } = await axios.post(
        '/api/config/restore_backup',
        { backup_path: backupPath, override_serial: keepOld, keep_hardware: keepHw },
        { timeout: 30000 }
      );
      await handleRestoreResponse(data);
    } catch (err) {
      setError(t('device_management.restore_failed'));
      console.error('Error restoring config:', err);
    } finally {
      setIsRestoring(false);
    }
  };

  const restoreFromBackup = async (backupPath: string) => {
    setIsRestoring(true);
    setError(null);
    setRestoreResult(null);
    try {
      const { data: inspectData } = await axios.post<InspectResponse>('/api/config/inspect_backup_path', { backup_path: backupPath });

      if (needsDialog(inspectData)) {
        setKeepHardware(true);
        setMismatchData({
          backupMeta: inspectData.backup_meta,
          currentSerial: inspectData.current_serial,
          serialMismatch: Boolean(inspectData.serial_mismatch),
          hardware: inspectData.hardware,
          onConfirm: (keepOld: boolean, keepHw: boolean) => {
            setMismatchData(null);
            performPathRestore(backupPath, keepOld, keepHw);
          },
          onCancel: () => {
            setMismatchData(null);
            setIsRestoring(false);
          }
        });
      } else {
        const asked = await ask({
          title: t('device_management.restore_config'),
          description: t('device_management.confirm_restore'),
          confirmLabel: t('device_management.restore_confirm_button'),
          danger: true,
        });
        if (asked) {
          await performPathRestore(backupPath, false);
        } else {
          setIsRestoring(false);
        }
      }
    } catch (err) {
      setError(t('device_management.restore_failed'));
      console.error('Error inspecting backup path:', err);
      setIsRestoring(false);
    }
  };

  const downloadConfig = async () => {
    setIsDownloading(true);
    setError(null);
    try {
      const response = await axios.get('/api/config/download', { responseType: 'blob' });
      const contentDisposition = response.headers['content-disposition'];
      let filename = 'boneio_config.tar.gz';
      if (contentDisposition) {
        const match = contentDisposition.match(/filename=(.+)/);
        if (match) filename = match[1];
      }
      const blob = response.data;
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      window.URL.revokeObjectURL(url);
      document.body.removeChild(a);
    } catch (err) {
      setError(t('backup.error'));
      console.error('Error downloading config:', err);
    } finally {
      setIsDownloading(false);
    }
  };

  const performFileRestore = async (file: File, keepOld: boolean, keepHw = true) => {
    setIsRestoring(true);
    try {
      const formData = new FormData();
      formData.append('file', file);
      formData.append('override_serial', keepOld ? 'true' : 'false');
      formData.append('keep_hardware', keepHw ? 'true' : 'false');
      const { data } = await axios.post('/api/config/restore', formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
        timeout: 30000,
      });
      await handleRestoreResponse(data);
    } catch (err) {
      setError(t('device_management.restore_failed'));
      console.error('Error restoring config:', err);
    } finally {
      setIsRestoring(false);
    }
  };

  const handleFileSelect = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (file) {
      setIsRestoring(true);
      setError(null);
      setRestoreResult(null);
      try {
        const formData = new FormData();
        formData.append('file', file);
        const { data: inspectData } = await axios.post<InspectResponse>('/api/config/inspect_backup_file', formData, {
          headers: { 'Content-Type': 'multipart/form-data' },
        });

        if (needsDialog(inspectData)) {
          setKeepHardware(true);
          setMismatchData({
            backupMeta: inspectData.backup_meta,
            currentSerial: inspectData.current_serial,
            serialMismatch: Boolean(inspectData.serial_mismatch),
            hardware: inspectData.hardware,
            onConfirm: (keepOld: boolean, keepHw: boolean) => {
              setMismatchData(null);
              performFileRestore(file, keepOld, keepHw);
            },
            onCancel: () => {
              setMismatchData(null);
              setIsRestoring(false);
            }
          });
        } else {
          const asked = await ask({
            title: t('device_management.restore_config'),
            description: t('device_management.confirm_restore'),
            confirmLabel: t('device_management.restore_confirm_button'),
            danger: true,
          });
          if (asked) {
            await performFileRestore(file, false);
          } else {
            setIsRestoring(false);
          }
        }
      } catch (err) {
        setError(t('device_management.restore_failed'));
        console.error('Error inspecting backup file:', err);
        setIsRestoring(false);
      }
    }
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
  };

  return (
    <SettingsPage width="wide">
      {confirmDialog}
      {/* Error */}
      {error && (
        <NoticeCallout
          variant="error"
          message={error}
          action={
            <button className="btn btn-ghost btn-xs btn-circle" onClick={() => setError(null)}>
              ×
            </button>
          }
        />
      )}

      {/* Download and restore */}
      <SettingsCard
        icon={<FaDownload />}
        title={t('device_management.configuration_backup')}
        description={t('device_management.backup_description')}
        footer={
          <FormActions>
            <button
              className="btn btn-primary btn-sm gap-2"
              onClick={downloadConfig}
              disabled={isDownloading || isRestoring}
            >
              {isDownloading ? (
                <>
                  <FaSpinner className="animate-spin" />
                  {t('device_management.preparing')}
                </>
              ) : (
                <>
                  <FaDownload />
                  {t('device_management.download_config')}
                </>
              )}
            </button>

            <button
              className="btn btn-outline btn-sm gap-2"
              onClick={() => fileInputRef.current?.click()}
              disabled={isDownloading || isRestoring}
            >
              {isRestoring ? (
                <>
                  <FaSpinner className="animate-spin" />
                  {t('device_management.restoring')}
                </>
              ) : (
                <>
                  <FaUpload />
                  {t('device_management.restore_config')}
                </>
              )}
            </button>
          </FormActions>
        }
      >
        <div className="space-y-3">
          {/* Hidden file input */}
          <input
            ref={fileInputRef}
            type="file"
            accept=".tar.gz,.tgz"
            onChange={handleFileSelect}
            style={{ display: 'none' }}
          />

          <NoticeCallout
            variant="info"
            message={
              <>
                <span className="block">{t('device_management.backup_info_1')}</span>
                <span className="block">{t('device_management.backup_info_2')}</span>
                <span className="block font-semibold mt-1">
                  {t('device_management.restore_info')}
                </span>
                <span className="block mt-1">{t('device_management.restore_info_versions')}</span>
              </>
            }
          />

          {/* Restore result */}
          {restoreResult && (
            <NoticeCallout
              variant={restoreResult.validation_status === 'success' ? 'success' : 'warning'}
              message={
                <>
                  <span className="block">{restoreResult.message}</span>
                  <span className="block text-xs opacity-70 mt-1 break-all">
                    {t('device_management.backup_created')}: {restoreResult.backup_path ?? restoreResult.backup_created}
                  </span>
                  {restoreResult.validation_status === 'warning' && (
                    <span className="block text-xs mt-1">{restoreResult.validation_message}</span>
                  )}
                  {restoreResult.hardware_kept && restoreResult.hardware_kept.length > 0 && (
                    <div className="text-xs mt-1">
                      {t('device_management.hardware_kept_title')}
                      <ul className="list-disc ml-4 font-mono">
                        {restoreResult.hardware_kept.map((change) => (
                          <li key={change}>{change}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {restoreResult.adc_range_changed && (
                    <span className="block text-xs mt-1">{t('device_management.adc_range_note')}</span>
                  )}
                </>
              }
            />
          )}
        </div>
      </SettingsCard>

      <YamlImportCard onSaved={fetchAvailableBackups} />

      {/* Backups kept on the device */}
      <SettingsCard
        icon={<FaFileArchive />}
        title={t('device_management.config_backups')}
        collapsible={availableBackups.length > 0}
        open={showAvailableBackups}
        onOpenChange={(next) => {
          setShowAvailableBackups(next);
          if (next) fetchAvailableBackups();
        }}
        summary={availableBackups.length}
        action={
          <button
            className="btn btn-primary btn-sm gap-2"
            onClick={createBackupOnDisk}
            disabled={isDownloading || isRestoring}
          >
            {isDownloading ? (
              <>
                <FaSpinner className="animate-spin" />
                {t('device_management.preparing')}
              </>
            ) : (
              <>
                <FaFileArchive />
                {t('device_management.create_backup') || 'Create Backup'}
              </>
            )}
          </button>
        }
      >
        <div className="space-y-3">
          <NoticeCallout
            variant="neutral"
            message={
              t('device_management.backup_limit_info') ||
              'Maximum 10 backups are kept. Oldest backups are automatically removed when creating new ones.'
            }
          />

          {showAvailableBackups && availableBackups.length > 0 && (
            <div className="stg-inset overflow-x-auto">
              <table className="table table-sm">
                <thead>
                  <tr>
                    <th>{t('device_management.version')}</th>
                    <th>{t('device_management.date')}</th>
                    <th>{t('device_management.files')}</th>
                    <th className="text-right">{t('device_management.actions')}</th>
                  </tr>
                </thead>
                <tbody>
                  {availableBackups.map((backup) => (
                    <tr key={backup.path}>
                      <td>
                        <span className="font-mono">{backup.version}</span>
                        {backup.before_key && (
                          <span className="badge badge-ghost badge-sm ml-2">{t('device_management.before_key_backup')}</span>
                        )}
                      </td>
                      <td className="text-xs font-mono">{backup.timestamp}</td>
                      <td>{backup.file_count} {t('device_management.yaml_files')}</td>
                      <td>
                        <div className="flex gap-1 justify-end">
                          <button
                            className="btn btn-warning btn-xs gap-1.5"
                            onClick={() => restoreFromBackup(backup.path)}
                            disabled={isRestoring}
                            title={t('device_management.restore')}
                          >
                            <FaUndo />
                            {t('device_management.restore')}
                          </button>
                          <button
                            className="btn btn-ghost btn-xs btn-square"
                            onClick={() => downloadBackupFromDisk(backup.path, backup.filename)}
                            title={t('device_management.download_config')}
                          >
                            <FaDownload />
                          </button>
                          <button
                            className="btn btn-ghost btn-xs btn-square text-error"
                            onClick={() => deleteBackup(backup.path, backup.filename)}
                            title={t('device_management.delete') || 'Delete'}
                          >
                            <FaTrash />
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </SettingsCard>

      {mismatchData && (
        <Dialog open={true} onOpenChange={(open) => { if (!open) mismatchData.onCancel(); }}>
          <DialogContent className="max-w-md">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2 text-warning">
                <FaExclamationTriangle />
                {mismatchData.serialMismatch
                  ? t('device_management.serial_mismatch_title')
                  : t('device_management.hardware_mismatch_title')}
              </DialogTitle>
            </DialogHeader>
            <div className="py-4 text-sm space-y-4">
              {mismatchData.hardware?.version_mismatch && (
                <div className="space-y-2">
                  <p>
                    {t('device_management.hardware_mismatch_desc', {
                      backup: mismatchData.hardware.backup_version ?? '?',
                      current: mismatchData.hardware.current_version ?? '?',
                    })}
                  </p>
                  <label className="flex items-start gap-2 cursor-pointer">
                    <input
                      type="checkbox"
                      className="checkbox checkbox-sm checkbox-primary mt-0.5"
                      checked={keepHardware}
                      onChange={(e) => setKeepHardware(e.target.checked)}
                    />
                    <span>{t('device_management.keep_hardware')}</span>
                  </label>
                  {!keepHardware && (
                    <div className="alert alert-warning text-xs">
                      <FaExclamationTriangle className="shrink-0" />
                      <span>
                        {t('device_management.keep_hardware_off_warning', {
                          backup: mismatchData.hardware.backup_version ?? '?',
                        })}
                      </span>
                    </div>
                  )}
                </div>
              )}
              {mismatchData.hardware?.device_type_mismatch && (
                <div className="alert alert-warning text-xs">
                  <FaExclamationTriangle className="shrink-0" />
                  <span>
                    {t('device_management.device_type_mismatch', {
                      backup: mismatchData.hardware.backup_device_type ?? '?',
                      current: mismatchData.hardware.current_device_type ?? '?',
                    })}
                  </span>
                </div>
              )}
              {mismatchData.serialMismatch && (<>
              <p>
                {t('device_management.serial_mismatch_desc') || 
                  'The uploaded configuration backup was created on a device with a different serial number:'}
              </p>
              
              <div className="bg-base-300 p-3 rounded-lg font-mono text-xs space-y-1">
                <div>
                  <span className="opacity-60">{t('device_management.backup_serial') || 'Backup Serial'}:</span>{' '}
                  <span className="text-warning font-semibold">
                    {mismatchData.backupMeta?.effective_serial || 'Unknown'}
                  </span>
                </div>
                {mismatchData.backupMeta?.hostname && (
                  <div>
                    <span className="opacity-60">{t('device_management.backup_hostname') || 'Backup Hostname'}:</span>{' '}
                    <span>{mismatchData.backupMeta.hostname}</span>
                  </div>
                )}
                {mismatchData.backupMeta?.created_at && (
                  <div>
                    <span className="opacity-60">{t('device_management.backup_created_at') || 'Created At'}:</span>{' '}
                    <span>{new Date(mismatchData.backupMeta.created_at).toLocaleString()}</span>
                  </div>
                )}
                <div>
                  <span className="opacity-60">{t('device_management.current_serial') || 'Current Serial'}:</span>{' '}
                  <span className="text-info font-semibold">{mismatchData.currentSerial}</span>
                </div>
              </div>

              <div className="alert alert-warning text-xs">
                <FaExclamationTriangle className="shrink-0" />
                <span>
                  {t('device_management.serial_override_warning') ||
                    'WARNING: If both controllers are running at the same time on the same MQTT broker with the same serial number, conflicts will occur!'}
                </span>
              </div>
              </>)}
            </div>
            <DialogFooter className="flex flex-col sm:flex-row gap-2">
              {mismatchData.serialMismatch ? (
                <>
                  <button
                    className="btn btn-warning btn-sm"
                    onClick={() => mismatchData.onConfirm(true, keepHardware)}
                  >
                    {t('device_management.keep_old_serial') || 'Keep Old Serial'}
                  </button>
                  <button
                    className="btn btn-outline btn-sm"
                    onClick={() => mismatchData.onConfirm(false, keepHardware)}
                  >
                    {t('device_management.use_new_serial') || 'Use New Serial'}
                  </button>
                </>
              ) : (
                <button
                  className="btn btn-primary btn-sm"
                  onClick={() => mismatchData.onConfirm(false, keepHardware)}
                >
                  {t('device_management.restore_confirm_button')}
                </button>
              )}
              <button
                className="btn btn-outline btn-sm"
                onClick={mismatchData.onCancel}
              >
                {t('common.cancel') || 'Cancel'}
              </button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </SettingsPage>
  );
}

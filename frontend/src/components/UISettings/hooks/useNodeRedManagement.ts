import { useState, useCallback, useEffect, useRef } from 'react';
import axios from '@/api/axios';

export interface NodeRedBackup {
  path: string;
  filename: string;
  timestamp: string;
  size: number;
  version: string;
  sha256: string | null;
}

/** Why Node-RED did not start; `code` is what the panel has its own words for. */
export interface NodeRedProblem {
  code: 'daemon' | 'compose' | 'other';
  message: string;
}

export interface NodeRedStatus {
  running: boolean;
  state: 'running' | 'starting' | 'restarting' | 'stopped' | 'unknown';
  problem: NodeRedProblem | null;
  version: string;
  data_dir_exists: boolean;
  compose_exists: boolean;
}

export interface NodeRedUpdateInfo {
  current_version: string;
  latest_version: string;
  update_available: boolean;
}

export interface NodeRedUpdateProgress {
  status: 'idle' | 'running' | 'success' | 'error';
  progress: number;
  step: string;
  log: string[];
  error: string | null;
}

/** How long the card follows Node-RED after a start, and how often it looks. */
const FOLLOW_MS = 180_000;
const FOLLOW_EVERY_MS = 5_000;

function problemOf(err: unknown): NodeRedProblem {
  const response = (err as { response?: { data?: { detail?: NodeRedProblem | string } } })?.response;
  const detail = response?.data?.detail;
  if (detail && typeof detail === 'object') return detail;
  return { code: 'other', message: detail || (err instanceof Error ? err.message : String(err)) };
}

export const useNodeRedManagement = () => {
  const [status, setStatus] = useState<NodeRedStatus | null>(null);
  const [backups, setBackups] = useState<NodeRedBackup[]>([]);
  const [updateInfo, setUpdateInfo] = useState<NodeRedUpdateInfo | null>(null);
  const [updateProgress, setUpdateProgress] = useState<NodeRedUpdateProgress | null>(null);
  
  const [isLoadingStatus, setIsLoadingStatus] = useState(false);
  const [isLoadingBackups, setIsLoadingBackups] = useState(false);
  const [isCheckingUpdate, setIsCheckingUpdate] = useState(false);
  const [isCreatingBackup, setIsCreatingBackup] = useState(false);
  const [isRestoringBackup, setIsRestoringBackup] = useState(false);
  const [isUploadingRestore, setIsUploadingRestore] = useState(false);
  const [isUpdating, setIsUpdating] = useState(false);
  const [updateSucceeded, setUpdateSucceeded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isStarting, setIsStarting] = useState(false);
  const [startProblem, setStartProblem] = useState<NodeRedProblem | null>(null);
  const [log, setLog] = useState<string | null>(null);
  const [isLoadingLog, setIsLoadingLog] = useState(false);
  const followUntil = useRef(0);

  const fetchStatus = useCallback(async () => {
    setIsLoadingStatus(true);
    try {
      // The container check is a privileged helper call, 2-5 s on a
      // BeagleBone - past the default timeout, which then read as "stopped".
      const { data } = await axios.get<NodeRedStatus>('/api/nodered/status', { timeout: 30_000 });
      setStatus(data);
    } catch (err) {
      console.error('Failed to fetch Node-RED status:', err);
    } finally {
      setIsLoadingStatus(false);
    }
  }, []);

  const start = useCallback(async () => {
    setIsStarting(true);
    setStartProblem(null);
    setLog(null);
    try {
      await axios.post('/api/nodered/start', null, { timeout: 160_000 });
      followUntil.current = Date.now() + FOLLOW_MS;
    } catch (err) {
      setStartProblem(problemOf(err));
    }
    await fetchStatus();
    setIsStarting(false);
  }, [fetchStatus]);

  // Up is not yet working: one that cannot run ends within the first minutes.
  useEffect(() => {
    if (!status || status.state === 'running' || Date.now() > followUntil.current) return;
    const timer = setTimeout(fetchStatus, FOLLOW_EVERY_MS);
    return () => clearTimeout(timer);
  }, [status, fetchStatus]);

  const fetchLog = useCallback(async () => {
    setIsLoadingLog(true);
    try {
      const { data } = await axios.get<{ log: string }>('/api/nodered/log', { timeout: 30_000 });
      setLog(data.log);
    } catch (err) {
      setLog(problemOf(err).message);
    } finally {
      setIsLoadingLog(false);
    }
  }, []);

  const fetchBackups = useCallback(async () => {
    setIsLoadingBackups(true);
    try {
      const { data } = await axios.get<{ backups: NodeRedBackup[] }>('/api/nodered/backup/list');
      setBackups(data.backups || []);
    } catch (err) {
      console.error('Failed to fetch Node-RED backups:', err);
    } finally {
      setIsLoadingBackups(false);
    }
  }, []);

  const createBackup = useCallback(async () => {
    setIsCreatingBackup(true);
    setError(null);
    try {
      const { data } = await axios.post<{ status: string; message: string }>('/api/nodered/backup/create', null, { timeout: 30000 });
      if (data.status === 'success') {
        await fetchBackups();
        return true;
      } else {
        setError(data.message);
        return false;
      }
    } catch (err) {
      setError('Failed to create Node-RED backup');
      console.error(err);
      return false;
    } finally {
      setIsCreatingBackup(false);
    }
  }, [fetchBackups]);

  const restoreBackup = useCallback(async (backupPath: string) => {
    setIsRestoringBackup(true);
    setError(null);
    try {
      const { data } = await axios.post<{ status: string; message: string }>(
        `/api/nodered/backup/restore?backup_path=${encodeURIComponent(backupPath)}`,
        null,
        { timeout: 120_000 },
      );
      if (data.status === 'success') {
        await fetchStatus();
        return true;
      } else {
        setError(data.message);
        return false;
      }
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(detail || 'Failed to restore Node-RED backup');
      console.error(err);
      return false;
    } finally {
      setIsRestoringBackup(false);
    }
  }, [fetchStatus]);

  const deleteBackup = useCallback(async (backupPath: string) => {
    setError(null);
    try {
      const { data } = await axios.delete<{ status: string; message: string }>(
        `/api/nodered/backup/delete?backup_path=${encodeURIComponent(backupPath)}`
      );
      if (data.status === 'success') {
        await fetchBackups();
        return true;
      } else {
        setError(data.message);
        return false;
      }
    } catch (err) {
      setError('Failed to delete Node-RED backup');
      console.error(err);
      return false;
    }
  }, [fetchBackups]);

  const downloadBackup = useCallback(async (backupPath: string, filename: string) => {
    try {
      const response = await axios.get(
        `/api/nodered/backup/download?backup_path=${encodeURIComponent(backupPath)}`,
        { responseType: 'blob' }
      );

      // Helper to trigger a browser download
      const triggerDownload = (blob: Blob, name: string) => {
        const url = window.URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = name;
        document.body.appendChild(a);
        a.click();
        window.URL.revokeObjectURL(url);
        document.body.removeChild(a);
      };

      // 1. Download the archive
      triggerDownload(response.data, filename);

      // 2. Download the SHA256 sidecar (if available)
      const sha256 = response.headers['x-sha256'] as string | undefined;
      if (sha256) {
        const sidecarContent = `${sha256}  ${filename}\n`;
        const sidecarBlob = new Blob([sidecarContent], { type: 'text/plain' });
        // Small delay so browser doesn't merge/skip the second download
        setTimeout(() => triggerDownload(sidecarBlob, `${filename}.sha256`), 300);
      }
    } catch (err) {
      console.error('Failed to download Node-RED backup:', err);
    }
  }, []);

  /** Upload and restore a backup from a local file with optional SHA256 verification. */
  const uploadRestore = useCallback(async (file: File, sha256?: string) => {
    setIsUploadingRestore(true);
    setError(null);
    try {
      const formData = new FormData();
      formData.append('file', file);
      if (sha256) {
        formData.append('sha256', sha256);
      }
      const { data } = await axios.post<{ status: string; message: string; detail?: string }>(
        '/api/nodered/backup/upload_restore',
        formData,
        {
          headers: { 'Content-Type': 'multipart/form-data' },
          timeout: 180_000,
        },
      );
      if (data.status === 'success') {
        await fetchStatus();
        await fetchBackups();
        return true;
      } else {
        setError(data.message || data.detail || 'Upload restore failed');
        return false;
      }
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(detail || 'Failed to restore from uploaded backup');
      console.error(err);
      return false;
    } finally {
      setIsUploadingRestore(false);
    }
  }, [fetchStatus, fetchBackups]);

  const checkUpdates = useCallback(async () => {
    setIsCheckingUpdate(true);
    setError(null);
    try {
      const { data } = await axios.get<NodeRedUpdateInfo>('/api/nodered/update/check');
      setUpdateInfo(data);
    } catch (err) {
      setError('Failed to check Node-RED updates');
      console.error(err);
    } finally {
      setIsCheckingUpdate(false);
    }
  }, []);

  const pollUpdateStatus = useCallback(async () => {
    try {
      const { data } = await axios.get<NodeRedUpdateProgress>('/api/nodered/update/status');
      setUpdateProgress(data);
      return data;
    } catch (err) {
      console.error('Failed to poll update status:', err);
      return null;
    }
  }, []);

  const performUpdate = useCallback(async (version?: string) => {
    setIsUpdating(true);
    setUpdateSucceeded(false);
    setError(null);
    try {
      const params = version ? `?target_version=${encodeURIComponent(version)}` : '';
      const { data } = await axios.post<{ status: string; message: string }>(`/api/nodered/update/perform${params}`);
      
      if (data.status === 'error') {
        setError(data.message);
        setIsUpdating(false);
        return false;
      }

      const interval = setInterval(async () => {
        const progress = await pollUpdateStatus();
        if (!progress) {
          clearInterval(interval);
          setIsUpdating(false);
          return;
        }

        if (progress.status === 'success') {
          clearInterval(interval);
          setIsUpdating(false);
          setUpdateSucceeded(true);
          await fetchStatus();
          await fetchBackups();
          await checkUpdates();
        } else if (progress.status === 'error') {
          clearInterval(interval);
          setIsUpdating(false);
          setError(progress.error || 'Update failed');
        }
      }, 1000);
      
      return true;
    } catch (err) {
      setError('Failed to start Node-RED update');
      console.error(err);
      setIsUpdating(false);
      return false;
    }
  }, [pollUpdateStatus, fetchStatus, fetchBackups, checkUpdates]);

  useEffect(() => {
    fetchStatus();
    fetchBackups();
  }, [fetchStatus, fetchBackups]);

  return {
    status,
    backups,
    updateInfo,
    updateProgress,
    isLoadingStatus,
    isLoadingBackups,
    isCheckingUpdate,
    isCreatingBackup,
    isRestoringBackup,
    isUploadingRestore,
    isUpdating,
    updateSucceeded,
    error,
    setError,
    isStarting,
    startProblem,
    start,
    log,
    isLoadingLog,
    fetchLog,
    fetchStatus,
    fetchBackups,
    createBackup,
    restoreBackup,
    deleteBackup,
    downloadBackup,
    uploadRestore,
    checkUpdates,
    performUpdate,
  };
};

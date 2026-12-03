import { useState, useCallback, useEffect } from 'react';
import { FaServer, FaPlus, FaSave, FaEdit, FaCheck, FaExclamationTriangle, FaSearch } from 'react-icons/fa';
import axios from '@/api/axios';
import type { AxiosError } from 'axios';
import { NumericInput } from '@/components/ui/NumericInput';
import { useTranslation } from '@/hooks/useTranslation';
import { historyKey, kindKey, type CanHistoryEntry, type CanNode, type CanNodesAnswer } from './canNodes';

type ApiError = AxiosError<{ detail?: string }>;

// A scan with a module to number takes about 15 s per module.
const SCAN_TIMEOUT_MS = 120000;

export default function CANNetwork() {
  const { t } = useTranslation();
  const [nodes, setNodes] = useState<CanNode[]>([]);
  const [history, setHistory] = useState<CanHistoryEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [assigningId, setAssigningId] = useState<number | null>(null);
  const [newNodeId, setNewNodeId] = useState<number>(2);

  const [editingNode, setEditingNode] = useState<number | null>(null);
  const [configYaml, setConfigYaml] = useState<string>('');
  const [savingConfig, setSavingConfig] = useState(false);
  const [otherMaster, setOtherMaster] = useState(false);
  const [saveResult, setSaveResult] = useState<{ status: string; message: string } | null>(null);

  const fetchNodes = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const { data } = await axios.get<CanNodesAnswer>('/api/can/nodes');
      setNodes(data.nodes || []);
      setHistory(data.history || []);
      setOtherMaster(Boolean(data.other_master));
    } catch (err: unknown) {
      const apiErr = err as ApiError;
      setError(apiErr.response?.data?.detail || apiErr.message || 'Failed to fetch CAN nodes');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchNodes();
    const interval = setInterval(fetchNodes, 5000);
    return () => clearInterval(interval);
  }, [fetchNodes]);

  const handleScan = async () => {
    setScanning(true);
    setError(null);
    try {
      const { data } = await axios.post<CanNodesAnswer>('/api/can/scan', undefined, { timeout: SCAN_TIMEOUT_MS });
      setNodes(data.nodes || []);
      setHistory(data.history || []);
      setOtherMaster(Boolean(data.other_master));
    } catch (err: unknown) {
      const apiErr = err as ApiError;
      setError(apiErr.response?.data?.detail || apiErr.message || 'Scan failed');
    } finally {
      setScanning(false);
    }
  };

  const handleAssignId = async (targetNodeId: number) => {
    setAssigningId(targetNodeId);
    try {
      await axios.post('/api/can/nodes/assign', {
        target_node_id: targetNodeId,
        new_node_id: newNodeId,
      });
      setNewNodeId((prev) => prev + 1);
      fetchNodes();
    } catch (err: unknown) {
      const apiErr = err as ApiError;
      alert('Failed to assign ID: ' + (apiErr.response?.data?.detail || apiErr.message));
    } finally {
      setAssigningId(null);
    }
  };

  const handleSaveConfig = async () => {
    if (editingNode === null) return;
    setSavingConfig(true);
    setSaveResult(null);
    try {
      const { data } = await axios.post(`/api/can/nodes/${editingNode}/config`, {
        config_yaml: configYaml,
      });
      setSaveResult({ status: 'success', message: data.message });
      setTimeout(() => setSaveResult(null), 3000);
    } catch (err: unknown) {
      const apiErr = err as ApiError;
      setSaveResult({ status: 'error', message: apiErr.response?.data?.detail || apiErr.message });
    } finally {
      setSavingConfig(false);
    }
  };

  // A Black waiting for a node-id from the master (the old SDO scheme).
  const unconfiguredNodes = nodes.filter((n) => n.node_id === 127);
  const activeNodes = nodes.filter((n) => n.node_id !== 127);

  return (
    <div className="space-y-6">
      <div className="flex justify-between items-center gap-2 flex-wrap">
        <h2 className="text-xl font-bold">{t('can.title')}</h2>
        <div className="flex items-center gap-2">
          {scanning && <progress className="progress w-24" aria-label={t('can.scanning')} />}
          <button
            className="btn btn-sm btn-primary gap-2"
            onClick={handleScan}
            disabled={scanning}
            aria-busy={scanning}
          >
            <FaSearch /> {t('can.scan_bus')}
          </button>
          <button
            className="btn btn-sm btn-outline gap-2"
            onClick={fetchNodes}
            disabled={loading || scanning}
          >
            {t('can.refresh')}
          </button>
        </div>
      </div>
      <p className="text-sm text-base-content/70">{t('can.scan_hint')}</p>

      {otherMaster && (
        <div className="alert alert-warning" role="alert">
          <FaExclamationTriangle />
          <span>{t('can.other_master')}</span>
        </div>
      )}

      {error && (
        <div className="alert alert-error">
          <FaExclamationTriangle />
          <span>{error}</span>
        </div>
      )}

      {/* Unconfigured Nodes */}
      <div className="stg-card">
        <div className="card-body">
          <h2 className="card-title text-lg text-warning">
            <FaPlus /> Pending Devices (Unconfigured)
          </h2>
          <p className="text-sm text-base-content/70">
            Devices with Node ID 127 waiting to be assigned a permanent ID.
          </p>

          {unconfiguredNodes.length === 0 ? (
            <p className="text-sm italic opacity-50">No pending devices found.</p>
          ) : (
            <div className="overflow-x-auto mt-4">
              <table className="table table-sm">
                <thead>
                  <tr>
                    <th>Current ID</th>
                    <th>State</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {unconfiguredNodes.map((node) => (
                    <tr key={node.node_id}>
                      <td>{node.node_id}</td>
                      <td>
                        <div className={`badge ${node.online ? 'badge-success' : 'badge-error'}`}>
                          {node.nmt_state}
                        </div>
                      </td>
                      <td>
                        <div className="flex items-center gap-2">
                          <NumericInput
                            className="input-sm w-20"
                            value={newNodeId}
                            onChange={(v) => setNewNodeId(v === '' ? 2 : v)}
                            min={2}
                            max={126}
                          />
                          <button
                            className={`btn btn-sm btn-primary ${assigningId === node.node_id ? 'loading' : ''}`}
                            onClick={() => handleAssignId(node.node_id)}
                            disabled={assigningId !== null}
                          >
                            Assign ID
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
      </div>

      {/* Nodes on the bus */}
      <div className="stg-card">
        <div className="card-body">
          <h2 className="card-title text-lg text-success">
            <FaServer /> {t('can.nodes_title')}
          </h2>

          {activeNodes.length === 0 ? (
            <p className="text-sm italic opacity-50">{t('can.no_nodes')}</p>
          ) : (
            <div className="overflow-x-auto mt-4">
              <table className="table table-sm">
                <thead>
                  <tr>
                    <th scope="col">{t('can.node_id')}</th>
                    <th scope="col">{t('can.kind')}</th>
                    <th scope="col">{t('can.serial')}</th>
                    <th scope="col">{t('can.firmware')}</th>
                    <th scope="col">{t('can.state')}</th>
                    <th scope="col">{t('can.configured')}</th>
                    <th scope="col">{t('can.lost_events')}</th>
                    <th scope="col"><span className="sr-only">{t('can.actions')}</span></th>
                  </tr>
                </thead>
                <tbody>
                  {activeNodes.map((node) => (
                    <tr key={node.node_id}>
                      <td className="font-bold">{node.node_id}</td>
                      <td>{t(kindKey(node.kind))}</td>
                      <td className="font-mono">{node.serial || '—'}</td>
                      <td>
                        {node.fw_version || '—'}
                        {node.mismatch && (
                          <div className={`text-xs ${node.mismatch === 'revision' ? 'text-error' : 'text-warning'}`}>
                            {t(`can.mismatch_${node.mismatch}`)}
                          </div>
                        )}
                      </td>
                      <td>
                        <div className={`badge ${node.online ? 'badge-success' : 'badge-error'}`}>
                          {node.online ? node.nmt_state : t('can.offline')}
                        </div>
                      </td>
                      <td>
                        {node.kind === 'edge_input4'
                          ? (node.configured ? node.device_id : t('can.not_configured'))
                          : '—'}
                      </td>
                      <td>{node.kind === 'edge_input4' ? node.lost_events : '—'}</td>
                      <td>
                        {node.kind === 'black' && (
                          <button
                            className="btn btn-sm btn-outline gap-2"
                            onClick={() => {
                              setEditingNode(node.node_id);
                              setConfigYaml('# Write YAML configuration here for Node ' + node.node_id + '\n');
                            }}
                          >
                            <FaEdit /> Edit Config
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>

      {/* Node-ids given out */}
      <div className="stg-card">
        <div className="card-body">
          <h2 className="card-title text-lg">{t('can.history_title')}</h2>
          {history.length === 0 ? (
            <p className="text-sm italic opacity-50">{t('can.history_empty')}</p>
          ) : (
            <ul className="text-sm space-y-1">
              {[...history].reverse().map((entry, i) => (
                <li key={`${entry.time}-${i}`}>
                  <time className="opacity-60 mr-2" dateTime={new Date(entry.time * 1000).toISOString()}>
                    {new Date(entry.time * 1000).toLocaleString()}
                  </time>
                  {t(historyKey(entry), { serial: entry.serial ?? '', node_id: entry.node_id ?? '' })}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      {/* YAML Editor Modal */}
      {editingNode !== null && (
        <div className="modal modal-open">
          <div className="modal-box w-11/12 max-w-5xl">
            <h3 className="font-bold text-lg mb-4">Edit Configuration for Node {editingNode}</h3>
            
            <div className="form-control mb-4">
              <textarea
                className="textarea textarea-bordered font-mono h-64"
                value={configYaml}
                onChange={(e) => setConfigYaml(e.target.value)}
                placeholder="event:\n  - id: IN_01\n..."
              />
            </div>

            {saveResult && (
              <div className={`alert ${saveResult.status === 'success' ? 'alert-success' : 'alert-error'} mb-4`}>
                {saveResult.status === 'success' ? <FaCheck /> : <FaExclamationTriangle />}
                <span>{saveResult.message}</span>
              </div>
            )}

            <div className="modal-action">
              <button
                className={`btn btn-primary gap-2 ${savingConfig ? 'loading' : ''}`}
                onClick={handleSaveConfig}
                disabled={savingConfig}
              >
                {!savingConfig && <FaSave />} Save & Push to Slave
              </button>
              <button
                className="btn btn-ghost"
                onClick={() => {
                  setEditingNode(null);
                  setSaveResult(null);
                }}
                disabled={savingConfig}
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

import React, { useState, useEffect, useMemo } from 'react';
import { useSearchParams } from 'react-router-dom';
import axios from '@/api/axios';
import { ADDED_TO, notApplied, recordNotApplied } from '@/api/notApplied';
import { useTranslation } from '../../../hooks/useTranslation';
import { useConfirm } from '@/components/ui/confirm-dialog';
import { useTableSort } from '@/hooks/useTableSort';
import TableActions from './TableActions';
import MobileCard from './MobileCard';
import SortableHeader, { ResetSortButton } from './SortableHeader';
import { Table, Td, Tr, Th, Thead, Tbody } from '@/components/ui/table';
import { FaPlus, FaWifi, FaLink, FaSync, FaSearch, FaTrash, FaNetworkWired } from 'react-icons/fa';
import type { ESPHomeApiConfig, RemoteDeviceEntity, RemoteDeviceProtocol, WLEDConfig } from '@/types/config';
import { CONFIG_SAVED_ELSEWHERE, addKind, ioSummary, mayReloadConfig, modulesToAdd, type CanNode } from '@/components/canNodes';
import { useAuth } from '@/hooks/useAuth';
import RopamImport from '../RopamImport';
import { protocolBadge, protocolLabel } from '../helpers/remoteProtocols';

/** A device offered for adding: from MQTT autodiscovery, or built here from
 *  an mDNS scan (ESPHome, WLED) or a CAN node. */
export interface AutodiscoveredDevice {
  id: string;
  name: string;
  protocol: string;
  device_type: string;
  outputs?: { id: string; name: string }[];
  covers?: { id: string; name: string }[];
  mqtt?: {
    outputs?: { id: string; name: string }[];
    covers?: { id: string; name: string }[];
  };
  /** Set for ESPHome devices (the mDNS scan fills only host and port). */
  esphome_api?: ESPHomeApiConfig;
  /** Set for WLED devices (the mDNS scan fills only host and port). */
  wled?: WLEDConfig;
}

/** A configured `remote_devices` entry. The UI also knows CAN devices,
 *  which the schema does not list as a protocol yet. */
export type RemoteDeviceRow = Omit<RemoteDeviceEntity, 'protocol'> & {
  protocol?: RemoteDeviceProtocol | 'can';
};

interface ManagedByDevice {
  id: string;
  name: string;
  serial: string;
}

interface RemoteDeviceTableProps {
  items: RemoteDeviceRow[];
  onEdit: (index: number) => void;
  onDelete: (index: number) => void;
  onAddFromDiscovery?: (device: AutodiscoveredDevice) => void;
  onUpdateItem?: (index: number, updatedItem: RemoteDeviceRow) => void;
}

const RemoteDeviceTable: React.FC<RemoteDeviceTableProps> = ({ items, onEdit, onDelete, onAddFromDiscovery, onUpdateItem }) => {
  const { t } = useTranslation();
  const [ask, confirmDialog] = useConfirm();
  const { isAdmin } = useAuth();
  const [, setSearchParams] = useSearchParams();
  const { sortConfig, toggleSort, resetSort, sortItems, isSorted } = useTableSort('remote_devices');
  const typeLabel = (type: string | undefined) =>
    type === 'boneio_black' ? 'boneIO Black'
      : type === 'esphome' ? 'ESPHome'
      : type === 'edge_input4' ? t('can.kind_edge_input4')
      : type === 'zigbee2mqtt' ? 'Zigbee2MQTT'
      : type || 'generic';
  const [autodiscoveredDevices, setAutodiscoveredDevices] = useState<AutodiscoveredDevice[]>([]);
  // Zigbee2MQTT bridges announcing themselves on the broker, not configured yet.
  const [zigbeeBridges, setZigbeeBridges] = useState<{ base_topic: string; online: boolean }[]>([]);
  const [addingBridge, setAddingBridge] = useState<string | null>(null);
  const [managedByDevices, setManagedByDevices] = useState<ManagedByDevice[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [discoveringIndex, setDiscoveringIndex] = useState<number | null>(null);
  const [scanningNetwork, setScanningNetwork] = useState(false);
  const [scannedEsphomeDevices, setScannedEsphomeDevices] = useState<{name: string; host: string; ip: string; port: number}[]>([]);
  const [scanningWled, setScanningWled] = useState(false);
  const [scannedWledDevices, setScannedWledDevices] = useState<{name: string; host: string; ip: string; port: number}[]>([]);
  const [scanningCan, setScanningCan] = useState(false);
  const [canEnabled, setCanEnabled] = useState(false);
  const [canNodes, setCanNodes] = useState<CanNode[]>([]);
  const [addingSerial, setAddingSerial] = useState<string | null>(null);
  const [removingDeviceId, setRemovingDeviceId] = useState<string | null>(null);

  // Fetch autodiscovered devices and managed_by devices
  useEffect(() => {
    const fetchAutodiscovered = async () => {
      setIsLoading(true);
      try {
        const { data } = await axios.get('/api/remote-devices/autodiscovered');
        setAutodiscoveredDevices(data.devices || []);
        setZigbeeBridges(Array.isArray(data.zigbee2mqtt) ? data.zigbee2mqtt : []);
      } catch (error) {
        console.error('Failed to fetch autodiscovered devices:', error);
      } finally {
        setIsLoading(false);
      }
    };

    const fetchManagedBy = async () => {
      try {
        const { data } = await axios.get('/api/remote-devices/managed-by');
        setManagedByDevices(data.devices || []);
      } catch (error) {
        console.error('Failed to fetch managed_by devices:', error);
      }
    };

    // Check if CAN module is enabled
    const checkCanEnabled = async () => {
      try {
        await axios.get('/api/can/nodes');
        setCanEnabled(true);
      } catch {
        setCanEnabled(false);
      }
    };

    fetchAutodiscovered();
    fetchManagedBy();
    checkCanEnabled();
    
    // Refresh every 30 seconds
    const interval = setInterval(() => {
      fetchAutodiscovered();
      fetchManagedBy();
    }, 30000);
    return () => clearInterval(interval);
  }, []);

  // Filter out devices that are already configured
  const configuredIds = new Set(items.map(item => item.id));
  const availableAutodiscovered = autodiscoveredDevices.filter(
    device => !configuredIds.has(device.id)
  );
  
  console.log('RemoteDeviceTable debug:', {
    autodiscoveredDevices,
    configuredIds: Array.from(configuredIds),
    availableAutodiscovered,
    items
  });

  /**
   * Remove an autodiscovered device and clear MQTT retained messages
   */
  const removeAutodiscoveredDevice = async (deviceId: string) => {
    const confirmMessage = t('remote_devices.remove_autodiscovered_confirm') || 
      'This will clear MQTT retained messages for this device. Continue?';
    
    const asked = await ask({
      title: t('remote_devices.remove_autodiscovered') || 'Remove',
      description: confirmMessage,
      danger: true,
    });
    if (!asked) return;

    setRemovingDeviceId(deviceId);
    try {
      await axios.delete(`/api/remote-devices/autodiscovered/${deviceId}`);
      // Refresh the autodiscovered devices list
      const { data } = await axios.get('/api/remote-devices/autodiscovered');
      setAutodiscoveredDevices(data.devices || []);
    } catch (error) {
      console.error('Failed to remove autodiscovered device:', error);
      alert('Failed to remove device. Please try again.');
    } finally {
      setRemovingDeviceId(null);
    }
  };

  /**
   * Scan network for ESPHome devices via mDNS
   */
  const scanEsphomeNetwork = async () => {
    setScanningNetwork(true);
    setScannedEsphomeDevices([]);
    try {
      const { data } = await axios.get('/api/remote-devices/scan-esphome?timeout=3');
      setScannedEsphomeDevices(data.devices || []);
    } catch (error) {
      console.error('Failed to scan ESPHome network:', error);
    } finally {
      setScanningNetwork(false);
    }
  };

  /**
   * Add a found Edge Input 4 or slave Black: the server writes the device and
   * its inputs, then the page reloads its configuration.
   */
  const addCanModule = async (node: CanNode) => {
    if (!(await mayReloadConfig())) return;
    const serial = node.serial;
    setAddingSerial(serial);
    try {
      const { data } = await axios.post('/api/remote-devices/add-discovered', { kind: addKind(node), serial });
      window.dispatchEvent(new Event(CONFIG_SAVED_ELSEWHERE));
      recordNotApplied(ADDED_TO, notApplied(ADDED_TO, data));
      await scanCanNodes();
    } catch (error) {
      console.error('Failed to add CAN device:', error);
    } finally {
      setAddingSerial(null);
    }
  };

  /** Add a found Zigbee2MQTT bridge: the server writes it, the page reloads. */
  const addZigbeeBridge = async (baseTopic: string) => {
    if (!(await mayReloadConfig())) return;
    setAddingBridge(baseTopic);
    try {
      const { data } = await axios.post('/api/remote-devices/add-discovered', { kind: 'zigbee2mqtt', base_topic: baseTopic });
      window.dispatchEvent(new Event(CONFIG_SAVED_ELSEWHERE));
      recordNotApplied(ADDED_TO, notApplied(ADDED_TO, data));
      setZigbeeBridges((bridges) => bridges.filter((b) => b.base_topic !== baseTopic));
    } catch (error) {
      console.error('Failed to add Zigbee2MQTT bridge:', error);
      alert(t('remote_devices.zigbee_add_failed'));
    } finally {
      setAddingBridge(null);
    }
  };

  /**
   * Edge Input 4 modules and slave Blacks the CAN master knows.
   */
  const scanCanNodes = async () => {
    setScanningCan(true);
    setCanNodes([]);
    try {
      const { data } = await axios.get('/api/can/nodes');
      setCanNodes(data.nodes || []);
    } catch (error) {
      // CAN may be disabled - silently ignore
      console.debug('CAN nodes not available:', error);
    } finally {
      setScanningCan(false);
    }
  };

  /**
   * Scan network for WLED devices via mDNS
   */
  const scanWledNetwork = async () => {
    setScanningWled(true);
    setScannedWledDevices([]);
    try {
      const { data } = await axios.get('/api/remote-devices/scan-wled?timeout=3');
      setScannedWledDevices(data.devices || []);
    } catch (error) {
      console.error('Failed to scan WLED network:', error);
    } finally {
      setScanningWled(false);
    }
  };

  /**
   * Discover entities for an ESPHome device
   */
  const discoverEsphomeEntities = async (index: number, item: RemoteDeviceRow) => {
    const esphomeConfig = item?.esphome_api;
    if (!esphomeConfig?.host) {
      console.error('No host configured for ESPHome device');
      return;
    }

    setDiscoveringIndex(index);
    try {
      const { data: result } = await axios.post('/api/remote-devices/discover-esphome', {
        host: esphomeConfig.host,
        port: esphomeConfig.port || 6053,
        password: esphomeConfig.password || '',
        encryption_key: esphomeConfig.encryption_key || '',
      });
      
      // Update the item with discovered entities
      const updatedItem = {
        ...item,
        esphome_api: {
          ...esphomeConfig,
          switches: result.switches || [],
          lights: result.lights || [],
          covers: result.covers || [],
        },
      };
      
      onUpdateItem?.(index, updatedItem);
    } catch (error) {
      console.error('ESPHome discovery failed:', error);
    } finally {
      setDiscoveringIndex(null);
    }
  };

  /**
   * Get entity counts for an ESPHome device
   */
  const getEsphomeEntityCounts = (item: RemoteDeviceRow) => {
    const esphome = item?.esphome_api;
    if (!esphome) return null;
    const switches = esphome.switches?.length || 0;
    const lights = esphome.lights?.length || 0;
    const covers = esphome.covers?.length || 0;
    return { switches, lights, covers, total: switches + lights + covers };
  };

  // Edge Input 4 modules not in remote_devices yet
  const availableCanNodes = modulesToAdd(canNodes);

  // Build set of configured hosts/IPs for WLED and ESPHome duplicate detection
  const configuredHosts = new Set<string>();
  for (const item of items) {
    // WLED hosts
    const wledHost = item.wled?.host;
    if (wledHost) configuredHosts.add(wledHost.toLowerCase());
    // ESPHome hosts
    const esphomeHost = item.esphome_api?.host;
    if (esphomeHost) configuredHosts.add(esphomeHost.toLowerCase());
  }

  // Filter out already-configured WLED devices (match by host or IP)
  const availableWledDevices = scannedWledDevices.filter(device => {
    const hostLower = (device.host || '').toLowerCase();
    const ipLower = (device.ip || '').toLowerCase();
    return !configuredHosts.has(hostLower) && !configuredHosts.has(ipLower);
  });

  // Filter out already-configured ESPHome devices (match by host or IP)
  const availableEsphomeDevices = scannedEsphomeDevices.filter(device => {
    const hostLower = (device.host || '').toLowerCase();
    const ipLower = (device.ip || '').toLowerCase();
    return !configuredHosts.has(hostLower) && !configuredHosts.has(ipLower);
  });

  // Check if we have any discovered devices (BoneIO, ESPHome, WLED, or CAN)
  const hasDiscoveredDevices = availableAutodiscovered.length > 0 || availableEsphomeDevices.length > 0 || availableWledDevices.length > 0 || availableCanNodes.length > 0;
  // A found bridge is listed above the table, so it counts as something found too.
  const foundAnything = hasDiscoveredDevices || zigbeeBridges.length > 0;
  const totalDiscovered = availableAutodiscovered.length + availableEsphomeDevices.length + availableWledDevices.length + availableCanNodes.length + zigbeeBridges.length;

  // Sort configured devices
  const indexedItems = useMemo(() =>
    items.map((item, index) => ({ item, originalIndex: index })),
    [items]
  );

  const sortedItems = useMemo(() => {
    return sortItems(indexedItems, {
      id: (item) => (item.id || '').toLowerCase(),
      name: (item) => (item.name || '').toLowerCase(),
      protocol: (item) => (item.protocol || 'mqtt').toLowerCase(),
      device_type: (item) => (item.device_type || '').toLowerCase(),
    });
  }, [indexedItems, sortItems]);

  return (
    <div className="space-y-6">
      {confirmDialog}
      {/* Autodiscovered devices section - includes both BoneIO and ESPHome */}
      <div className="bg-base-200 rounded-lg p-4">
        <div className="flex flex-wrap items-center gap-2 mb-3">
          <FaWifi className="text-success" />
          <h3 className="font-semibold">{t('remote_devices.autodiscovered_title')}</h3>
          {totalDiscovered > 0 && (
            <span className="badge badge-success badge-sm">{totalDiscovered}</span>
          )}
          <div className="grow" />
          <div className="flex flex-wrap gap-2">
            {/* The dialog belongs to the screen under this table, which opens it for this address. */}
            {isAdmin && (
              <button
                type="button"
                className="btn btn-outline btn-sm"
                onClick={() => setSearchParams({ add: 'boneio_api' }, { replace: true })}
              >
                {t('pair_controller.button')}
              </button>
            )}
            <RopamImport />
            <button
              className="btn btn-sm btn-secondary gap-1"
              onClick={scanEsphomeNetwork}
              disabled={scanningNetwork}
              title={t('remote_devices.scan_network') || 'Scan for ESPHome devices'}
            >
              {scanningNetwork ? <span className="loading loading-spinner loading-xs" /> : <FaSearch className="w-3 h-3" />}
              {scanningNetwork ? (t('remote_devices.scanning') || 'Scanning...') : (t('remote_devices.scan_esphome') || 'Scan ESPHome')}
            </button>
            <button
              className="btn btn-sm btn-accent gap-1"
              onClick={scanWledNetwork}
              disabled={scanningWled}
              title={t('remote_devices.scan_wled') || 'Scan for WLED devices'}
            >
              {scanningWled ? <span className="loading loading-spinner loading-xs" /> : <FaSearch className="w-3 h-3" />}
              {scanningWled ? (t('remote_devices.scanning') || 'Scanning...') : (t('remote_devices.scan_wled') || 'Scan WLED')}
            </button>
            {canEnabled && (
              <button
                className="btn btn-sm btn-warning gap-1"
                onClick={scanCanNodes}
                disabled={scanningCan}
                title={t('remote_devices.scan_can') || 'Scan CAN bus'}
              >
                {scanningCan ? <span className="loading loading-spinner loading-xs" /> : <FaNetworkWired className="w-3 h-3" />}
                {scanningCan ? (t('remote_devices.scanning') || 'Scanning...') : (t('remote_devices.scan_can') || 'Scan CAN')}
              </button>
            )}
          </div>
        </div>
        <p className="text-sm text-base-content/70 mb-3">
          {t('remote_devices.autodiscovered_hint')}
        </p>

        {zigbeeBridges.map((bridge) => (
          <div key={bridge.base_topic} className="flex flex-wrap items-center gap-2 bg-base-100 rounded-lg p-3 mb-2">
            <span className="font-medium text-sm">Zigbee2MQTT</span>
            <span className="text-xs font-mono text-base-content/60">{bridge.base_topic}</span>
            <span className="badge badge-sm badge-info">Zigbee</span>
            <div className="grow" />
            <button
              className="btn btn-success btn-sm gap-1"
              onClick={() => void addZigbeeBridge(bridge.base_topic)}
              disabled={addingBridge === bridge.base_topic}
            >
              <FaPlus className="w-3 h-3" />
              {t('remote_devices.add')}
            </button>
          </div>
        ))}
        
        {(isLoading || scanningNetwork || scanningCan) && !foundAnything && (
          <div className="flex items-center gap-2 text-base-content/50 py-4">
            <span className="loading loading-spinner loading-sm"></span>
            {t('remote_devices.scanning')}
          </div>
        )}

        {hasDiscoveredDevices && (
          <>
            {/* Mobile cards */}
            <div className="sm:hidden space-y-2">
              {availableAutodiscovered.map((device) => (
                <div key={device.id} className="card card-compact bg-base-100 shadow-sm">
                  <div className="card-body p-3">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0 flex-1">
                        <div className="font-medium text-sm truncate">{device.name || device.id}</div>
                        <div className="text-xs text-base-content/60 font-mono truncate">{device.id}</div>
                      </div>
                      <div className="flex items-center gap-1 shrink-0">
                        <button
                          className="btn btn-success btn-sm gap-1"
                          onClick={() => onAddFromDiscovery?.(device)}
                        >
                          <FaPlus className="w-3 h-3" />
                          {t('remote_devices.add')}
                        </button>
                        <button
                          className={`btn btn-error btn-sm btn-square ${removingDeviceId === device.id ? 'loading' : ''}`}
                          onClick={() => removeAutodiscoveredDevice(device.id)}
                          disabled={removingDeviceId === device.id}
                        >
                          <FaTrash className="w-3 h-3" />
                        </button>
                      </div>
                    </div>
                    <div className="flex flex-wrap gap-1 mt-1">
                      <span className="badge badge-primary badge-sm">MQTT</span>
                      <span className="badge badge-outline badge-sm">{(device.mqtt?.outputs ?? device.outputs)?.length || 0} out</span>
                      <span className="badge badge-outline badge-sm">{(device.mqtt?.covers ?? device.covers)?.length || 0} cov</span>
                    </div>
                  </div>
                </div>
              ))}
              {availableEsphomeDevices.map((device, idx) => (
                <div key={`esphome-${idx}`} className="card card-compact bg-base-100 shadow-sm">
                  <div className="card-body p-3">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0 flex-1">
                        <div className="font-medium text-sm truncate">{device.name}</div>
                        <div className="text-xs text-base-content/60 font-mono truncate">{device.host}</div>
                        {device.ip && device.ip !== device.host && (
                          <div className="text-xs text-base-content/40">IP: {device.ip}</div>
                        )}
                      </div>
                      <button
                        className="btn btn-success btn-sm gap-1 shrink-0"
                        onClick={() => onAddFromDiscovery?.({
                          id: device.name.toLowerCase().replace(/[^a-z0-9]/g, '_'),
                          name: device.name,
                          protocol: 'esphome_api',
                          device_type: 'esphome',
                          outputs: [],
                          covers: [],
                          esphome_api: { host: device.host, port: device.port }
                        })}
                      >
                        <FaPlus className="w-3 h-3" />
                        {t('remote_devices.add')}
                      </button>
                    </div>
                    <div className="flex flex-wrap gap-1 mt-1">
                      <span className="badge badge-secondary badge-sm">ESPHome</span>
                      <span className="text-xs opacity-60">:{device.port}</span>
                    </div>
                  </div>
                </div>
              ))}
              {availableWledDevices.map((device, idx) => (
                <div key={`wled-${idx}`} className="card card-compact bg-base-100 shadow-sm">
                  <div className="card-body p-3">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0 flex-1">
                        <div className="font-medium text-sm truncate">{device.name}</div>
                        <div className="text-xs text-base-content/60 font-mono truncate">{device.host}</div>
                        {device.ip && device.ip !== device.host && (
                          <div className="text-xs text-base-content/40">IP: {device.ip}</div>
                        )}
                      </div>
                      <button
                        className="btn btn-success btn-sm gap-1 shrink-0"
                        onClick={() => onAddFromDiscovery?.({
                          id: device.name.toLowerCase().replace(/[^a-z0-9]/g, '_'),
                          name: device.name,
                          protocol: 'wled',
                          device_type: 'wled',
                          outputs: [],
                          covers: [],
                          wled: { host: device.host, port: device.port }
                        })}
                      >
                        <FaPlus className="w-3 h-3" />
                        {t('remote_devices.add')}
                      </button>
                    </div>
                    <div className="flex flex-wrap gap-1 mt-1">
                      <span className="badge badge-accent badge-sm">WLED</span>
                      <span className="text-xs opacity-60">:{device.port}</span>
                    </div>
                  </div>
                </div>
              ))}
              {/* CAN nodes - mobile */}
              {availableCanNodes.map((node) => (
                <div key={`can-${node.node_id}`} className="card card-compact bg-base-100 shadow-sm">
                  <div className="card-body p-3">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0 flex-1">
                        <div className="font-medium text-sm truncate">{node.kind === 'black' ? 'boneIO Black' : 'Edge Input 4'}</div>
                        <div className="text-xs text-base-content/60 font-mono truncate">
                          S/N: {node.serial} | Node {node.node_id}
                        </div>
                      </div>
                      <button
                        className="btn btn-success btn-sm gap-1 shrink-0"
                        onClick={() => addCanModule(node)}
                        disabled={addingSerial !== null}
                        aria-busy={addingSerial === node.serial}
                      >
                        <FaPlus className="w-3 h-3" />
                        {t('can.add_module')}
                      </button>
                    </div>
                    <div className="flex flex-wrap gap-1 mt-1">
                      <span className="badge badge-warning badge-sm">CAN</span>
                      <span className={`badge badge-sm ${node.online ? 'badge-success' : 'badge-error'}`}>
                        {node.online ? node.nmt_state : 'OFFLINE'}
                      </span>
                      {ioSummary(node) && <span className="badge badge-outline badge-sm">{ioSummary(node)}</span>}
                    </div>
                  </div>
                </div>
              ))}
            </div>

            {/* Desktop table */}
            <div className="hidden sm:block overflow-x-auto">
              <Table className="table table-zebra w-full">
                <Thead>
                  <Tr>
                    <Th>{t('remote_devices.device_id')}</Th>
                    <Th>{t('remote_devices.device_name')}</Th>
                    <Th>{t('remote_devices.protocol')}</Th>
                    <Th>{t('remote_devices.outputs')}/{t('remote_devices.covers')}</Th>
                    <Th>{t('outputs.actions')}</Th>
                  </Tr>
                </Thead>
                <Tbody>
                  {/* BoneIO Black autodiscovered devices */}
                  {availableAutodiscovered.map((device) => (
                    <Tr key={device.id} className="hover:bg-base-300">
                      <Td className="font-mono">{device.id}</Td>
                      <Td>{device.name || device.id}</Td>
                      <Td>
                        <span className="badge badge-primary badge-sm">MQTT</span>
                      </Td>
                      <Td>
                        <span className="badge badge-outline badge-sm mr-1">
                          {(device.mqtt?.outputs ?? device.outputs)?.length || 0} out
                        </span>
                        <span className="badge badge-outline badge-sm">
                          {(device.mqtt?.covers ?? device.covers)?.length || 0} cov
                        </span>
                      </Td>
                      <Td>
                        <div className="flex gap-1">
                          <button
                            className="btn btn-success btn-sm gap-1"
                            onClick={() => onAddFromDiscovery?.(device)}
                            title={t('remote_devices.add_from_discovery')}
                          >
                            <FaPlus className="w-3 h-3" />
                            {t('remote_devices.add')}
                          </button>
                          <button
                            className={`btn btn-error btn-sm gap-1 ${removingDeviceId === device.id ? 'loading' : ''}`}
                            onClick={() => removeAutodiscoveredDevice(device.id)}
                            disabled={removingDeviceId === device.id}
                            title={t('remote_devices.remove_autodiscovered') || 'Remove'}
                          >
                            <FaTrash className="w-3 h-3" />
                          </button>
                        </div>
                      </Td>
                    </Tr>
                  ))}
                  {/* ESPHome scanned devices */}
                  {availableEsphomeDevices.map((device, idx) => (
                    <Tr key={`esphome-${idx}`} className="hover:bg-base-300">
                      <Td className="font-mono text-xs">
                        <div className="flex flex-col">
                          <span>{device.host}</span>
                          {device.ip && device.ip !== device.host && (
                            <span className="text-xs opacity-50">IP: {device.ip}</span>
                          )}
                        </div>
                      </Td>
                      <Td>{device.name}</Td>
                      <Td>
                        <span className="badge badge-secondary badge-sm">ESPHome</span>
                      </Td>
                      <Td>
                        <span className="text-xs opacity-60">:{device.port}</span>
                      </Td>
                      <Td>
                        <button
                          className="btn btn-success btn-sm gap-1"
                          onClick={() => onAddFromDiscovery?.({
                            id: device.name.toLowerCase().replace(/[^a-z0-9]/g, '_'),
                            name: device.name,
                            protocol: 'esphome_api',
                            device_type: 'esphome',
                            outputs: [],
                            covers: [],
                            // Pass ESPHome specific data - use hostname (mDNS) instead of IP for stability
                            esphome_api: {
                              host: device.host,
                              port: device.port,
                            }
                          })}
                          title={t('remote_devices.add_from_discovery')}
                        >
                          <FaPlus className="w-3 h-3" />
                          {t('remote_devices.add')}
                        </button>
                      </Td>
                    </Tr>
                  ))}
                  {/* WLED scanned devices */}
                  {availableWledDevices.map((device, idx) => (
                    <Tr key={`wled-${idx}`} className="hover:bg-base-300">
                      <Td className="font-mono text-xs">
                        <div className="flex flex-col">
                          <span>{device.host}</span>
                          {device.ip && device.ip !== device.host && (
                            <span className="text-xs opacity-50">IP: {device.ip}</span>
                          )}
                        </div>
                      </Td>
                      <Td>{device.name}</Td>
                      <Td>
                        <span className="badge badge-accent badge-sm">WLED</span>
                      </Td>
                      <Td>
                        <span className="text-xs opacity-60">:{device.port}</span>
                      </Td>
                      <Td>
                        <button
                          className="btn btn-success btn-sm gap-1"
                          onClick={() => onAddFromDiscovery?.({
                            id: device.name.toLowerCase().replace(/[^a-z0-9]/g, '_'),
                            name: device.name,
                            protocol: 'wled',
                            device_type: 'wled',
                            outputs: [],
                            covers: [],
                            wled: {
                              host: device.host,
                              port: device.port,
                            }
                          })}
                          title={t('remote_devices.add_from_discovery')}
                        >
                          <FaPlus className="w-3 h-3" />
                          {t('remote_devices.add')}
                        </button>
                      </Td>
                    </Tr>
                  ))}
                  {/* CAN nodes - desktop */}
                  {availableCanNodes.map((node) => (
                    <Tr key={`can-${node.node_id}`} className="hover:bg-base-300">
                      <Td className="font-mono text-xs">
                        <div className="flex flex-col">
                          <span>S/N: {node.serial}</span>
                          <span className="text-xs opacity-50">Node {node.node_id}</span>
                        </div>
                      </Td>
                      <Td>{node.kind === 'black' ? 'boneIO Black' : 'Edge Input 4'}</Td>
                      <Td>
                        <div className="flex items-center gap-1">
                          <span className="badge badge-warning badge-sm">CAN</span>
                          <span className={`badge badge-sm ${node.online ? 'badge-success' : 'badge-error'}`}>
                            {node.online ? node.nmt_state : 'OFFLINE'}
                          </span>
                        </div>
                      </Td>
                      <Td>
                        {ioSummary(node) && <span className="badge badge-outline badge-sm">{ioSummary(node)}</span>}
                      </Td>
                      <Td>
                        <button
                          className="btn btn-success btn-sm gap-1"
                          onClick={() => addCanModule(node)}
                          disabled={addingSerial !== null}
                          aria-busy={addingSerial === node.serial}
                          title={t('remote_devices.add_from_discovery')}
                        >
                          <FaPlus className="w-3 h-3" />
                          {t('can.add_module')}
                        </button>
                      </Td>
                    </Tr>
                  ))}
                </Tbody>
              </Table>
            </div>
          </>
        )}

        {!isLoading && !scanningNetwork && !scanningWled && !scanningCan && !foundAnything && (
          <p className="text-sm text-base-content/50 py-2">
            {t('remote_devices.no_discovered') || 'No devices discovered. boneIO devices appear automatically, click "Scan ESPHome", "Scan WLED" or "Scan CAN" to find devices.'}
          </p>
        )}
      </div>

      {/* Configured devices section */}
      {isSorted && (
        <div className="flex justify-end">
          <ResetSortButton isSorted={isSorted} onReset={resetSort} />
        </div>
      )}
      {/* Mobile card view */}
      <div className="sm:hidden space-y-2">
        {sortedItems.map(({ item, originalIndex: index }) => {
          const deviceTypeLabel = typeLabel(item.device_type);

          return (
            <MobileCard
              key={index}
              title={item.name || item.id || '-'}
              subtitle={item.id || undefined}
              onEdit={() => onEdit(index)}
              onDelete={() => onDelete(index)}
              extraActions={item.protocol === 'esphome_api' ? (
                <button
                  className={`btn btn-xs btn-secondary ${discoveringIndex === index ? 'loading' : ''}`}
                  onClick={() => discoverEsphomeEntities(index, item)}
                  disabled={discoveringIndex === index}
                  title={t('remote_devices.discover_entities') || 'Discover Entities'}
                >
                  {discoveringIndex !== index && <FaSync className="w-3 h-3" />}
                  {(() => {
                    const counts = getEsphomeEntityCounts(item);
                    if (counts && counts.total > 0) {
                      return <span className="badge badge-xs badge-success ml-1">{counts.total}</span>;
                    }
                    return null;
                  })()}
                </button>
              ) : undefined}
              fields={[
                { label: t('remote_devices.protocol'), value: <span className={`badge badge-xs ${protocolBadge(item.protocol)}`}>{protocolLabel(item.protocol)}</span> },
                { label: t('remote_devices.device_type'), value: <span className="badge badge-outline badge-xs">{deviceTypeLabel}</span> },
              ]}
            />
          );
        })}
      </div>

      {/* Desktop table view */}
      <div className="hidden sm:block overflow-x-auto">
        <Table className="table table-zebra w-full">
          <Thead>
            <Tr>
              <SortableHeader column="id" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('remote_devices.device_id')}</SortableHeader>
              <SortableHeader column="name" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('remote_devices.device_name')}</SortableHeader>
              <SortableHeader column="protocol" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('remote_devices.protocol')}</SortableHeader>
              <SortableHeader column="device_type" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('remote_devices.device_type')}</SortableHeader>
              <Th>{t('outputs.actions')}</Th>
            </Tr>
          </Thead>
          <Tbody>
            {sortedItems.map(({ item, originalIndex: index }) => (
              <Tr key={index}>
                <Td className="font-mono">{item.id || '-'}</Td>
                <Td>{item.name || '-'}</Td>
                <Td>
                  <span className={`badge badge-sm whitespace-nowrap ${protocolBadge(item.protocol)}`}>{protocolLabel(item.protocol)}</span>
                </Td>
                <Td>
                  <span className="badge badge-outline badge-sm">
                    {typeLabel(item.device_type)}
                  </span>
                </Td>
                <Td>
                  <div className="flex items-center gap-2">
                    {/* Discover button for ESPHome devices */}
                    {item.protocol === 'esphome_api' && (
                      <button
                        className={`btn btn-xs btn-secondary ${discoveringIndex === index ? 'loading' : ''}`}
                        onClick={() => discoverEsphomeEntities(index, item)}
                        disabled={discoveringIndex === index}
                        title={t('remote_devices.discover_entities') || 'Discover Entities'}
                      >
                        {discoveringIndex !== index && <FaSync className="w-3 h-3" />}
                        {(() => {
                          const counts = getEsphomeEntityCounts(item);
                          if (counts && counts.total > 0) {
                            return (
                              <span className="badge badge-xs badge-success ml-1">
                                {counts.total}
                              </span>
                            );
                          }
                          return null;
                        })()}
                      </button>
                    )}
                    <TableActions
                      onEdit={() => onEdit(index)}
                      onDelete={() => onDelete(index)}
                      editTitle={t('remote_devices.edit')}
                      deleteTitle={t('remote_devices.delete')}
                    />
                  </div>
                </Td>
              </Tr>
            ))}
          </Tbody>
        </Table>
      </div>

      {/* Managed by section - shows which devices manage this boneIO */}
      {managedByDevices.length > 0 && (
        <div className="bg-base-200 rounded-lg p-4 mt-6">
          <div className="flex items-center gap-2 mb-3">
            <FaLink className="text-info" />
            <h3 className="font-semibold">{t('remote_devices.managed_by_title')}</h3>
            <span className="badge badge-info badge-sm">{managedByDevices.length}</span>
          </div>
          <p className="text-sm text-base-content/70 mb-3">
            {t('remote_devices.managed_by_hint')}
          </p>
          <div className="overflow-x-auto">
            <Table className="table table-zebra w-full">
              <Thead>
                <Tr>
                  <Th>{t('remote_devices.device_name')}</Th>
                  <Th>{t('remote_devices.serial')}</Th>
                </Tr>
              </Thead>
              <Tbody>
                {managedByDevices.map((device) => (
                  <Tr key={device.serial} className="hover:bg-base-300">
                    <Td>{device.name || device.id}</Td>
                    <Td className="font-mono text-sm">{device.serial}</Td>
                  </Tr>
                ))}
              </Tbody>
            </Table>
          </div>
        </div>
      )}
    </div>
  );
};

export default RemoteDeviceTable;

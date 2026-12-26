import { useState, useEffect, useCallback } from 'react';
import { useAuth } from './useAuth';
import { useAppInit } from '@/contexts/AppInitContext';
import { getBasePath } from '../api/basePath';

// State models matching Python Pydantic models

export interface InputState {
  name: string;
  state: string;
  type: string;
  pin: string;
  timestamp: number;
  boneio_input: string;
  area: string | null;
  remote?: boolean;
}

export interface InputEvent {
  event_type: 'input';
  entity_id: string;
  click_type: string;
  duration: number | null;
  state: InputState;
}

export interface OutputState {
  id: string;
  name: string;
  state: string;
  type: string;
  expander_id: string | null;
  pin: number;
  timestamp: number | null;
  area: string | null;
  interlock_groups: string[];
  // Adjustable duration fields (optional, only when feature is enabled)
  adjustable_duration?: boolean;
  adjustable_duration_value?: number | null;
  duration_min?: number | null;
  duration_max?: number | null;
  duration_unit?: string | null;
  // Remote output flag
  remote?: boolean;
  /** "<device_id>/<output_id>" of the device entity a remote output drives. */
  remote_target?: string | null;
  // Brightness (0-255) for dimmable remote lights
  brightness?: number | null;
}

export interface OutputEvent {
  event_type: 'output';
  entity_id: string;
  state: OutputState;
}

export interface CoverState {
  id: string;
  name: string;
  state: string;
  position: number;
  current_operation: string;
  timestamp: number | null;
  tilt: number;  // Tilt position (0-100)
  kind: string;
  /** True when this cover belongs to a remote device (ESPHome/MQTT). */
  remote?: boolean;
  /** Area/zone assigned to this cover. */
  area?: string;
  /** "<device_id>/<cover_id>" of the device entity a remote cover drives. */
  remote_target?: string | null;
  /** Ids of the covers a cover group drives; absent on a plain cover. */
  members?: string[] | null;
  /** False while a remote cover's device or every member of a group is out of reach. */
  available?: boolean | null;
  /** False for a remote cover that only opens, closes and stops; absent when its device does not say. */
  supports_position?: boolean | null;
}

export interface CoverEvent {
  event_type: 'cover';
  entity_id: string;
  state: CoverState;
}

export interface SensorState {
  id: string;
  name: string;
  state: number | string | null;
  unit: string | null;
  timestamp: number | null;
  attributes?: Record<string, number | string | boolean | null> | null;
}

export interface ModbusDeviceState {
  id: string;
  name: string;
  state: number | string | null;
  unit: string | null;
  timestamp: number | null;
  device_group: string;
  coordinator_id: string;  // Coordinator ID for API calls
  entity_type?: string | null;  // 'select', 'switch', 'sensor', 'writeable_sensor', 'writeable_sensor_discrete', etc.
  x_mapping?: Record<string, string> | null;  // Value mapping for select/switch (e.g., {"1": "Auto", "2": "Cool"})
  payload_on?: string | null;  // For switch entities
  payload_off?: string | null;  // For switch entities
  step?: number | null;  // Step value for numeric inputs
  min?: number | null;  // Lowest value a numeric input accepts
  max?: number | null;  // Highest value a numeric input accepts
  custom_label?: string | null;  // User-defined custom label from YAML config
  area?: string | null;  // Area id of the device the entity belongs to
  confirm?: boolean;  // The panel asks before a write to this entity
}

export interface SensorEvent {
  event_type: 'sensor';
  entity_id: string;
  state: SensorState;
}

export interface ModbusDeviceEvent {
  event_type: 'modbus_device';
  entity_id: string;
  state: ModbusDeviceState;
}

/** A Modbus device started or stopped failing to read. `entity_id` is its
 * coordinator id. */
export interface ModbusStatusEvent {
  event_type: 'modbus_status';
  entity_id: string;
  failing: boolean;
}

export interface GroupState {
  id: string;
  name: string;
  state: string;
  type: string;
  timestamp: number | null;
  /** Area/zone assigned to this group. */
  area?: string | null;
}

export interface GroupEvent {
  event_type: 'group';
  entity_id: string;
  state: GroupState;
}

/** A schedule as the running controller sees it. Mirrors
 * `boneio/models/state.py::ScheduleState`. */
export interface ScheduleWsState {
  id: string;
  name: string;
  enabled: boolean;
  config_enabled?: boolean | null;
  actions: number;
  next_fire: string | null;
  last_fire: string | null;
  last_outcome: string | null;
  last_error: string | null;
  last_duration_ms: number | null;
  history: {
    at: string;
    source: string;
    outcome: string;
    actions: number;
    duration_ms: number;
    error: string | null;
  }[];
}

export interface ScheduleEvent {
  event_type: 'schedule';
  entity_id: string;
  state: ScheduleWsState;
}

export interface ConfigReloadEvent {
  event_type: 'config_reload';
  sections: string[];
  /**
   * False when only the stored configuration is new: at the start of a reload,
   * and for a change that waits for a restart. True at the end of a reload, and
   * for a change that runs without one; every state follows then.
   */
  done?: boolean;
}

export interface StartupStatusEvent {
  event_type: 'startup_status';
  status: string;
  message: string;
  complete: boolean;
}

/** Every state has been sent: the end of a resync, or of the push after a reload. */
export interface StatesSentEvent {
  event_type: 'states_sent';
}

/** The areas of a connected Home Assistant changed: read GET /api/native/areas again. */
export interface ClientAreasEvent {
  event_type: 'client_areas';
}

/** An alarm about the controller itself that stands: its supply is too low, or it overheats. */
export interface ControllerAlarm {
  /** `supply_alert` or `overheat_alert`. */
  id: string;
  /** Volts, or °C whatever unit the sensor is shown in. */
  value: number;
  threshold: number;
  /** When it rose, by a clock of the controller's own: tells one rise from another, no time of day. */
  raised_at: number;
  /** The sensor that measured it, for overheating. */
  sensor_id?: string | null;
}

/** Every alarm about the controller itself that stands now: on each change, and with every resync. */
export interface ControllerAlarmsEvent {
  event_type: 'controller_alarms';
  alarms: ControllerAlarm[];
}

export type StateUpdate = InputEvent | OutputEvent | SensorEvent | CoverEvent | ModbusDeviceEvent | ModbusStatusEvent | GroupEvent | ScheduleEvent | ConfigReloadEvent | StartupStatusEvent | StatesSentEvent | ClientAreasEvent | ControllerAlarmsEvent;

// Type guards

export function isInputEvent(data: StateUpdate): data is InputEvent {
  return data.event_type === 'input';
}

export function isOutputEvent(data: StateUpdate): data is OutputEvent {
  return data.event_type === 'output';
}

export function isCoverEvent(data: StateUpdate): data is CoverEvent {
  return data.event_type === 'cover';
}

export function isSensorEvent(data: StateUpdate): data is SensorEvent {
  return data.event_type === 'sensor';
}

export function isModbusDeviceEvent(data: StateUpdate): data is ModbusDeviceEvent {
  return data.event_type === 'modbus_device';
}

export function isModbusStatusEvent(data: StateUpdate): data is ModbusStatusEvent {
  return data.event_type === 'modbus_status';
}

export function isGroupEvent(data: StateUpdate): data is GroupEvent {
  return data.event_type === 'group';
}

export function isScheduleEvent(data: StateUpdate): data is ScheduleEvent {
  return data.event_type === 'schedule';
}

export function isConfigReloadEvent(data: StateUpdate): data is ConfigReloadEvent {
  return data.event_type === 'config_reload';
}

export function isStartupStatusEvent(data: StateUpdate): data is StartupStatusEvent {
  return data.event_type === 'startup_status';
}

// Singleton WebSocket instance and listeners
let globalWs: WebSocket | null = null;
let globalMessageListeners = new Set<(message: StateUpdate) => void>();
let globalConnectionStateListeners = new Set<(connected: boolean) => void>();
let globalConnecting = false;
let globalPingInterval: number | null = null;
let globalReconnectAttempts = 0;
let globalReconnectTimeout: number | null = null;
const MAX_RECONNECT_ATTEMPTS = 30;
const INITIAL_RECONNECT_DELAY = 1000; // Start with 1 second
const MAX_RECONNECT_DELAY = 30000; // Max 30 seconds
const PING_INTERVAL = 15000; // 15 seconds - shorter for mobile browsers
let activeConnections = 0;

/**
 * Set while the socket is down because something asked for it to be down —
 * signing out, or a 401 — as opposed to the link dropping.
 *
 * Without it the reconnect loop treats a deliberate close like a network
 * blip and dials straight back. Two things then go wrong: after a real sign
 * out it retries forever against a server that will refuse it, and after a
 * 401 it re-opens while the app still considers itself signed out — so the
 * state burst that arrives is dropped, and the socket is then already OPEN
 * when the user signs in, which is the one case the connect effect skips.
 */
let globalSuspended = false;
let globalIsConnected = false;

/**
 * Subscribe directly to global WebSocket messages without using the useWebSocket hook.
 * Use this for components that need to listen but should not affect the connection lifecycle.
 */
export const addGlobalMessageListener = (callback: (message: StateUpdate) => void) => {
  globalMessageListeners.add(callback);
  return () => {
    globalMessageListeners.delete(callback);
  };
};

/**
 * Tear down the socket and everything that belongs to it.
 *
 * Deliberately does NOT touch the listener registries or the consumer count.
 * Those belong to the components that registered them, and this is called
 * while they are still mounted — on sign-out, and from the axios interceptor
 * on any 401.
 *
 * Clearing them here is what made signing in show an empty controller until
 * the page was reloaded. The message listener is subscribed once on mount
 * from an effect with stable dependencies, exactly so it can never miss a
 * frame; wiping the set behind its back meant it never re-subscribed, so
 * after the next connect all 232 state frames arrived and were dropped
 * because nobody was listening. F5 "fixed" it by remounting the component.
 *
 * Nothing is lost by leaving them: a listener only forwards to a handler ref
 * that the app nulls out while signed out, so an unwanted frame is already
 * ignored a layer up — where the component, not this module, decides.
 */
export const closeWebSocket = () => {
  if (globalWs) {
    globalWs.close();
    globalWs = null;
  }
  if (globalPingInterval) {
    clearInterval(globalPingInterval);
    globalPingInterval = null;
  }
  if (globalReconnectTimeout) {
    clearTimeout(globalReconnectTimeout);
    globalReconnectTimeout = null;
  }
  globalConnecting = false;
  globalReconnectAttempts = 0;
  globalIsConnected = false;
  globalSuspended = true;
};

const notifyConnectionState = (connected: boolean) => {
  globalIsConnected = connected;
  globalConnectionStateListeners.forEach((listener) => {
    try {
      listener(connected);
    } catch (e) {
      console.error('Error in connection state listener:', e);
    }
  });
};

// Request full state resync from server via WebSocket
export const requestStateResync = () => {
  if (globalWs?.readyState === WebSocket.OPEN) {
    console.log('Requesting state resync from server...');
    globalWs.send('request_state');
  }
};

const setupWebSocket = async (
  setError: (error: string | null) => void,
  isAuthRequired: boolean,
  isApiAvailable: boolean
) => {
  if (!isApiAvailable) {
    console.log('API not available, delaying WebSocket connection');
    return;
  }

  // Don't attempt to reconnect if we already have a connection
  if (globalWs?.readyState === WebSocket.OPEN || globalConnecting) {
    return;
  }

  globalSuspended = false;
  globalConnecting = true;
  try {
    const baseUrl = getBasePath();
    const wsUrl = `${baseUrl.replace(/^http/, 'ws')}/ws/state`;

    // Get token if authentication is required
    const token = isAuthRequired && localStorage.getItem('token') || null;
    const protocols = token ? [`token.${token}`] : undefined;

    console.log('🔌 WebSocket connecting to:', wsUrl);
    console.log('🔑 Auth required:', isAuthRequired);
    console.log('🎫 Token present:', !!token);
    console.log('📡 Protocols:', protocols);

    // Create WebSocket with protocol
    globalWs = new WebSocket(wsUrl, protocols);

    globalWs.onopen = () => {
      console.log('WebSocket connection established successfully');
      setError(null);
      globalConnecting = false;
      globalReconnectAttempts = 0;
      notifyConnectionState(true);

      // Start ping interval with shorter interval for mobile browsers
      if (globalPingInterval) {
        clearInterval(globalPingInterval);
      }
      globalPingInterval = window.setInterval(() => {
        if (globalWs?.readyState === WebSocket.OPEN) {
          try {
            globalWs.send('ping');
          } catch (e) {
            console.error('Error sending ping:', e);
          }
        }
      }, PING_INTERVAL);
    };

    globalWs.onmessage = (event) => {
      try {
        if (event.data === 'pong') {
          return;
        }
        const message: StateUpdate = JSON.parse(event.data);
        globalMessageListeners.forEach((listener) => {
          try {
            listener(message);
          } catch (e) {
            console.error('Error in message listener:', e);
          }
        });
      } catch (e) {
        console.error('Error processing WebSocket message:', e);
      }
    };

    globalWs.onclose = (event) => {
      console.log(`WebSocket closed with code ${event.code}, reason: ${event.reason}`);

      if (globalPingInterval) {
        clearInterval(globalPingInterval);
        globalPingInterval = null;
      }

      if (globalReconnectTimeout) {
        clearTimeout(globalReconnectTimeout);
        globalReconnectTimeout = null;
      }

      globalWs = null;
      globalConnecting = false;
      notifyConnectionState(false);

      if (globalSuspended) {
        // Closed on purpose. Whoever asked for it decides when to come back.
        return;
      }

      if (activeConnections > 0 && globalReconnectAttempts < MAX_RECONNECT_ATTEMPTS) {
        // Exponential backoff: 1s, 2s, 4s, 8s, 16s, 30s (max)
        const delay = Math.min(
          INITIAL_RECONNECT_DELAY * Math.pow(2, globalReconnectAttempts),
          MAX_RECONNECT_DELAY
        );
        console.log(`WebSocket closed. Reconnecting in ${delay}ms (attempt ${globalReconnectAttempts + 1}/${MAX_RECONNECT_ATTEMPTS})...`);
        globalReconnectAttempts++;
        globalReconnectTimeout = window.setTimeout(() => {
          setupWebSocket(setError, isAuthRequired, isApiAvailable);
        }, delay);
      } else if (globalReconnectAttempts >= MAX_RECONNECT_ATTEMPTS) {
        setError('WebSocket connection failed after multiple attempts');
      }
    };

    globalWs.onerror = (event) => {
      console.error('WebSocket error:', event);
    };
  } catch (e) {
    console.error('Error creating WebSocket:', e);
    setError('Failed to create WebSocket connection');
    globalConnecting = false;
  }
};

export function useWebSocket() {
  const [error, setError] = useState<string | null>(null);
  const [isConnected, setIsConnected] = useState(false);
  const { isAuthRequired, isAuthenticated } = useAuth();
  const { isApiAvailable } = useAppInit();


  // Sync connection state
  useEffect(() => {
    const unsubscribe = addConnectionStateListener(setIsConnected);
    setIsConnected(globalIsConnected);
    return unsubscribe;
  }, []);

  useEffect(() => {
    // Don't attempt to connect if API is not available
    if (!isApiAvailable) {
      return;
    }

    // Don't attempt to connect if auth is required but user is not authenticated
    if (isAuthRequired && !isAuthenticated) {
      console.log('WebSocket: Auth required but user not authenticated, skipping connection');
      return;
    }

    console.log('Setting up WebSocket connection, API available:', isApiAvailable);

    const connect = () => {
      setupWebSocket(setError, isAuthRequired, isApiAvailable);
    };

    // If WebSocket is already connected, don't reconnect
    if (globalWs?.readyState === WebSocket.OPEN) {
      console.log('WebSocket already connected, skipping reconnect');
      return;
    }

    // Add a small delay before the initial connection attempt
    const initialConnectTimeout = setTimeout(connect, 500);

    return () => {
      clearTimeout(initialConnectTimeout);
      // Don't close WebSocket on dependency changes, only on unmount
    };
  }, [isAuthRequired, isAuthenticated, isApiAvailable]);

  // Count mounted consumers — not successful connection attempts.
  //
  // The increment used to live in the effect below, after its guards, so a
  // hook that mounted while unauthenticated never incremented while the
  // unmount here always decremented. The count went negative, and
  // `onclose` only reconnects while it is above zero: once that happened,
  // a socket that dropped stayed dropped until the page was reloaded.
  //
  // Mount and unmount now move it symmetrically. Whether to open a socket is
  // a separate question, answered by the effect above.
  useEffect(() => {
    activeConnections++;
    return () => {
      activeConnections--;
      if (activeConnections === 0) {
        closeWebSocket();
      }
    };
  }, []);

  const addMessageListener = useCallback((callback: (message: StateUpdate) => void) => {
    globalMessageListeners.add(callback);
    return () => {
      globalMessageListeners.delete(callback);
    };
  }, []);

  const addConnectionStateListener = useCallback((callback: (connected: boolean) => void) => {
    globalConnectionStateListeners.add(callback);
    return () => {
      globalConnectionStateListeners.delete(callback);
    };
  }, []);

  return { error, addMessageListener, isConnected, addConnectionStateListener };
}

"""Sensor routes for BoneIO Web UI."""

from __future__ import annotations

import logging
import time

from fastapi import APIRouter, Depends

from boneio.core.manager import Manager
from boneio.core.remote.base import RemoteDeviceProtocol

_LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["sensors"])


def get_manager():
    """Get manager instance - will be overridden by app initialization."""
    raise NotImplementedError("Manager not initialized")


@router.get("/dallas/available")
async def get_available_dallas_sensors():
    """
    Get list of available Dallas 1-Wire temperature sensors.
    
    Scans for connected DS18B20 and other Dallas sensors.
    
    Returns:
        Dictionary with list of available sensors.
    """
    try:
        from w1thermsensor import W1ThermSensor
        
        sensors = []
        for sensor in W1ThermSensor.get_available_sensors():
            sensors.append({
                "address": sensor.id,
                "type": sensor.type.name if hasattr(sensor.type, 'name') else str(sensor.type),
            })
        
        return {"sensors": sensors, "count": len(sensors)}
    except ImportError:
        _LOGGER.warning("w1thermsensor library not installed")
        return {"sensors": [], "count": 0, "error": "w1thermsensor library not installed"}
    except Exception as e:
        _LOGGER.error(f"Error scanning for Dallas sensors: {e}")
        return {"sensors": [], "count": 0, "error": str(e)}


@router.get("/sensors/loaded")
async def get_loaded_sensors(manager: Manager = Depends(get_manager)):
    """
    Get list of currently loaded sensors.
    
    Returns information about all sensors that are currently active.
    
    Args:
        manager: Manager instance.
        
    Returns:
        Dictionary with sensor information by type.
    """
    result = {
        "dallas": [],
        "temp": [],
        "modbus_temp": [],
        "ina219": [],
        "adc": [],
        "system": [],
        "sun": [],
    }
    
    # Dallas sensors
    for sensor in manager.sensors.get_dallas_sensors():
        result["dallas"].append({
            "id": sensor.id,
            "name": sensor.name,
            "address": sensor.address if hasattr(sensor, 'address') else None,
            "state": sensor.state,
            "unit": sensor.unit_of_measurement,
            "timestamp": sensor.last_timestamp,
        })
    
    # All temp sensors (includes Dallas + I2C temp sensors)
    for sensor in manager.sensors.get_all_temp_sensors():
        result["temp"].append({
            "id": sensor.id,
            "name": sensor.name,
            "state": sensor.state,
            "unit": sensor.unit_of_measurement,
        })

    # Modbus temperature sensors (CWT, R4DCB08, N4DSC08, boneIO Edge, etc.)
    for coordinator in manager.modbus.get_all_coordinators().values():
        if not coordinator:
            continue
        for entities in coordinator.get_all_entities():
            for entity in entities.values():
                if getattr(entity, '_device_class', None) == "temperature":
                    result["modbus_temp"].append({
                        "id": entity.id,
                        "name": entity.name,
                        "state": entity.state,
                        "unit": entity.unit_of_measurement,
                        "device_group": coordinator.name,
                    })
    
    # INA219 / INA226 (v1.0 boards — same format as INA219 for frontend)
    result["ina219"] = _power_monitor_entries(manager)
    
    # ADC sensors
    for sensor in manager.sensors.get_adc_sensors():
        result["adc"].append({
            "id": sensor.id,
            "name": sensor.name,
            "state": sensor.state,
        })
    
    # System sensors
    for sensor in manager.sensors.get_system_sensors():
        entry: dict = {
            "id": sensor.id,
            "name": sensor.name,
            "state": sensor.state,
            "unit": sensor.unit_of_measurement,
        }
        if hasattr(sensor, "_attributes") and sensor._attributes:
            entry["attributes"] = sensor._attributes
        result["system"].append(entry)

    # Sun sensors — their own group rather than folded into "system": these are
    # about the sky, not about the health of the controller, and the panel
    # groups them differently.
    for sensor in manager.sensors.get_sun_sensors():
        entry = {
            "id": sensor.id,
            "name": sensor.name,
            "state": sensor.state,
            "unit": sensor.unit_of_measurement,
        }
        if getattr(sensor, "_attributes", None):
            entry["attributes"] = sensor._attributes
        result["sun"].append(entry)

    result["zigbee2mqtt"] = _zigbee_sensors(manager)
    result["threshold"] = _thresholds(manager)
    return result


def _zigbee_sensors(manager: Manager) -> list[dict]:
    """Numeric entities of the configured Zigbee2MQTT bridges; reading one needs no entry."""
    remote = getattr(manager, "remote_devices", None)
    if not remote:
        return []
    out = []
    for bridge in remote.get_all_available_devices().values():
        if bridge.protocol != RemoteDeviceProtocol.ZIGBEE2MQTT:
            continue
        for device in bridge.devices:
            state = bridge.state_of(device.ieee)
            out.extend(
                {
                    "id": bridge.sensor_entity_id(entity.ieee, entity.property),
                    "name": f"{device.friendly_name} {entity.label}",
                    "unit": entity.unit,
                    "state": state.get(entity.property),
                    "device_id": bridge.id,
                    "diagnostic": entity.diagnostic,
                }
                for entity in device.entities
                if entity.kind == "numeric"
            )
    return out


def _thresholds(manager: Manager) -> list[dict]:
    """The running thresholds: binary sensors fed by a numeric one."""
    from boneio.components.input.threshold import ThresholdInput

    inputs = getattr(manager, "inputs", None)
    return [
        {"id": i.id, "name": i.name, "sensor_id": i.sensor_id, "state": i.is_active}
        for i in (inputs.get_inputs_list() if inputs is not None else [])
        if isinstance(i, ThresholdInput)
    ]


def _power_monitor_devices(manager: Manager) -> list:
    """The on-board power monitors, whichever chip the board carries."""
    return [
        *manager.sensors.get_ina219_sensors(),
        *manager.sensors.get_ina226_sensors(),
    ]


def _power_monitor_entries(manager: Manager) -> list[dict]:
    """Current, voltage and power of the power monitors, as last read."""
    return [
        {
            "id": sensor.id,
            "name": sensor.name,
            "state": sensor.state,
            "unit": sensor.unit_of_measurement,
        }
        for ina_device in _power_monitor_devices(manager)
        for sensor in ina_device.sensors.values()
    ]


@router.post("/sensors/ina/refresh")
async def refresh_power_monitor(manager: Manager = Depends(get_manager)):
    """Read the power monitor now instead of waiting for its update interval.

    ``/sensors/loaded`` returns what the monitor reported at its last poll,
    which is ``update_interval`` old — 60 s by default. The factory tester
    switches a bank of relays and has to see the coil current within a second
    or two; against a cached value it saw a delta of exactly zero and failed
    good boards. This reads the chip on the spot, updates the sensors the same
    way a scheduled poll does (MQTT, event bus), and returns the fresh values.

    A POST because it drives the I2C bus and publishes; the payload has the
    same shape as the ``ina219`` list in ``/sensors/loaded``.

    Returns:
        ``{"ina219": [...], "timestamp": <unix time of the read>}``.
    """
    timestamp = time.time()
    for ina_device in _power_monitor_devices(manager):
        await ina_device.async_update(timestamp=timestamp)
    return {"ina219": _power_monitor_entries(manager), "timestamp": timestamp}


@router.get("/sensors/screen_available")
async def get_screen_available_sensors(manager: Manager = Depends(get_manager)):
    """Get available sensors for OLED extra_screen_sensors configuration.

    Returns modbus coordinators with their sensor entities and dallas sensors
    so the frontend can present selects instead of free-text inputs.

    Returns:
        Dictionary with modbus and dallas sensor lists.
    """
    modbus: list[dict] = []
    if hasattr(manager, "modbus") and hasattr(manager.modbus, "get_all_coordinators"):
        for dev_id, coordinator in manager.modbus.get_all_coordinators().items():
            if not coordinator:
                continue
            entities: list[dict] = []
            for entities_dict in coordinator.get_all_entities():
                for decoded_name, entity in entities_dict.items():
                    entities.append({
                        "decoded_name": decoded_name,
                        "name": entity.name,
                        "unit": entity.unit_of_measurement,
                        "state": entity.state,
                    })
            modbus.append({
                "id": dev_id,
                "name": coordinator.name,
                "model": getattr(coordinator, "_model_name", dev_id),
                "entities": entities,
            })

    dallas: list[dict] = []
    for sensor in manager.sensors.get_dallas_sensors():
        dallas.append({
            "id": sensor.id,
            "name": sensor.name,
            "state": sensor.state,
        })

    return {"modbus": modbus, "dallas": dallas}


@router.get("/onewire/scan")
async def scan_onewire_buses(manager: Manager = Depends(get_manager)):
    """Scan 1-Wire devices via kernel w1 subsystem.

    Returns:
        Dictionary with bus info and discovered device list.
    """
    from pathlib import Path

    if not hasattr(manager, "sensors") or not manager.sensors:
        return {"buses": [], "devices": [], "error": "Sensor manager not initialized"}

    try:
        devices = manager.sensors.scan_onewire_buses()
    except Exception as e:
        _LOGGER.error("1-Wire scan failed: %s", e, exc_info=True)
        return {"buses": [], "devices": [], "error": str(e)}

    # One entry per bus master the kernel registered: none means the
    # ds2482/w1 driver is not bound, which is a different fault from an
    # empty bus.
    w1_dir = Path("/sys/bus/w1/devices")
    buses_info = (
        [{"id": p.name} for p in sorted(w1_dir.glob("w1_bus_master*"))]
        if w1_dir.is_dir()
        else []
    )

    return {"buses": buses_info, "devices": devices}

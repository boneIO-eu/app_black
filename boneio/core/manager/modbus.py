"""Modbus manager - handles all Modbus devices.

This module manages Modbus RTU/TCP devices and coordinators.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from importlib import import_module
from typing import TYPE_CHECKING, Any

from boneio.const import ADDRESS, ID, MODEL, NAME, UPDATE_INTERVAL
from boneio.core.config.modbus_buses import device_bus, serial_device
from boneio.core.config.modbus_buses import device_id as modbus_device_id
from boneio.core.config.yaml_util import normalize_section
from boneio.core.utils.timeperiod import TimePeriod, parse_time_to_ms, parse_time_to_seconds
from boneio.exceptions import EntriesFailed, FailedAtStart, Reason, StartErrors, reason_of

if TYPE_CHECKING:
    from boneio.core.manager import Manager
    from boneio.modbus.client import Modbus
    from boneio.modbus.coordinator import ModbusCoordinator

_LOGGER = logging.getLogger(__name__)


class ModbusManager:
    """Manages Modbus buses, device coordinators and their HA discovery.

    Each bus has its own ``Modbus`` client, so a slow or missing port holds
    up only its own devices. A device polls on the bus it names, else on the
    first bus. The bus list is read once at start; a reload rebuilds devices.

    Args:
        manager: Parent Manager instance
        modbus_config: The list of buses (``id``, ``port`` and line settings)
        modbus_devices: List of Modbus device configurations
    """

    def __init__(
        self,
        manager: Manager,
        modbus_config: list[dict[str, Any]],
        modbus_devices: list[dict[str, Any]],
    ):
        """Initialize Modbus manager."""
        self._manager = manager
        self._bus_configs = modbus_config or []
        self._buses: dict[str, Modbus] | None = None
        self._modbus_coordinators = {}
        # Device id -> what its coordinator was built from, to tell on a
        # reload whether it must be built again.
        self._coordinator_built_from: dict[str, dict[str, Any]] = {}
        #: Why devices were not started with the controller.
        self.failed_at_start: FailedAtStart = {("modbus_devices", "modbus_devices"): StartErrors()}
        start_errors = self.failed_at_start["modbus_devices", "modbus_devices"]

        if modbus_devices and not self._bus_configs:
            _LOGGER.warning(
                "%d Modbus devices configured but no Modbus bus; they are not started.",
                len(modbus_devices),
            )
            start_errors.append(Reason("no bus is configured in the modbus section, so no device works"))
        elif modbus_devices:
            self._modbus_coordinators = self._configure_modbus_coordinators(
                devices=list(self._unique_devices(modbus_devices, start_errors).values()),
                errors=start_errors,
            )

        _LOGGER.info(
            "ModbusManager initialized with %d configured buses and %d coordinators",
            len(self._bus_configs),
            len(self._modbus_coordinators),
        )

    def _clients(self) -> dict[str, Modbus]:
        """Build clients once, on the loop that owns their locks and timers.

        A port can be configured just for the panel's serial tools. Without
        devices to poll, leave it alone until those tools or a reload need it.
        Keep even a failed attempt so a bad port is not retried on every query.
        """
        if self._buses is None:
            self._buses = {}
            for bus in self._bus_configs:
                client = self._start_bus(bus)
                if client is not None:
                    self._buses[bus[ID]] = client
        return self._buses

    def _start_bus(self, bus: dict[str, Any]) -> Modbus | None:
        """Build one bus's client; a failure is logged and leaves the others."""
        try:
            # Lazy import to avoid loading Modbus when not needed
            from boneio.modbus.client import Modbus

            client = Modbus(
                port=serial_device(bus["port"]),
                baudrate=bus.get("baudrate", 9600),
                stopbits=bus.get("stopbits", 1),
                bytesize=bus.get("bytesize", 8),
                parity=bus.get("parity", "N"),
                timeout=parse_time_to_seconds(bus.get("timeout"), default=1.5),
                inter_device_delay=parse_time_to_ms(bus.get("inter_device_delay"), default=5),
            )
            _LOGGER.info("Modbus bus %s configured on %s", bus[ID], bus["port"])
            return client
        except Exception as err:
            _LOGGER.error("Failed to configure Modbus bus %s on %s: %s", bus.get(ID), bus.get("port"), err)
            return None

    def _unique_devices(
        self, devices: list[dict[str, Any]], errors: list[str] | None = None
    ) -> dict[str, dict[str, Any]]:
        """Device configs by id; of two with one id the first is kept, the other logged and added to ``errors``."""
        unique: dict[str, dict[str, Any]] = {}
        for device_config in devices:
            device_id = self._get_device_id_from_config(device_config)
            if device_id in unique:
                _LOGGER.error("Modbus device %r skipped: another device has the same id.", device_id)
                if errors is not None:
                    errors.append(Reason(f"modbus device '{device_id}': another one has this id; the first one is used"))
                continue
            unique[device_id] = device_config
        return unique

    def _configure_modbus_coordinators(
        self, devices: list[dict[str, Any]], errors: list[str] | None = None
    ) -> dict:
        """Build a coordinator for each device on the client of its bus.

        A device whose bus is not running is skipped with an error.

        Args:
            devices: List of device configurations
            errors: Why a device is skipped is added here

        Returns:
            Dictionary of ModbusCoordinator instances
        """
        coordinators = {}
        errors = [] if errors is None else errors

        try:
            from boneio.modbus.coordinator import ModbusCoordinator
            from boneio.modbus.utils import simulator_enabled

            buses = self._clients()
            simulated = simulator_enabled()
            if simulated:
                from boneio.modbus.definition import load_definition
                from boneio.modbus.simulator import SimulatedClient

            for device_config in devices:
                try:
                    inputs = self._coordinator_inputs(device_config)
                    device_id = inputs["id"]
                    modbus = buses.get(inputs["bus"])
                    if modbus is None:
                        _LOGGER.error(
                            "Modbus device %r skipped: its bus %r is not running.", device_id, inputs["bus"]
                        )
                        why, restart = "a bus is started with the controller", True
                        if any(bus[ID] == inputs["bus"] for bus in self._bus_configs):
                            why, restart = "it could not be set up at the start", False
                        elif isinstance(errors, StartErrors):
                            why, restart = "the modbus section has no such bus", False
                        errors.append(Reason(
                            f"modbus device '{device_id}': its bus '{inputs['bus']}' is not running; {why}", restart=restart,
                        ))
                        continue
                    _LOGGER.debug("Configuring Modbus coordinator: %s (address: %s, model: %s, bus: %s)",
                                  inputs["name"], inputs["address"], inputs["model"], inputs["bus"])
                    coordinator = ModbusCoordinator(
                        manager=self._manager,
                        modbus=modbus,
                        entity_labels=device_config.get("entity_labels", {}),
                        **{key: value for key, value in inputs.items() if key != "bus"},
                    )
                    self._coordinator_built_from[device_id] = copy.deepcopy(inputs)
                    coordinators[device_id] = coordinator
                    if simulated and isinstance(modbus.client, SimulatedClient):
                        modbus.client.add_device(int(inputs["address"]), load_definition(inputs["model"]))
                    _LOGGER.info("Configured Modbus coordinator: %s", device_id)

                except Exception as err:
                    _LOGGER.error(
                        "Failed to configure Modbus coordinator %s: %s",
                        device_config.get(ID) or device_config.get(NAME) or "unknown",
                        err,
                        exc_info=True  # This will log the full traceback
                    )
                    errors.append(reason_of(err, f"modbus device '{self._get_device_id_from_config(device_config)}'"))

        except ImportError as err:
            _LOGGER.error("Failed to import ModbusCoordinator: %s", err)
            errors.append(reason_of(err, "modbus"))

        return coordinators

    def get_coordinator(self, id: str) -> ModbusCoordinator | None:
        """Get Modbus coordinator by ID.
        
        Args:
            id: Coordinator identifier
            
        Returns:
            ModbusCoordinator instance or None
        """
        return self._modbus_coordinators.get(id)

    def get_all_coordinators(self) -> dict[str, ModbusCoordinator]:
        """Get all Modbus coordinators.
        
        Returns:
            Dictionary of ModbusCoordinator instances
        """
        return self._modbus_coordinators

    def get_modbus_client(self, bus: str | None = None) -> Modbus | None:
        """The client of a bus, by default the first; None if it is not running."""
        if bus is None:
            if not self._bus_configs:
                return None
            bus = self._bus_configs[0][ID]
        return self._clients().get(bus)

    def bus_ports(self) -> list[str]:
        """The ``port`` of every configured bus, in config order."""
        return [bus["port"] for bus in self._bus_configs]

    def bus_ids(self) -> list[str]:
        """Ids of the running buses, in config order."""
        return list(self._clients())

    async def send_ha_autodiscovery(self) -> None:
        """Send Home Assistant autodiscovery for all Modbus entities."""
        for coordinator in self._modbus_coordinators.values():
            if hasattr(coordinator, 'send_ha_autodiscovery'):
                try:
                    await coordinator.send_ha_autodiscovery()
                except Exception as err:
                    _LOGGER.error(
                        "Failed to send HA discovery for Modbus coordinator: %s",
                        err
                    )

    def _get_device_id_from_config(self, device_config: dict) -> str:
        """Generate device ID from config (same logic as in _configure_modbus_coordinators).
        
        Args:
            device_config: Device configuration dictionary
            
        Returns:
            Generated device ID
        """
        return modbus_device_id(device_config)

    def _coordinator_inputs(self, device_config: dict[str, Any]) -> dict[str, Any]:
        """Constructor arguments of a device's coordinator, in one form.

        Takes a normalized device config, as startup and the reload both pass
        it, so the same file gives the same arguments. Entity labels are not
        here: they are applied to a running coordinator.
        """
        device_id = self._get_device_id_from_config(device_config)
        return {
            "address": device_config.get(ADDRESS, ""),
            "id": device_id,
            "bus": device_bus(device_config, self._bus_configs),
            "name": device_config.get(NAME) or device_id,
            "model": device_config.get(MODEL, ""),
            "update_interval": TimePeriod(
                seconds=parse_time_to_seconds(device_config.get(UPDATE_INTERVAL), default=30)
            ),
            "sensors_filters": device_config.get("sensors_filters") or {},
            "additional_data": device_config.get("data") or {},
            "area": device_config.get("area"),
            "has_custom_id": bool(device_config.get(ID)),
            "read_only": bool(device_config.get("read_only", False)),
            "entity_visibility": device_config.get("entity_visibility") or {},
        }

    def _drop_coordinator(self, device_id: str) -> None:
        """Forget a coordinator and end its polling, so it never announces itself again."""
        self._modbus_coordinators.pop(device_id).stop_updates()
        self._coordinator_built_from.pop(device_id, None)

    def _remove_modbus_ha_discovery_for_id(self, device_id: str) -> None:
        """Remove HA autodiscovery for a specific Modbus device.
        
        Sends empty payloads to MQTT to remove entities from Home Assistant.
        Only the topics the device itself names go, so an entity of another
        device whose id merely starts the same way stays.

        Args:
            device_id: Device ID to remove
        """
        coordinator = self._modbus_coordinators.get(device_id)
        if coordinator is None:
            return
        config_helper = self._manager._config_helper
        for ha_type, topic in coordinator.discovery_topics():
            if not config_helper.is_topic_in_autodiscovery(topic):
                continue
            # HA removes an entity on a zero-length retained message.
            self._manager.send_message(topic=topic, payload=None, retain=True)
            config_helper.remove_autodiscovery_msg(ha_type, topic)
            _LOGGER.debug("Removed HA autodiscovery for Modbus %s: %s", ha_type, topic)

    async def reload_modbus_devices(self) -> None:
        """Reload Modbus devices configuration from file.
        
        This compares old and new configurations to:
        - Remove only deleted devices from HA
        - Keep existing devices (preserving HA entity history)
        - Add new devices
        
        The buses and their clients are not recreated.

        Raises:
            RuntimeError: Some devices do not work. Raised at the end: the
                others are reloaded. A device that does not answer is polled
                again and is not one of them.
        """
        
        _LOGGER.info("Reloading Modbus devices configuration")
        
        # Get config from ConfigHelper (already reloaded by Manager)
        config = self._manager._config_helper.get_config()
        
        # The fast reload reads raw YAML; compare and build from what startup
        # would have made of it.
        errors: list[str] = []
        new_devices = normalize_section("modbus_devices", config.get("modbus_devices") or [], errors)
        
        if new_devices and self._bus_configs and not self._modbus_coordinators:
            # Import off the GPIO/CAN loop on the first add. Clients themselves
            # need the running loop. Take the snapshot only after these awaits.
            try:
                await asyncio.to_thread(import_module, "boneio.modbus.client")
                await asyncio.to_thread(import_module, "boneio.modbus.coordinator")
            except ImportError as err:
                _LOGGER.error("Failed to load Modbus for reload: %s", err)
                raise

        # Build set of old device IDs
        old_device_ids = set(self._modbus_coordinators.keys())
        
        # Build set of new device IDs and map config by ID
        new_device_configs = self._unique_devices(new_devices, errors)
        new_device_ids = set(new_device_configs)
        
        # Find devices to remove (in old but not in new)
        devices_to_remove = old_device_ids - new_device_ids
        
        # Find devices to add (in new but not in old)
        devices_to_add = new_device_ids - old_device_ids
        
        # Find devices to update (in both - check if config changed)
        devices_to_update = old_device_ids & new_device_ids
        
        _LOGGER.debug(
            "Modbus reload: remove=%s, add=%s, check_update=%s",
            devices_to_remove, devices_to_add, devices_to_update
        )
        
        # Remove deleted devices from HA and coordinators dict
        for device_id in devices_to_remove:
            _LOGGER.info("Removing Modbus device: %s", device_id)
            self._remove_modbus_ha_discovery_for_id(device_id)
            self._drop_coordinator(device_id)
        
        # A coordinator takes its config only when built: any change but the
        # labels means building it again.
        devices_to_recreate = set()
        for device_id in devices_to_update:
            if self._coordinator_built_from.get(device_id) == self._coordinator_inputs(
                new_device_configs[device_id]
            ):
                continue
            _LOGGER.info("Modbus device %s config changed, recreating", device_id)
            self._remove_modbus_ha_discovery_for_id(device_id)
            self._drop_coordinator(device_id)
            devices_to_recreate.add(device_id)

        # Wait for HA to process the removal before sending new discovery
        if devices_to_recreate:
            _LOGGER.debug("Waiting 1.5s for HA to process discovery removal...")
            await asyncio.sleep(1.5)
        
        # Add new devices and recreated devices
        devices_to_create = devices_to_add | devices_to_recreate
        if devices_to_create and not self._bus_configs:
            errors += [
                Reason(f"modbus device '{device_id}': no Modbus bus is running; a bus is started with the controller",
                       restart=True)
                for device_id in new_device_configs
                if device_id in devices_to_create
            ]
        elif devices_to_create:
            configs_to_add = [
                new_device_configs[device_id] for device_id in devices_to_create
            ]
            new_coordinators = self._configure_modbus_coordinators(devices=configs_to_add, errors=errors)
            self._modbus_coordinators.update(new_coordinators)
            _LOGGER.info("Added/recreated %d Modbus devices", len(new_coordinators))
            
            # Send online status for newly created/recreated coordinators
            # This ensures the new availability topic gets the online status immediately
            for coordinator in new_coordinators.values():
                try:
                    await coordinator.send_online_status()
                except Exception as err:
                    _LOGGER.error(
                        "Failed to send online status for coordinator %s: %s",
                        coordinator.id,
                        err
                    )
        
        _LOGGER.info(
            "Modbus devices reload complete: %d coordinators (removed=%d, added=%d, recreated=%d)",
            len(self._modbus_coordinators),
            len(devices_to_remove),
            len(devices_to_add),
            len(devices_to_recreate)
        )
        if errors:
            raise EntriesFailed(errors)

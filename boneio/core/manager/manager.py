"""Main Manager class - orchestrates all subsystems.

This is the central coordinator that manages all BoneIO subsystems.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import json
import logging
import random
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from boneio.components.cover.remote import RemoteCoverOutput
from boneio.components.input.remote.base import RemoteInputBase
from boneio.components.output.buzzer import BuzzerOutput, end_melodies
from boneio.components.output.mqtt_topics import MqttOutputTopics
from boneio.components.output.remote import RemoteOutputBase
from boneio.const import (
    BINARY_SENSOR,
    BUTTON,
    CAN,
    COVER,
    ENABLED,
    EVENT_ENTITY,
    GROUP,
    LIGHT_FIELDS,
    MELODIES,
    MQTT,
    NONE,
    OFF,
    ON,
    ONLINE,
    OUTPUT,
    SCHEDULE,
    SET_BRIGHTNESS,
    STATE,
    TOGGLE,
    VIRTUAL_SWITCH,
    cover_actions,
    filter_cover_extra_data,
    output_actions,
)
from boneio.core.cause import caused
from boneio.core.config import ConfigHelper
from boneio.core.config.at_start import reasons_of, still_left_out
from boneio.core.config.coerce import output_command
from boneio.core.config.migrations import taken_out_of
from boneio.core.config.models import SECTIONS
from boneio.core.config.models import build as build_models
from boneio.core.config.sections import RELOADED_AS, RESTART_REQUIRED_SECTIONS, entry_sections
from boneio.core.config.yaml_util import normalize_section, section_as_started
from boneio.core.discovery import BlackDiscoveryPublisher
from boneio.core.events import EventBus
from boneio.core.manager.action_conditions import precompile_conditions, should_execute_action
from boneio.core.manager.covers import CoverManager
from boneio.core.manager.facade_sun import FacadeSun
from boneio.core.manager.usage_history import FILENAME as USAGE_FILENAME
from boneio.core.manager.usage_history import UsageHistory
from boneio.core.manager.display import DisplayManager
from boneio.core.manager.inputs import InputManager
from boneio.core.manager.irrigation import IrrigationManager
from boneio.core.manager.modbus import ModbusManager
from boneio.core.manager.outputs import OutputManager
from boneio.core.manager.overheat_monitor import OverheatMonitor
from boneio.core.manager.remote import RemoteDeviceManager
from boneio.core.manager.scheduler import Scheduler
from boneio.core.manager.security_alert import SecurityAlertPublisher
from boneio.core.manager.supply_monitor import SupplyMonitor
from boneio.core.manager.sensors import SensorManager
from boneio.core.manager.sun import SunProvider
from boneio.core.manager.templates import TemplateManager
from boneio.core.manager.update import UpdateManager
from boneio.core.manager.virtual_switches import VirtualSwitchManager
from boneio.core.messaging import MessageBus
from boneio.core.remote.controller_store import ControllerStore
from boneio.core.remote.mqtt import MQTTRemoteDevice
from boneio.core.state import StateManager
from boneio.core.recovery import not_a_hang
from boneio.core.state.manager import ALARM_PHASE_SECTION
from boneio.core.utils.naming import resolve_id
from boneio.core.utils.timeperiod import parse_time_to_ms, parse_time_to_seconds
from boneio.core.utils.util import registered_id, split_cover_action
from boneio.hardware.i2c.bus import SMBus2I2C
from boneio.migrations import MigrationRunner
from boneio.exceptions import (
    EntriesFailed,
    FailedAtStart,
    ModbusWriteFailed,
    ModbusWriteRejected,
    NEEDS_RESTART,
    NOT_RELOADED_SINCE,
    NotApplied,
    Reason,
    ReloadFailed,
    StartErrors,
    as_reason,
    joined,
    raise_failed,
    reason_of,
)

if TYPE_CHECKING:
    from boneio.core.manager.controller_alarm import ControllerAlarm

_LOGGER = logging.getLogger(__name__)

#: What the reload of a section does besides its own, by the name its reasons are kept under:
#: another section's reload, ``group_members`` for the covers of the cover groups,
#: or ``alarm_outputs`` for the outputs of the alarms, which they take and lose as they run.
_ALSO_RELOADED = {
    OUTPUT: ("alarm_outputs",),
    COVER: ("group_members",),
    "cover_group": ("group_members",),
    "remote_devices": ("remote_outputs", "remote_inputs", "group_members", "alarm_outputs"),
    "remote_outputs": ("group_members", "alarm_outputs"),
    "template": ("irrigation", "alarm_outputs"),
}
#: What a reload without a list of sections reloads.
_DEFAULT_RELOAD = (OUTPUT, COVER, "input", "modbus_devices", "sensor", "cover_group")


class _NotLoaded(Reason):
    """Why a section is not applied: the files do not load."""


def _remote_light_dims(
    config: dict, device_id: str, output_id: str, controllers: ControllerStore | None = None
) -> bool:
    """Whether a remote device's light can be dimmed, as its config says.

    Every WLED output dims; an ESPHome light dims if its discovery found
    brightness among its color modes. What another controller's light does is
    in the store of paired controllers; one not known there counts as dimmable.
    """
    for device in config.get("remote_devices") or []:
        if (device or {}).get("id") != device_id:
            continue
        if device.get("protocol") == "wled":
            return True
        if device.get("protocol") == "boneio_api":
            serial = (device.get("boneio_api") or {}).get("serial")
            known = controllers.output(serial, output_id) if controllers is not None else None
            return known is None or bool(known.get("supports_brightness"))
        lights = (device.get("esphome_api") or {}).get("lights") or []
        return any(light.get("id") == output_id and light.get("supports_brightness") for light in lights)
    return False


def _plain_actions(value: Any) -> Any:
    """Actions without what parsing adds (keys starting with ``_``, such as
    compiled conditions), so two parses of the same config compare equal."""
    if isinstance(value, dict):
        return {k: _plain_actions(v) for k, v in value.items() if not str(k).startswith("_")}
    if isinstance(value, list):
        return [_plain_actions(v) for v in value]
    return value


class Manager:
    """Main application manager - orchestrates all subsystems.

    This class coordinates:
    - Outputs (relay, switch, light, LED, valve)
    - Inputs (event, binary_sensor)
    - Covers (time-based, previous-state, venetian)
    - Sensors (temperature, power, analog)
    - Modbus (RTU/TCP devices)
    - Display (OLED)

    Each subsystem is managed by a dedicated sub-manager for better
    separation of concerns and maintainability.

    Args:
        message_bus: MQTT message bus
        event_bus: Internal event bus
        state_manager: State persistence manager
        config_helper: Configuration helper
        config_file_path: Path to config file
        relay_pins: List of relay configurations
        event_pins: List of event button configurations
        binary_pins: List of binary sensor configurations
        output_group: List of output group configurations
        sensors: Dictionary of sensor configurations
        modbus: List of Modbus buses
        modbus_devices: List of Modbus device configurations
        pca9685: List of PCA9685 configurations
        mcp23017: List of MCP23017 configurations
        pcf8575: List of PCF8575 configurations
        adc: List of ADC configurations
        dallas: Dallas 1-Wire configuration
        oled: OLED display configuration
        adc: List of ADC configurations
        cover: List of cover configurations
        web_active: Whether web server is active
        web_port: Web server port
    """

    #: The reloads made since the start, by the name their reasons are kept under.
    _reloaded: frozenset[str] = frozenset()

    #: What an update took out of config.yaml, as the panel shows it until the next restart.
    _taken_out: list[dict[str, str]] = []

    #: The topics of remote outputs listened on now.
    _followed_topics: Sequence[MqttOutputTopics] = ()

    def __init__(
        self,
        message_bus: MessageBus,
        event_bus: EventBus,
        state_manager: StateManager,
        config_helper: ConfigHelper,
        config_file_path: str,
        relay_pins: list[dict] | None = None,
        event_pins: list[dict] | None = None,
        binary_pins: list[dict] | None = None,
        output_group: list[dict] | None = None,
        sensors: dict[str, list] | None = None,
        modbus: list[dict[str, Any]] | None = None,
        modbus_devices: list[dict[str, Any]] | None = None,
        pca9685: list[dict] | None = None,
        mcp23017: list[dict] | None = None,
        pcf8575: list[dict] | None = None,
        dallas: dict[str, Any] | None = None,
        oled: dict[str, Any] | None = None,
        adc: list[dict] | None = None,
        cover: list[dict] | None = None,
        template: list[dict] | None = None,
        irrigation: list[dict] | None = None,
        remote_devices: list[dict] | None = None,
        can: dict[str, Any] | None = None,
        location: dict[str, Any] | None = None,
        schedule: list[dict] | None = None,
        virtual_switch: list[dict] | None = None,
        threshold: list[dict] | None = None,
        web_active: bool = False,
        web_port: int = 8090,
        early_oled_device: Any | None = None,
    ) -> None:
        """Initialize the manager and all subsystems."""
        _LOGGER.info("Initializing Manager with modular architecture")

        # Resolve mutable defaults
        relay_pins = relay_pins or []
        event_pins = event_pins or []
        binary_pins = binary_pins or []
        output_group = output_group or []
        sensors = sensors or {}
        modbus = modbus or []
        modbus_devices = modbus_devices or []
        pca9685 = pca9685 or []
        mcp23017 = mcp23017 or []
        pcf8575 = pcf8575 or []
        oled = oled or {}
        cover = cover or []
        template = template or []
        irrigation = irrigation or []
        remote_devices = remote_devices or []
        can = can or {}

        # Core components
        self._loop = None
        self._tasks: list[asyncio.Task] = []
        self._message_bus = message_bus
        self._event_bus = event_bus
        self._state_manager = state_manager
        self._config_helper = config_helper
        self._config_file_path = config_file_path
        self._topic_prefix = config_helper.topic_prefix
        # One reload at a time: they re-read the file and rebuild entity maps
        # across awaits, so two interleaved runs corrupt each other's state.
        self._reload_lock = asyncio.Lock()
        # Why what is configured is not applied, by the section to put right
        # and the reload that found it: that one replaces it.
        self._reload_reasons: dict[tuple[str, str], Reason] = {}

        # Where the Sun is. Built even when `location:` is absent: an
        # unconfigured provider answers "not ready" and says so once, which is
        # what every caller has to handle anyway.
        self.sun = SunProvider(location)

        # Reports outstanding security recommendations to Home Assistant.
        self.security_alert = SecurityAlertPublisher(self)

        # Alarms when the supply is too low for the 24 V relays; fed by the board's INA.
        self.supply_monitor = SupplyMonitor(self)
        # And when the controller is too hot; fed by the board's temperature sensor.
        self.overheat_monitor = OverheatMonitor(self)
        self._alarm_tasks: set[asyncio.Task] = set()

        # Hardware errors storage for WebUI
        self._hardware_errors: list[dict[str, Any]] = []
        self._taken_out = taken_out_of(config_file_path)

        # Pending delayed actions: key = "input_id" -> list of asyncio.Tasks
        # Used by the delay/delay_cancel_on action system (e.g. motion sensors)
        self._pending_delayed_actions: dict[str, list[asyncio.Task]] = {}

        # Pending remote tilt restores: key = "device_id:cover_id" -> asyncio.Task
        # Background tasks that wait for ESPHome cover IDLE then restore tilt
        self._pending_tilt_restores: dict[str, asyncio.Task] = {}

        # Startup status tracking
        self._startup_status: str = "initializing"
        self._startup_complete: bool = False
        self._websocket_manager: Any | None = None
        self._early_oled_device = early_oled_device

        # Web server info
        self._web_active = web_active
        self._web_port = web_port

        # MQTT shortcuts
        self.send_message = message_bus.send_message

        # Initialize I2C bus
        _LOGGER.debug("Initializing I2C bus with smbus2")
        self._i2cbusio = SMBus2I2C(bus_number=2)

        # Initialize subsystem managers
        _LOGGER.info("Initializing subsystem managers")

        # 1. OutputManager - must be first (covers depend on it)
        self.outputs = OutputManager(
            manager=self,
            relay_pins=relay_pins,
            pca9685=pca9685,
            mcp23017=mcp23017,
            pcf8575=pcf8575,
            output_group=output_group,
        )

        # 2. SensorManager
        self.sensors = SensorManager(
            manager=self,
            sensors=sensors,
            dallas=dallas,
            adc=adc,
        )

        # 3. ModbusManager (optional)
        self.modbus = ModbusManager(
            manager=self,
            modbus_config=modbus,
            modbus_devices=modbus_devices,
        )

        # 4. CoverManager (depends on outputs)
        self.covers = CoverManager(
            manager=self,
            cover_config=cover,
        )
        # Whether the Sun shines on each cover's window, for Home Assistant.
        self.facade_sun = FacadeSun(self)
        self.facade_sun.publish_discovery()
        # Off unless configured: hourly usage counts for an AI to learn from.
        self.usage_history = UsageHistory(self, Path(config_file_path).parent / USAGE_FILENAME)
        self.usage_history.configure((self._config_helper.get_config() or {}).get("usage_history"))
        for reason in reasons_of(self._config_helper.left_out):
            own = RELOADED_AS.get(reason.fault["section"], reason.fault["section"])
            self.keep_failed({(own, own): [reason]})

        # 4a. Remote devices and the outputs and covers of theirs listed in
        # remote_outputs. Before anything whose actions may target one: an
        # output or cover action finds its target when it is parsed.
        self.remote_devices = RemoteDeviceManager(
            message_bus=message_bus,
            remote_devices_config=remote_devices,
            own_serial=config_helper.serial_number,
            name=self.config_helper.name,
            event_bus=event_bus,
            controllers=ControllerStore.beside(config_file_path),
        )
        failed: FailedAtStart = {(name, name): StartErrors() for name in (OUTPUT, "cover_group")}
        self.register_remote_outputs()
        # Output groups take their members from local and remote outputs alike.
        self.outputs._configure_output_groups(failed[OUTPUT, OUTPUT])
        # Cover groups likewise take local and remote covers.
        self.covers._configure_cover_groups(errors=failed["cover_group", "cover_group"])
        failed["cover_group", "group_members"] = StartErrors(self.covers.refresh_cover_groups())

        # 4b. Virtual switches — flags with no hardware, read by conditions and
        # set by actions. Before anything whose actions may target one: the
        # inputs here, the scheduler below. Their own actions resolve outputs
        # and covers, both built above. Bound before it is configured, because
        # one switch's action may target another and that lookup goes through
        # self.virtual_switches.
        self._switch_returns_armed = False
        self.virtual_switches = VirtualSwitchManager(manager=self)
        self.virtual_switches.configure(virtual_switch or [])

        # 5. InputManager
        self.inputs = InputManager(
            manager=self,
            event_pins=event_pins,
            binary_pins=binary_pins,
            thresholds=threshold,
        )

        # 6. DisplayManager (depends on sensors, inputs, outputs)
        self.display = DisplayManager(
            manager=self,
            oled_config=oled,
            early_oled_device=self._early_oled_device,
        )

        # 8. BlackDiscoveryPublisher (publishes device info for autodiscovery of neighboring BoneIO devices)
        self._discovery_publisher = BlackDiscoveryPublisher(
            manager=self,
            message_bus=message_bus,
        )

        # 9. UpdateManager (checks for software updates and publishes to HA)
        self.update_manager = UpdateManager(
            manager=self,
        )

        # 10. MigrationRunner (system-level OS migrations)
        self.migration_runner = MigrationRunner()

        # 10. TemplateManager (thermostats, alarm panels, etc.)
        # Separate irrigation entries from template list — they are handled
        # by IrrigationManager, not TemplateManager, even though the frontend
        # configures them as a template platform.
        non_irrigation_templates = [e for e in template if e.get("platform") != "irrigation"]
        irrigation_from_template = [e for e in template if e.get("platform") == "irrigation"]

        self.templates = TemplateManager(
            manager=self,
            template_config=non_irrigation_templates,
        )

        # 11. CANopenManager (optional - CAN bus communication)
        self.canopen = None
        if can.get(ENABLED, False):
            from boneio.core.manager.canopen import CANopenManager

            self.canopen = CANopenManager(
                manager=self,
                config=can,
            )

        # 12. IrrigationManager — merge dedicated irrigation section
        # with irrigation entries from template section.
        merged_irrigation = list(irrigation) + irrigation_from_template
        self.irrigation = IrrigationManager(
            manager=self,
            irrigation_config=merged_irrigation,
        )

        # Outputs come back as they were before a restart, what was to turn
        # them off does not. Not tied to the broker, which may never answer.
        # An alarm may have been taken out of the configuration while it sounded.
        states = getattr(state_manager, "state", None)
        if template or irrigation or (isinstance(states, dict) and states.get(ALARM_PHASE_SECTION)):
            self.append_task(coro=self._turn_off_leftovers, name="leftovers of a restart")

        # 14. Scheduler — actions that fire on their own. Built here because
        # parsing its actions needs the outputs and covers to exist, and armed
        # from a task because the first thing it does is look at the clock.
        self.scheduler = Scheduler(manager=self, schedules=schedule or [])
        if schedule:
            self.append_task(coro=self.scheduler.start, name="scheduler")

        # Configure virtual energy sensors (must be after outputs are initialized)
        self.sensors.configure_virtual_energy_sensors()

        # What the start went on without is told as a reload would tell it.
        self.keep_failed(failed)
        for part in (self.modbus, self.covers, self.sensors, self.inputs, self.virtual_switches, self.templates,
                     self.irrigation, self.scheduler):
            self.keep_failed(part.failed_at_start)

        # NOTE: Input event listener is registered in InputManager.__init__
        # (removing duplicate registration here that caused double event handling)

        # Run system migration startup check (discovers pending migrations,
        # detects bootstrap_required, applies if helper is installed).
        try:
            # Minutes, on a controller several releases behind.
            with not_a_hang():
                migration_status = self.migration_runner.startup_check(
                    progress_callback=self.display.show_migration_progress
                )
            _LOGGER.info(
                "Migration startup_check finished: status=%s, pending=%d, bootstrap_required=%s",
                migration_status.value,
                self.migration_runner.pending_count,
                self.migration_runner.bootstrap_required,
            )
        except Exception as exc:
            _LOGGER.error("Migration startup_check failed: %s", exc, exc_info=True)
        finally:
            self.display.clear_migration_progress()

        _LOGGER.info("Manager initialization complete")

    async def start_canopen(self) -> None:
        """Start CANopen manager if configured."""
        if self.canopen is not None:
            can_started = await self.canopen.start()
            if can_started:
                _LOGGER.info("CANopen manager started successfully")
            else:
                _LOGGER.warning("CANopen manager failed to start")
                self.canopen = None

    def save_before_exit(self) -> None:
        """Write the energy totals, counted up to now, and every state to disk, and silence a melody. No save follows.

        Called wherever the process is about to end, ``os._exit`` included,
        which runs no shutdown of its own.
        """
        try:
            self.sensors.store_energy_totals()
        except Exception as e:
            _LOGGER.error("Error storing energy totals: %s", e)
        try:
            self._state_manager.cancel_pending_and_save()
        except Exception as e:
            _LOGGER.error("Error saving states before exit: %s", e)
        end_melodies()

    async def _turn_off_leftovers(self) -> None:
        """Turn off what belongs to something that is not running after a restart. Never raises."""
        for name in ("templates", "irrigation"):
            owner = getattr(self, name)
            try:
                await owner.turn_off_leftovers()
                # A valve, relay or heater that is not there now would come on by
                # itself when it is put back. An alarm sees to its own.
                for (_, kind), errors in owner.failed_at_start.items():
                    for output_id in {i for error in errors for i in as_reason(error).lacks or ()}:
                        if kind != "alarm_outputs" and self._state_manager.get(attr_type=OUTPUT, attr=output_id):
                            self.outputs.leave_off(output_id)
            except Exception:
                _LOGGER.exception("Could not turn off what a restart left on in %s", name)

    async def stop(self) -> None:
        """Stop manager async tasks.

        This should be called during shutdown to cleanly stop:
        - CANopen manager
        - ESPHome connections
        - Other async tasks
        """
        _LOGGER.info("Stopping manager async tasks")

        for key in list(self._pending_delayed_actions):
            self.cancel_delayed_actions(key)

        # Stop thermostats, alarms, gates and irrigation with what they have
        # on: while remote outputs can still be reached, and side by side, as
        # each may wait for the broker
        async def stop_owner(name: str) -> None:
            try:
                await getattr(self, name).stop()
            except Exception as e:
                _LOGGER.error("Error stopping %s manager: %s", name, e)

        await asyncio.gather(stop_owner("templates"), stop_owner("irrigation"))

        # Stop CANopen manager
        if self.canopen is not None:
            try:
                await self.canopen.stop()
            except Exception as e:
                _LOGGER.error("Error stopping CANopen manager: %s", e)

        # Stop ESPHome connections
        await self.remote_devices.stop_all_connections()

        _LOGGER.info("Manager async tasks stopped")

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        """Get event loop lazily."""
        if self._loop is None:
            try:
                self._loop = asyncio.get_running_loop()
            except RuntimeError:
                self._loop = asyncio.get_event_loop()
        return self._loop

    @property
    def message_bus(self) -> MessageBus:
        """Get message bus."""
        return self._message_bus

    @property
    def event_bus(self) -> EventBus:
        """Get event bus."""
        return self._event_bus

    @property
    def state_manager(self) -> StateManager:
        """Get state manager."""
        return self._state_manager

    @property
    def config_helper(self) -> ConfigHelper:
        return self._config_helper

    @property
    def is_web_on(self) -> bool:
        """Check if web server is active."""
        return self._web_active

    @property
    def web_bind_port(self) -> int:
        """Get web server port."""
        return self._web_port

    @property
    def mqtt_state(self) -> bool:
        """Get MQTT connection state."""
        return self._message_bus.state

    def set_web_server_status(self, status: bool, bind: int) -> None:
        """Set web server status and port.

        Args:
            status: Web server active status
            bind: Web server bind port
        """
        self._web_active = status
        self._web_port = bind
        _LOGGER.info("Web server status set to %s on port %s", status, bind)

    async def set_startup_status(self, status: str, message: str) -> None:
        """Set and broadcast startup status to WebSocket clients.

        Args:
            status: Machine-readable status key (e.g. 'connecting_mqtt')
            message: Human-readable status message
        """
        self._startup_status = status
        _LOGGER.info("Startup status: %s", message)
        if self._websocket_manager:
            await self._websocket_manager.broadcast(
                {
                    "event_type": "startup_status",
                    "status": status,
                    "message": message,
                    "complete": False,
                }
            )

    async def mark_startup_complete(self) -> None:
        """Mark startup as complete and notify WebSocket clients."""
        self._startup_complete = True
        self._startup_status = "ready"
        _LOGGER.info("Startup complete")

        # Always hand off early_oled so it stops drawing boot status messages.
        # DisplayManager.handoff() is only called when oled: is in config,
        # but early_oled can still be painting if the OLED section is absent.
        try:
            from boneio.hardware.display.early_oled import handoff, is_taken_over

            if not is_taken_over():
                handoff()
                _LOGGER.debug("Early OLED handed off at startup completion")
        except Exception:
            pass

        if self._websocket_manager:
            await self._websocket_manager.broadcast(
                {
                    "event_type": "startup_status",
                    "status": "ready",
                    "message": "",
                    "complete": True,
                }
            )

    @property
    def raised_alarms(self) -> list[ControllerAlarm]:
        """The alarms about the controller itself that stand now."""
        return [alarm for alarm in (self.supply_monitor, self.overheat_monitor) if alarm.raised]

    def alarms_message(self) -> dict[str, Any]:
        """All of :attr:`raised_alarms` as the panel takes them; none is an empty list, not silence."""
        return {"event_type": "controller_alarms", "alarms": [alarm.panel_entry() for alarm in self.raised_alarms]}

    def alarms_changed(self) -> None:
        """Called when an alarm about the controller rises, ends or has a new value."""
        self.display.show_alarms()
        if self._websocket_manager:
            task = asyncio.create_task(self._websocket_manager.broadcast(self.alarms_message()))
            self._alarm_tasks.add(task)
            task.add_done_callback(self._alarm_tasks.discard)

    def append_task(self, coro: Callable[..., Coroutine], name: str = "Unknown", **kwargs) -> asyncio.Task:
        """Add task to run with asyncio loop.

        Args:
            coro: Callable that returns a coroutine
            name: Task name for debugging
            **kwargs: Arguments passed to coro

        Returns:
            Created asyncio.Task
        """
        _LOGGER.debug("Appending task: %s", name)
        task = asyncio.create_task(coro(**kwargs))
        self._tasks.append(task)
        return task

    def get_tasks(self) -> dict[str, asyncio.Task]:
        """Get all registered tasks.

        All tasks are registered via append_task() which is called by AsyncUpdater.

        Returns:
            Dictionary of all tasks
        """
        return {f"task_{i}": task for i, task in enumerate(self._tasks)}

    async def send_all_ha_autodiscovery(self) -> None:
        """Send Home Assistant autodiscovery for all entities."""
        _LOGGER.info("Sending HA autodiscovery messages")

        await self.outputs.send_ha_autodiscovery()
        self.virtual_switches.publish_discovery()
        await self.inputs.send_ha_autodiscovery()
        await self.covers.send_ha_autodiscovery()
        await self.sensors.send_ha_autodiscovery()
        # Modbus devices announce themselves once they first answer.
        await self.display.send_ha_autodiscovery()
        await self.update_manager.send_ha_autodiscovery()
        await self.security_alert.send_ha_autodiscovery()
        await self.supply_monitor.send_ha_autodiscovery()
        await self.overheat_monitor.send_ha_autodiscovery()
        await self.templates.send_ha_autodiscovery()
        await self.irrigation.send_ha_autodiscovery()

    async def refresh_area_discovery(self) -> None:
        """Announce again every entity that carries an area.

        Device identifiers come from area ids, so a renamed area changes the
        device name and suggested area in place. Only managers whose
        announcement publishes and nothing more are called.
        """
        await self.outputs.send_ha_autodiscovery()
        await self.inputs.send_ha_autodiscovery()
        await self.covers.send_ha_autodiscovery()
        await self.sensors.send_ha_autodiscovery()
        await self.templates.send_ha_autodiscovery()
        await self.irrigation.send_ha_autodiscovery()
        self.virtual_switches.publish_discovery()
        await self.modbus.send_ha_autodiscovery()

    async def republish_all_entity_states(self) -> None:
        """Re-publish current state of all entities to MQTT only.

        After HA autodiscovery is re-sent, Home Assistant creates new entities
        but they have no state data until the next state change. This method
        forces an immediate re-publication of the known state of every entity
        (outputs, covers, binary sensors, sensors, etc.) so that HA picks up
        the current values right away instead of showing 'unknown'.

        IMPORTANT: This publishes ONLY to MQTT topics — it does NOT trigger
        EventBus events, so WebSocket clients (frontend) are unaffected.
        The frontend already holds correct state; only HA needs re-sync.
        """
        _LOGGER.info("Re-publishing all entity states to MQTT")
        topic_prefix = self._config_helper.topic_prefix
        if self.canopen is not None:
            self.canopen.republish_slave_states()

        # 1. Outputs & groups — publish ON/OFF state on MQTT only
        for output in self.outputs.get_all_outputs().values():
            if output.output_type not in (COVER, NONE):
                try:
                    state = ON if output.is_active else OFF
                    self._message_bus.send_message(
                        topic=f"{topic_prefix}/{OUTPUT}/{output.id}",
                        payload={STATE: state},
                        retain=True,
                    )
                except Exception as e:
                    _LOGGER.debug("Error re-publishing output state %s: %s", output.id, e)

        for group in self.outputs.get_all_output_groups().values():
            try:
                state = ON if group.is_active else OFF
                self._message_bus.send_message(
                    topic=f"{topic_prefix}/{GROUP}/{group.id}",
                    payload={STATE: state},
                    retain=True,
                )
            except Exception as e:
                _LOGGER.debug("Error re-publishing group state %s: %s", group.id, e)

        # 2. Covers — publish position + state on MQTT only
        for cover in (
            *self.covers.get_all_covers().values(),
            *(g for g in self.covers.get_all_cover_groups().values() if g.available and g.is_open is not None),
        ):
            try:
                self._message_bus.send_message(
                    topic=f"{topic_prefix}/{COVER}/{cover.id}/state",
                    payload=cover.state,
                )
                self._message_bus.send_message(
                    topic=f"{topic_prefix}/{COVER}/{cover.id}/pos",
                    payload=json.dumps(cover.json_position),
                )
            except Exception as e:
                _LOGGER.debug("Error re-publishing cover state %s: %s", cover.id, e)

        # 3. Binary sensors — publish pressed/released state via MQTT only
        self._republish_binary_sensor_states()

        # 4. Sensors (Dallas, ADC, system) — re-publish last known value
        await self._republish_sensor_states_mqtt()

        # 5. Online status
        self.send_message(
            topic=f"{self._config_helper.topic_prefix}/state",
            payload="online",
            retain=True,
        )

        _LOGGER.info("All entity states re-published to MQTT")

    def _republish_binary_sensor_states(self) -> None:
        """Re-publish the last known state of all binary sensors to MQTT.

        Binary sensors don't have a periodic update loop — their state
        is only published on GPIO change events. After an HA discovery
        re-send we need to push the current state once so HA doesn't
        show 'unknown'.
        """
        from boneio.components.input.binary_sensor import GpioInputBinarySensor

        topic_prefix = self._config_helper.topic_prefix
        for input_id, inp in self.inputs.get_all_inputs().items():
            if isinstance(inp, GpioInputBinarySensor):
                try:
                    state = inp.last_state  # "pressed" or "released"
                    if state:
                        self.send_message(
                            topic=f"{topic_prefix}/input/{input_id}",
                            payload=state,
                            retain=True,
                        )
                except Exception as e:
                    _LOGGER.debug(
                        "Error re-publishing binary sensor state %s: %s",
                        input_id,
                        e,
                    )

    async def _republish_sensor_states_mqtt(self) -> None:
        """Re-publish last known sensor values to MQTT only.

        Triggers an async update on each sensor which publishes to MQTT
        via the message_bus. This does NOT fire EventBus events.
        """
        timestamp = time.time()

        # Dallas and I2C temperature sensors
        for sensor in self.sensors.get_all_temp_sensors():
            try:
                await sensor.async_update(timestamp)
            except Exception as e:
                _LOGGER.debug("Error re-publishing sensor state %s: %s", sensor.id, e)

        # Sun sensors. A broker that has just come back has no retained value
        # for them, and the next scheduled update could be a minute away.
        for sensor in self.sensors.get_sun_sensors():
            try:
                await sensor.async_update(timestamp)
            except Exception as e:
                _LOGGER.debug("Error re-publishing sensor state %s: %s", sensor.id, e)

    def publish_ha_discovery(
        self,
        id: str,
        ha_type: str,
        payload: dict[str, Any] | str,
    ) -> None:
        """Publish a pre-built HA autodiscovery payload.

        This is a thin helper that handles topic construction, caching
        and MQTT publishing.  Each subsystem is responsible for building
        its own *payload* via the appropriate ``ha_*_availabilty_message``
        function.

        Args:
            id: Entity identifier (used in the MQTT topic).
            ha_type: Home Assistant entity type (sensor, light, cover …).
            payload: Ready-to-publish discovery payload dict.
        """
        topic = f"{self._config_helper.ha_discovery_prefix}/{ha_type}/{self._config_helper.serial_number}/{id}/config"
        _LOGGER.debug("Sending HA discovery for %s entity %s.", ha_type, id)
        self._config_helper.add_autodiscovery_msg(topic=topic, ha_type=ha_type, payload=payload)
        self.send_message(topic=topic, payload=payload, retain=True)

    def announce_hidden(self, id: str, ha_type: str, payload: dict[str, Any] | None) -> None:
        """Tell the native API alone of an entity hidden from Home Assistant, for another controller to use.

        Neither the broker nor the discovery cache hears of it. Nothing
        happens without the native API; callers build no payload then.

        Args:
            id: Entity identifier, as for ``publish_ha_discovery``.
            ha_type: Home Assistant entity type it would be announced as.
            payload: Discovery payload dict; None once the entity is gone.
        """
        topic = f"{self._config_helper.ha_discovery_prefix}/{ha_type}/{self._config_helper.serial_number}/{id}/config"
        self._on_native_bus("announce_hidden", topic, payload)

    def withdraw_from_native_api(self, unique_id: str) -> None:
        """Remove an entity from the native API alone, when its discovery topic announces another one now."""
        self._on_native_bus("withdraw", unique_id)

    def _on_native_bus(self, method: str, *args: Any) -> None:
        """Call the native API's bus, if there is one; its failure stops nothing, as a bus's failure to send."""
        try:
            for bus in self._message_bus.buses:
                if hasattr(bus, method):
                    getattr(bus, method)(*args)
        except Exception as err:
            _LOGGER.error("Native API: %s of %s failed: %s", method, args[0], err)

    async def _handle_update_install_command(self, topic: str, payload: str) -> None:
        """Handle update install command from Home Assistant.

        Args:
            topic: MQTT topic
            payload: MQTT payload (should be "INSTALL")
        """
        _LOGGER.info("Received update install command: %s", payload)
        await self.update_manager.handle_install_command(payload)

    def parse_actions(self, pin: str, actions: dict) -> dict:
        """Parse actions configuration.

        Args:
            pin: Pin identifier
            actions: Actions dictionary

        Returns:
            Parsed actions dictionary
        """
        from boneio.const import TOPIC

        def _copy_long_press_meta(parsed_action: dict, action_definition: dict) -> None:
            """Copy long press meta fields (duration thresholds, repeat), delay, probability and conditions."""
            for key in ("min_duration", "max_duration"):
                if limit := parse_time_to_ms(action_definition.get(key), None):  # 0 is no limit
                    parsed_action[key] = limit
            if action_definition.get("repeat"):
                parsed_action["repeat"] = True
                ri = action_definition.get("repeat_interval", 1000)
                # Safely convert TimePeriod, string ("1s"), or number to ms
                parsed_action["repeat_interval"] = parse_time_to_ms(ri, 1000)
            # Copy delay fields for cancelable timer support
            delay_val = action_definition.get("delay")
            if delay_val is not None:
                # Safely convert TimePeriod, string ("5s"), or number to seconds
                parsed_delay = parse_time_to_seconds(delay_val, 0.0)
                parsed_action["delay"] = parsed_delay
                _LOGGER.debug("Action has delay: %.1fs", parsed_delay)
            if action_definition.get("probability") is not None:
                parsed_action["probability"] = action_definition["probability"]
            cancel_on = action_definition.get("delay_cancel_on")
            if cancel_on:
                parsed_action["delay_cancel_on"] = cancel_on
            # Copy condition/conditions for conditional execution
            for key in ("condition", "conditions"):
                if action_definition.get(key) is not None:
                    parsed_action[key] = action_definition[key]
            # Pre-compile conditions for fast evaluation at action time
            compiled = precompile_conditions(parsed_action, self.sun)
            if compiled is not None:
                parsed_action["_compiled_conditions"] = compiled

        def _copy_light_fields(parsed_action: dict, action_definition: dict) -> bool:
            """Copy the light fields that are set, transition in seconds; True if any was."""
            found = False
            for key in LIGHT_FIELDS:
                val = action_definition.get(key)
                if val is not None:
                    parsed_action[key] = val
                    found = True
            if "transition" in parsed_action:
                parsed_action["transition"] = parse_time_to_seconds(parsed_action["transition"], 0.0)
            return found

        parsed_actions = {}
        for click_type in actions:
            if click_type not in parsed_actions:
                parsed_actions[click_type] = []
            for action_definition in actions.get(click_type, []):
                action = action_definition.get("action")
                # As the file has it: a hot update parses what no model has read.
                command = action_definition.get("action_output")
                command = None if command in (None, "") else output_command(command)

                if action == OUTPUT:
                    # Support both new 'boneio_output' and legacy 'pin' for backward compatibility
                    entity_id = action_definition.get("boneio_output") or action_definition.get("pin")
                    stripped_entity_id = registered_id(
                        entity_id, lambda i: self.outputs.get_output(i) or self.outputs.get_output_group(i)
                    )
                    action_output = command or TOGGLE
                    output = self.outputs.get_output(stripped_entity_id) or self.outputs.get_output_group(
                        stripped_entity_id
                    )
                    melody = action_definition.get("melody")
                    if output and melody is not None:
                        # Never without its melody: that would leave the buzzer on.
                        if (not isinstance(output, BuzzerOutput) or melody not in MELODIES
                                or (command or ON) != ON):
                            _LOGGER.warning(
                                "Melody %s in %s is left out: a buzzer plays one of %s, with action_output ON. "
                                "%s is not turned on.", melody, pin, ", ".join(MELODIES), entity_id,
                            )
                            continue
                        parsed_action = {"action": action, "pin": stripped_entity_id, "melody": melody}
                        _copy_long_press_meta(parsed_action, action_definition)
                        parsed_actions[click_type].append(parsed_action)
                        continue
                    action_to_execute = output_actions.get(action_output)
                    if isinstance(output, RemoteOutputBase) and output.topics is None:
                        # Anything beyond a plain on/off/toggle goes to the device
                        # as a command; a plain one through the object, so its
                        # interlock and momentary apply.
                        parsed_action = {"action": action, "pin": stripped_entity_id,
                                         "action_output": action_output}
                        if _copy_light_fields(parsed_action, action_definition) or not action_to_execute:
                            parsed_action["remote_command"] = True
                            _copy_long_press_meta(parsed_action, action_definition)
                            parsed_actions[click_type].append(parsed_action)
                            continue
                    if output and not action_to_execute:
                        _LOGGER.warning(
                            "Output %s in %s does not take %s (on, off, toggle). Omitting.",
                            entity_id, pin, action_output,
                        )
                        continue
                    if output and action_to_execute:
                        _f = getattr(output, action_to_execute, None)
                        if _f:
                            parsed_action = {
                                "action": action,
                                "pin": stripped_entity_id,
                                "action_to_execute": action_to_execute,
                            }
                            _copy_long_press_meta(parsed_action, action_definition)
                            _LOGGER.debug(
                                "Parsed OUTPUT action for %s: output=%s, action=%s, min_dur=%s, max_dur=%s",
                                pin,
                                stripped_entity_id,
                                action_to_execute,
                                parsed_action.get("min_duration"),
                                parsed_action.get("max_duration"),
                            )
                            parsed_actions[click_type].append(parsed_action)
                            continue
                    _LOGGER.warning("Device %s for action in %s not found. Omitting.", entity_id, pin)

                elif action == VIRTUAL_SWITCH:
                    entity_id = action_definition.get("boneio_virtual_switch")
                    action_to_execute = output_actions.get(command or TOGGLE)
                    # Resolved here so a typo shows up as a warning at config
                    # load rather than as an action that quietly does nothing.
                    if entity_id and action_to_execute and self.virtual_switches.get(entity_id):
                        parsed_action = {
                            "action": action,
                            "boneio_virtual_switch": entity_id,
                            "action_to_execute": action_to_execute,
                        }
                        _copy_long_press_meta(parsed_action, action_definition)
                        parsed_actions[click_type].append(parsed_action)
                        continue
                    _LOGGER.warning(
                        "Virtual switch %s for action in %s not found. Omitting.",
                        entity_id,
                        pin,
                    )

                elif action == COVER:
                    # Support both new 'boneio_cover' and legacy 'pin' for backward compatibility
                    entity_id = action_definition.get("boneio_cover") or action_definition.get("pin")
                    stripped_entity_id = registered_id(entity_id, self.covers.get_controllable)
                    action_cover = action_definition.get("action_cover", TOGGLE)
                    extra_data = action_definition.get("data", {})
                    cover = self.covers.get_controllable(stripped_entity_id)
                    action_to_execute = cover_actions.get(action_cover)
                    if isinstance(cover, RemoteCoverOutput) and action_to_execute:
                        # The device runs the command, with its data.
                        parsed_action = {
                            "action": action,
                            "pin": stripped_entity_id,
                            "action_cover": action_cover,
                            "extra_data": extra_data,
                            "restore_tilt": bool(action_definition.get("restore_tilt", False)),
                            "remote_command": True,
                        }
                        _copy_long_press_meta(parsed_action, action_definition)
                        parsed_actions[click_type].append(parsed_action)
                        continue
                    if cover and action_to_execute:
                        _f = getattr(cover, action_to_execute, None)
                        if _f:
                            parsed_action = {
                                "action": action,
                                "pin": stripped_entity_id,
                                "action_to_execute": action_to_execute,
                                "action_cover": action_cover,
                                "extra_data": extra_data,
                                "restore_tilt": bool(action_definition.get("restore_tilt", False)),
                            }
                            _copy_long_press_meta(parsed_action, action_definition)
                            parsed_actions[click_type].append(parsed_action)
                            continue
                    _LOGGER.warning("Device %s for action not found. Omitting.", entity_id)

                elif action == MQTT:
                    action_mqtt_msg = action_definition.get("action_mqtt_msg")
                    action_topic = action_definition.get(TOPIC)
                    if action_topic and action_mqtt_msg:
                        parsed_action = {
                            "action": action,
                            "action_mqtt_msg": action_mqtt_msg,
                            "action_topic": action_topic,
                        }
                        _copy_long_press_meta(parsed_action, action_definition)
                        parsed_actions[click_type].append(parsed_action)
                        continue
                    _LOGGER.warning("MQTT action missing topic or message for %s", pin)

                else:
                    _LOGGER.warning("Action type %r in %s is not supported. Omitting.", action, pin)

        return parsed_actions

    def _resolve_entity_state(self, entity_type: str, entity_id: str) -> Any:
        """Resolve a boneIO entity by type and ID for condition evaluation.

        Used by the conditions system to check entity states.
        Remote outputs from ``remote_outputs`` config are registered in
        OutputManager, so they are resolved via ``entity_type='output'``.

        Args:
            entity_type: Entity type ('binary_sensor', 'cover', 'output', 'light',
                'virtual_switch', 'remote_output', 'remote_input')
            entity_id: Entity ID

        Returns:
            Entity object or None if not found
        """
        if entity_type in ("output", "light", "remote_output"):
            return self.outputs.get_output(entity_id) or self.outputs.get_output_group(entity_id)
        if entity_type in ("cover", "remote_cover"):
            return self.covers.get_controllable(entity_id)
        if entity_type in ("binary_sensor", "remote_input"):
            return self.inputs.get_input(entity_id)
        if entity_type == VIRTUAL_SWITCH:
            return self.virtual_switches.get(entity_id)
        _LOGGER.warning("Unknown entity type for condition: %s", entity_type)
        return None


    async def execute_actions(
        self,
        actions: list,
        duration: float | None = None,
        executed_actions: set[int] | None = None,
        last_repeat_times: dict[int, float] | None = None,
        input_id: str | None = None,
    ) -> set[int]:
        """Execute list of actions.

        Args:
            actions: List of actions to execute
            duration: How long the button has been held, in seconds. None when that is not known, or nothing is
                held: the actions' min_duration and max_duration do not apply then.
            executed_actions: Set of action indices already executed (for long press)
            last_repeat_times: Dict mapping action index to last execution duration_ms (for repeat throttling)
            input_id: Optional input entity ID (used for delay cancel tracking)

        Returns:
            Set of action indices that are done with: executed, or drawn not to be (see ``probability``)
        """
        if executed_actions is None:
            executed_actions = set()
        if last_repeat_times is None:
            last_repeat_times = {}

        duration_ms = (duration or 0) * 1000  # Convert to ms

        # Compute datetime once for all condition evaluations in this batch.
        # Aware, not naive: sun anchors are born as aware UTC, and comparing
        # them against a naive local time would be ambiguous in the hour the
        # clock goes back. `.time()` and `.month` behave identically on an
        # aware local datetime, so the time and date conditions are unaffected.
        now_dt = datetime.now().astimezone()

        for idx, action_definition in enumerate(actions):
            is_repeat = action_definition.get("repeat", False)
            repeat_interval_ms = action_definition.get("repeat_interval", 1000)

            # Skip if already executed (unless it's a repeat action)
            if idx in executed_actions and not is_repeat:
                continue

            # Check duration thresholds
            min_dur = action_definition.get("min_duration") if duration is not None else None  # ms
            max_dur = action_definition.get("max_duration") if duration is not None else None  # ms

            if min_dur is not None or max_dur is not None:
                # Action has duration thresholds
                if min_dur is not None and duration_ms < min_dur:
                    continue  # Duration too short
                if max_dur is not None and duration_ms >= max_dur:
                    continue  # Duration too long
            else:
                if is_repeat:
                    # Repeat action - check interval throttling
                    now_ms = duration_ms
                    last_time = last_repeat_times.get(idx, 0.0)
                    if last_time > 0 and (now_ms - last_time) < repeat_interval_ms:
                        continue
                else:
                    # Action without thresholds - execute only once (on first long event)
                    if idx in executed_actions:
                        continue

            # Check conditions (time, date, state) — uses pre-compiled fast path
            compiled_cond = action_definition.get("_compiled_conditions")
            if compiled_cond is not None and not should_execute_action(
                compiled_cond,
                now_dt,
                self._resolve_entity_state,
            ):
                _LOGGER.debug("Action %d: condition not met, skipping", idx)
                continue

            # Drawn after the conditions, so a probability on an action whose
            # condition is false still never runs — and so the draw is not
            # burned on a firing that was never going to happen.
            probability = action_definition.get("probability")
            if probability is not None and probability < 1:
                if random.random() >= probability:
                    _LOGGER.debug(
                        "Action %d: skipped by probability %.2f", idx, probability
                    )
                    # Drawn: a button held on is reported again and again, and
                    # each report would be another chance.
                    if is_repeat:
                        last_repeat_times[idx] = duration_ms
                    else:
                        executed_actions.add(idx)
                    continue

            # Handle delayed actions
            delay_seconds = action_definition.get("delay")
            if delay_seconds and delay_seconds > 0 and not input_id:
                # Delayed actions are tracked per source (an input, a virtual
                # switch) so a later event can cancel them. A schedule and the
                # panel's test button have none, and an asyncio task would not
                # survive the restart a schedule's plan does, so they run now.
                _LOGGER.warning(
                    "Action %d has a delay of %.1fs but was fired by a schedule "
                    "or the action test, where delays are not supported. "
                    "Running it immediately. Use a second schedule for the "
                    "later step instead.",
                    idx,
                    delay_seconds,
                )
            if delay_seconds and delay_seconds > 0 and input_id:
                _LOGGER.info(
                    "Scheduling delayed action %d for input '%s': %.1fs delay",
                    idx,
                    input_id,
                    delay_seconds,
                )
                task = asyncio.create_task(
                    self._run_delayed_action(input_id, action_definition, delay_seconds, idx)
                )
                self._pending_delayed_actions.setdefault(input_id, []).append(task)
                # Counted as executed once scheduled: a held button sends a
                # long event every tick, and each must not schedule it again.
                if not is_repeat:
                    executed_actions.add(idx)
                continue

            await self._execute_single_action(action_definition, idx)

            # Mark action as executed
            if is_repeat:
                # For repeat actions, track timing instead of marking as permanently executed
                last_repeat_times[idx] = duration_ms
            executed_actions.add(idx)

        return executed_actions

    async def _execute_single_action(self, action_definition: dict, idx: int = 0) -> None:
        """Execute a single parsed action.

        This is extracted from execute_actions to enable reuse for delayed
        action execution.

        Args:
            action_definition: Parsed action dictionary
            idx: Action index (for logging/cycling)
        """
        action = action_definition.get("action")
        start_time = time.time()

        # ── Common field extraction ──────────────────────────────────
        # Resolve entity_id once based on action type to avoid duplicate guards.
        entity_id: str | None = None
        action_to_execute: str | None = None

        if action in (OUTPUT, COVER):
            entity_id = action_definition.get("pin") or action_definition.get(
                "boneio_output" if action == OUTPUT else "boneio_cover"
            )
            action_to_execute = action_definition.get("action_to_execute")
            if action_definition.get("remote_command") and action == COVER:
                cover = self.covers.get_cover(entity_id) if entity_id else None
                if not isinstance(cover, RemoteCoverOutput):
                    _LOGGER.warning("Remote cover %s not found for action", entity_id)
                    return
                await self.run_cover_command(
                    cover,
                    action_definition.get("action_cover", "TOGGLE"),
                    action_definition.get("extra_data", {}),
                    bool(action_definition.get("restore_tilt", False)),
                )
                return
            if action_definition.get("remote_command"):
                output = self.outputs.get_output(entity_id) if entity_id else None
                if not isinstance(output, RemoteOutputBase):
                    _LOGGER.warning("Remote output %s not found for action", entity_id)
                    return
                if output.may_turn_on(
                    action_definition.get("action_output", TOGGLE), action_definition.get("brightness")
                ) and not output.check_interlock():
                    _LOGGER.warning("Interlock active: cannot send %s to remote output '%s'",
                                    action_definition.get("action_output"), entity_id)
                    return
                await self._run_remote_output(
                    output.device_id, output.output_id_on_device, action_definition, idx
                )
                return
            if melody := action_definition.get("melody"):
                buzzer = self.outputs.get_output(entity_id) if entity_id else None
                if not isinstance(buzzer, BuzzerOutput):
                    _LOGGER.warning("Buzzer %s not found for melody %s", entity_id, melody)
                elif refused := buzzer.play_melody(melody):
                    _LOGGER.info("Buzzer %s does not play %s: %s", entity_id, melody, refused)
                return
            if not entity_id or not action_to_execute:
                _LOGGER.warning(
                    "Missing entity ID or action_to_execute for %s action", action
                )
                return

        # ── Action dispatch ──────────────────────────────────────────
        if action == MQTT:
            action_topic = action_definition.get("action_topic")
            action_payload = action_definition.get("action_mqtt_msg")
            if action_topic and action_payload:
                mqtt = getattr(getattr(self, "_message_bus", None), "mqtt", None)
                if mqtt is not None:
                    mqtt.warn_if_withheld(action_topic)
                self.send_message(topic=action_topic, payload=action_payload, retain=False)

        elif action == OUTPUT:
            assert entity_id and action_to_execute  # guaranteed by guard above
            output = self.outputs.get_output(entity_id) or self.outputs.get_output_group(entity_id)
            if not output:
                _LOGGER.warning("Output %s not found for action", entity_id)
                return
            _LOGGER.debug(
                "Executing action %s for output %s. Duration: %s",
                action_to_execute,
                output.name if hasattr(output, "name") else entity_id,
                time.time() - start_time,
            )
            _f = getattr(output, action_to_execute)
            await _f()

        elif action == VIRTUAL_SWITCH:
            switch_id = action_definition.get("boneio_virtual_switch")
            switch_action = action_definition.get("action_to_execute")
            switch = self.virtual_switches.get(switch_id) if switch_id else None
            if not switch or not switch_action:
                _LOGGER.warning("Virtual switch %s not found for action", switch_id)
                return
            await getattr(switch, switch_action)()

        elif action == COVER:
            assert entity_id and action_to_execute  # guaranteed by guard above
            cover = self.covers.get_controllable(entity_id)
            if not cover:
                _LOGGER.warning("Cover %s not found for action", entity_id)
                return
            _LOGGER.debug(
                "Executing action %s for cover %s. Duration: %s",
                action_to_execute,
                cover.name if hasattr(cover, "name") else entity_id,
                time.time() - start_time,
            )
            action_cover = action_definition.get("action_cover") or next(
                (key for key, method in cover_actions.items() if method == action_to_execute),
                action_to_execute,
            )
            await self.run_cover_command(
                cover,
                action_cover,
                action_definition.get("extra_data", {}),
                bool(action_definition.get("restore_tilt", False)),
            )

    async def run_cover_command(
        self,
        cover: Any,
        action_cover: str,
        extra_data: dict | None = None,
        restore_tilt: bool | None = None,
    ) -> bool:
        """Run a ``cover_actions`` command on a local cover, a remote cover or a group.

        Only the data the command takes is passed on: the remote protocols read
        ``position`` / ``tilt_position`` ahead of the action name, so a value left
        behind in ``extra_data`` must not turn OPEN into a set-position.

        ``restore_tilt`` is ``None`` when the command does not come from an input
        action; a local cover then keeps its own tilt-restore setting. From an
        action it is a bool, and with True a known non-zero tilt is put back once
        the cover stops.

        Returns:
            False when the command is unknown or the cover's device did not take it.
        """
        extra_data = extra_data or {}
        if getattr(cover, "is_group", False) is True:
            return await cover.run(action_cover, extra_data, restore_tilt)
        action_to_execute = cover_actions.get(action_cover.upper() if isinstance(action_cover, str) else action_cover)
        if not action_to_execute:
            _LOGGER.warning("Unknown cover action %r for cover %s", action_cover, getattr(cover, "id", cover))
            return False
        filtered_data = filter_cover_extra_data(action_to_execute, extra_data)

        if isinstance(cover, RemoteCoverOutput):
            device_id, cover_id = cover.device_id, cover.cover_id
            self.cancel_tilt_restore(device_id, cover_id)
            # Save tilt before executing action (ESPHome only)
            saved_tilt_pct: int | None = None
            if restore_tilt:
                cover_state = self.remote_devices.get_cover_state(device_id, cover_id)
                if cover_state and cover_state.get("tilt") is not None:
                    saved_tilt_pct = int(round(cover_state["tilt"] * 100))
                    _LOGGER.debug(
                        "Remote cover %s/%s: saving tilt=%d%% for restore",
                        device_id, cover_id, saved_tilt_pct,
                    )

            taken = await self.remote_devices.control_cover(
                device_id=device_id,
                cover_id=cover_id,
                action=action_cover,
                **filtered_data,
            )

            # Schedule background tilt restore after movement completes
            if taken is not False and saved_tilt_pct is not None and saved_tilt_pct > 0:
                self._pending_tilt_restores[f"{device_id}:{cover_id}"] = asyncio.create_task(
                    self._restore_remote_tilt(device_id, cover_id, saved_tilt_pct)
                )
            return taken

        if restore_tilt is None:
            await getattr(cover, action_to_execute)(**filtered_data)
            return True
        # Tell the cover the call comes from an input action.
        cover._from_action = True
        cover._action_tilt_restore = restore_tilt
        try:
            await getattr(cover, action_to_execute)(**filtered_data)
        finally:
            cover._from_action = False
            cover._action_tilt_restore = False
        return True

    async def _run_remote_output(self, device_id: str, output_id: str, action_definition: dict, idx: int) -> None:
        """Send an output command with its light fields to an output on a remote device.

        The transition is cut to the repeat interval of a repeating action. A
        colour or preset cycle advances per device, output and action index.
        """
        action_output = action_definition.get("action_output", "TOGGLE")

        # Clamp transition to repeat_interval to avoid overlapping animations
        transition_val = action_definition.get("transition")
        if transition_val and action_definition.get("repeat"):
            repeat_interval = action_definition.get("repeat_interval")
            if repeat_interval:
                # Parsing keeps repeat_interval in milliseconds.
                ri_seconds = (parse_time_to_ms(repeat_interval, 1000) or 1000) / 1000
                if transition_val > ri_seconds:
                    _LOGGER.debug(
                        "Clamping transition %.3fs to repeat_interval %.3fs",
                        transition_val,
                        ri_seconds,
                    )
                    transition_val = ri_seconds
            action_definition = {**action_definition, "transition": transition_val}

        if action_output == "CYCLE_COLOR":
            await self.remote_devices.cycle_color(
                device_id=device_id,
                output_id=output_id,
                colors=action_definition.get("colors", []),
                action_idx=idx,
                transition=action_definition.get("transition"),
            )

        elif action_output == "CYCLE_PRESET":
            await self.remote_devices.cycle_preset(
                device_id=device_id,
                output_id=output_id,
                presets=action_definition.get("presets", []),
                action_idx=idx,
                transition=action_definition.get("transition"),
            )

        else:
            await self.remote_devices.control_output(
                device_id=device_id,
                output_id=output_id,
                action=action_output,
                brightness=action_definition.get("brightness"),
                brightness_step=action_definition.get("brightness_step"),
                color_temp=action_definition.get("color_temp"),
                rgb=action_definition.get("rgb"),
                transition=action_definition.get("transition"),
                effect=action_definition.get("effect"),
                palette=action_definition.get("palette"),
                effect_speed=action_definition.get("effect_speed"),
                effect_intensity=action_definition.get("effect_intensity"),
            )

    async def _run_delayed_action(
        self, input_id: str, action_definition: dict, delay_seconds: float, idx: int = 0
    ) -> None:
        """Execute an action after a delay, unless cancelled while it waits.

        Wrapped in an asyncio.Task so :meth:`cancel_delayed_actions` can stop
        the wait. Once the wait is over the task leaves the pending list: a
        cancel event then no longer reaches it, so an action already running
        (a virtual switch's whole chain of actions) is never cut off half-way.

        Args:
            input_id: Input entity ID (or switch key) the action is pending under
            action_definition: Parsed action dictionary to execute
            delay_seconds: Number of seconds to wait before executing
            idx: The action's index in its list, which keeps its own cycle state
        """
        try:
            _LOGGER.debug("Delayed action for '%s': waiting %.1fs before executing", input_id, delay_seconds)
            await asyncio.sleep(delay_seconds)
        except asyncio.CancelledError:
            _LOGGER.info("Delayed action for '%s' was cancelled before it ran", input_id)
            return
        finally:
            # Asyncio tasks report done()=False inside their own finally, so
            # this one is filtered out by identity.
            current = asyncio.current_task()
            remaining = [
                t for t in self._pending_delayed_actions.get(input_id, []) if t is not current and not t.done()
            ]
            if remaining:
                self._pending_delayed_actions[input_id] = remaining
            else:
                self._pending_delayed_actions.pop(input_id, None)
        _LOGGER.info("Delayed action for '%s': timer expired, executing action", input_id)
        await self._execute_single_action(action_definition, idx)

    def _actions_of_inputs_with_delays(self) -> dict[str, Any]:
        """The actions of each input with a delayed action pending, to compare after a reload."""
        return {
            key: _plain_actions(getattr(self.inputs._inputs[key], "_actions", None))
            for key in self._pending_delayed_actions
            if key in self.inputs._inputs
        }

    def cancel_delayed_actions(self, input_id: str) -> int:
        """Cancel all pending delayed actions for a given input.

        Called when an event matching ``delay_cancel_on`` arrives for
        the input, e.g. motion re-detected cancels the pending OFF timer.

        Args:
            input_id: Input entity ID whose delayed actions to cancel

        Returns:
            Number of cancelled tasks
        """
        tasks = self._pending_delayed_actions.pop(input_id, [])
        # A delayed action that itself causes the cancel (a switch's delayed
        # step turning that switch off) finishes its own run.
        current = asyncio.current_task()
        cancelled = 0
        for task in tasks:
            if task is not current and not task.done():
                task.cancel()
                cancelled += 1
        if cancelled:
            _LOGGER.info(
                "Cancelled %d pending delayed action(s) for input '%s'",
                cancelled,
                input_id,
            )
        return cancelled

    def cancel_tilt_restore(self, device_id: str, cover_id: str) -> None:
        """A remote cover gets a new command: the slats still to be put back after the one before stay as they are."""
        pending = self._pending_tilt_restores.pop(f"{device_id}:{cover_id}", None)
        if pending is not None:
            pending.cancel()

    async def _restore_remote_tilt(
        self, device_id: str, cover_id: str, tilt_pct: int
    ) -> None:
        """Restore tilt position on a remote ESPHome cover after movement.

        Waits for the cover to reach IDLE state, then sends a set_tilt
        command to restore the previously saved tilt position.

        Args:
            device_id: Remote device ID
            cover_id: Cover entity ID on the remote device
            tilt_pct: Tilt position to restore (0-100)
        """
        task_key = f"{device_id}:{cover_id}"
        try:
            _LOGGER.debug(
                "Waiting for remote cover %s/%s to reach IDLE before restoring tilt=%d%%",
                device_id, cover_id, tilt_pct,
            )
            # Wait for cover to stop moving (up to 120s)
            if not await self.remote_devices.wait_for_cover_idle(device_id, cover_id):
                _LOGGER.warning(
                    "Remote cover %s/%s did not reach IDLE, skipping tilt restore",
                    device_id, cover_id,
                )
                return

            # Small settle delay to avoid command overlap
            await asyncio.sleep(0.5)

            _LOGGER.info(
                "Restoring tilt=%d%% on remote cover %s/%s",
                tilt_pct, device_id, cover_id,
            )
            await self.remote_devices.control_cover(
                device_id=device_id,
                cover_id=cover_id,
                action="TILT",
                tilt_position=tilt_pct,
            )
        except asyncio.CancelledError:
            _LOGGER.debug(
                "Remote tilt restore cancelled for %s/%s (new action triggered?)",
                device_id, cover_id,
            )
        except Exception:
            _LOGGER.exception(
                "Failed to restore tilt on remote cover %s/%s", device_id, cover_id
            )
        finally:
            if self._pending_tilt_restores.get(task_key) is asyncio.current_task():
                del self._pending_tilt_restores[task_key]

    async def _reload_virtual_switches(self) -> None:
        """Adopt a new virtual_switch section, keeping the states that survive."""
        config = self._config_helper.get_config() or {}
        errors: list[str] = []
        try:
            entries = section_as_started(
                config, "virtual_switch", errors, lambda entry: self.virtual_switches.get(resolve_id(entry)) is not None
            )
            unread = {resolve_id(e) for e in config.get("virtual_switch") or []} - {resolve_id(e) for e in entries}
            await self.virtual_switches.reload(entries, unread)
        except EntriesFailed as err:
            errors.append(reason_of(err))
        if errors:
            raise EntriesFailed(errors)

    async def _reload_schedule(self) -> None:
        """Adopt a new schedule section, disarming whatever was armed before."""
        config = self._config_helper.get_config() or {}
        errors: list[str] = []
        try:
            await self.scheduler.reload(section_as_started(config, "schedule", errors))
        except Exception as err:
            _LOGGER.error("Schedules were not all reloaded: %s", err)
            errors.append(reason_of(err))
        # A device that started with no schedules never started the supervisor.
        await self.scheduler.start(errors)
        if errors:
            raise EntriesFailed(errors)

    def _reload_location(self) -> None:
        """Adopt new coordinates and drop every cached sun answer.

        Cheap enough to be synchronous: the provider recomputes lazily, so this
        is a configure call and three cache clears.
        """
        config = self._config_helper.get_config() or {}
        location = config.get("location")
        self.sun.configure(location)
        # Coordinates may have just appeared, in which case the sun sensors
        # were never built. Existing ones need nothing: they read the provider
        # on every update, so new coordinates reach them by themselves.
        self.sensors.configure_sun_sensors()
        # Without coordinates there is nothing to say about any window.
        self.facade_sun.publish_discovery()
        if location and not self.sun.configured:
            raise NotApplied("location: latitude is a number from -90 to 90 and longitude one from -180 to 180")

    async def _reload_mqtt_credentials(self) -> None:
        """Adopt new broker credentials without a restart.

        Host, port, username, password and TLS only. The rest of the mqtt section —
        the topic prefix, Home Assistant discovery, the update channel — is
        read into entity names and subscriptions all over the application while
        it starts, and still takes a restart.

        A key the configuration does not carry is left as it is: the broker
        credentials can also come from the command line, and a reload must not
        throw those away.
        """
        from boneio.const import HOST, PASSWORD, PORT, USERNAME

        config = self._config_helper.get_config() or {}
        mqtt = config.get(MQTT)
        if not isinstance(mqtt, dict) or not mqtt:
            # No broker configured: there is nothing to reconnect to, and
            # falling through would reconnect on the running values for no
            # reason at all.
            return

        buses = getattr(self._message_bus, "buses", [self._message_bus])
        for bus in buses:
            reload_credentials = getattr(bus, "reload_credentials", None)
            if reload_credentials is None:
                continue
            await reload_credentials(
                host=str(mqtt.get(HOST) or bus.host),
                port=int(mqtt.get(PORT) or bus.port),
                username=mqtt.get(USERNAME, bus.client_options.get(USERNAME)),
                password=mqtt.get(PASSWORD, bus.client_options.get(PASSWORD)),
                tls=mqtt.get("tls"),
            )

    def _reload_logger(self) -> None:
        """Reload logger configuration from config file.

        This allows hot-reloading of log levels without restarting the application.
        """
        from boneio.core.utils.logger import configure_logger

        config = self._config_helper.get_config()
        log_config = config.get("logger", {})

        _LOGGER.info("Reloading logger configuration")
        configure_logger(log_config, debug=0)
        _LOGGER.info("Logger configuration reloaded successfully")

    def _reload_usage_history(self) -> None:
        """Adopt the ``usage_history`` section as a start reads it: what does not read there collects nothing."""
        errors: list[str] = []
        section = (self._config_helper.get_config() or {}).get("usage_history")
        self.usage_history.configure(normalize_section("usage_history", section, errors) if section else None)
        if errors:
            raise EntriesFailed(errors)

    def _read_for_reload(self, sections: Iterable[str]) -> dict:
        """Read the files again, and build the models these sections are read with; both take too long for the event loop."""
        config = self._config_helper.reload_config()
        for own in {RELOADED_AS.get(section, section) for section in sections}:
            also = [name for name, other in RELOADED_AS.items() if other == own]
            build_models({own, *also, *_ALSO_RELOADED.get(own, ())})
        return config

    async def _reload_remote_devices(self) -> None:
        """Reload remote devices configuration from config file.

        This allows hot-reloading of remote devices without restarting the application.
        Handles ESPHome connections properly (stops old, starts new).
        Also re-registers remote inputs (binary sensors from remote devices),
        and leaves every holder of a remote output on its new object.

        Raises:
            ReloadFailed: Some entries do not work, by the section they are
                in. Raised at the end: the others do.
        """
        config = self._config_helper.get_config()
        remote_devices_config = config.get("remote_devices", [])

        _LOGGER.info("Reloading remote devices configuration")
        # An import takes seconds: while the outputs and inputs are still there.
        await self.remote_devices._warm_backends(remote_devices_config or [])
        # Clean up old remote inputs and outputs before reload
        await self.inputs._remote_registrar.stop()
        self.inputs.unregister_remote_inputs()
        replaced = self.unregister_remote_outputs()
        failed: dict[str, list[str]] = {section: [] for section in ("remote_devices", "remote_outputs", "remote_inputs")}
        try:
            await self.remote_devices.reload(
                section_as_started({"remote_devices": remote_devices_config}, "remote_devices", failed["remote_devices"])
            )
        except Exception as err:
            _LOGGER.error("Remote devices were not all configured: %s", err)
            failed["remote_devices"].append(reason_of(err))
        # Outputs before inputs: a remote input's action finds its target
        # (possibly a remote output) when it is parsed, on registration.
        self.register_remote_outputs(replaced, failed["remote_outputs"])
        failed["remote_outputs"] += self.outputs.rebind_dependents()
        without = self.covers.refresh_cover_groups()
        await self.register_remote_inputs(errors=failed["remote_inputs"])
        # Broadcast all input states so frontend picks up new/removed remote inputs
        self.inputs._broadcast_all_input_states()
        raise_failed({(section, section): errors for section, errors in failed.items()}
                     | {("cover_group", "group_members"): without})
        _LOGGER.info("Remote devices configuration reloaded successfully")

    async def _reload_remote_inputs(self) -> None:
        """Reload only the remote_inputs section (without reloading devices).

        Used when only remote input config changed (actions, mode, etc.)
        but the remote devices themselves didn't change.
        """
        _LOGGER.info("Reloading remote inputs configuration")
        # Unsubscribe before dropping the objects: a topic that still fires the
        # previous callbacks would run the old actions alongside the new ones.
        await self.inputs._remote_registrar.stop()
        self.inputs.unregister_remote_inputs()
        errors: list[str] = []
        await self.register_remote_inputs(errors=errors)
        # Broadcast all input states so frontend picks up new/removed remote inputs
        self.inputs._broadcast_all_input_states()
        if errors:
            raise EntriesFailed(errors)
        _LOGGER.info("Remote inputs configuration reloaded successfully")

    async def _reload_thresholds(self) -> None:
        """Rebuild the ``threshold`` section: old listeners off, new ones on."""
        self.inputs.unregister_thresholds()
        errors: list[str] = []
        config = self._config_helper.get_config() or {}
        self.inputs.register_thresholds(section_as_started(config, "threshold", errors), errors)
        # Broadcast all input states so the panel picks up new/removed thresholds
        self.inputs._broadcast_all_input_states()
        if errors:
            raise EntriesFailed(errors)

    async def register_remote_inputs(
        self, *, early_ids: set[str] | None = None, remaining: bool = False, errors: list[str] | None = None
    ) -> None:
        """Register remote inputs from the ``remote_inputs`` config section.

        Delegates to :meth:`InputManager.register_remote_inputs`.
        With early_ids, run once for lightweight devices and then with
        remaining=True for devices loaded after the web stack. A reload
        passes ``errors`` for what cannot be registered; a start keeps it,
        with why devices did not start.
        """
        # At start the remote devices are built in the background, after the
        # remote outputs and covers: bind those to their devices now, or no
        # state or availability reaches them before a first command.
        for entity in (*self.outputs._outputs.values(), *self.covers._covers.values()):
            if isinstance(entity, (RemoteOutputBase, RemoteCoverOutput)):
                entity._resolve_device_manager()
        config = self._config_helper.get_config()
        starting = errors is None
        errors = [] if starting else errors
        # A start has it from the models already, and does not load them for this.
        remote_inputs_config = (
            config.get("remote_inputs", []) if starting else section_as_started(config, "remote_inputs", errors)
        )
        if early_ids:
            remote_inputs_config = [
                cfg for cfg in remote_inputs_config if (cfg.get("device_id") in early_ids) != remaining
            ]
        # Only the initial batch runs before the panel. Keep reloads and
        # their handover of previous states synchronous.
        if early_ids is not None and not remaining:
            await self.inputs.register_startup_inputs(self.remote_devices, remote_inputs_config, errors)
        else:
            self.inputs.register_remote_inputs(self.remote_devices, remote_inputs_config, errors)
        if starting:
            of_devices, self.remote_devices.start_errors = self.remote_devices.start_errors, []
            # A reload meanwhile told of them already.
            self.keep_failed({
                (section, section): found
                for section, found in (("remote_devices", of_devices), ("remote_inputs", errors))
                if section not in self._reloaded
            })
        await self.remote_devices.follow_covers()
        await self._follow_output_topics()
        if remaining:
            return  # only ESPHome/WLED left, CAN and MQTT are already listening
        if self.canopen is not None:
            # A module recognised before its device existed (always at start)
            # gets bound now and its input states published.
            self.canopen.attach_configured_modules()
            # Inputs on Edge Input 4 modules may have changed between button and
            # sensor: tell the modules (a no-op for any not recognised yet).
            await self.canopen.sync_module_modes()
        # Subscribe here rather than wait for the next MQTT connect: at startup
        # the broker is usually connected long before remote inputs register,
        # and the inputs would stay deaf until the connection dropped. Before
        # the connect the bus only records the listener and subscribes it then.
        await self.inputs._remote_registrar.start()

    # Keep backward-compatible alias
    register_esphome_binary_sensors = register_remote_inputs

    def register_remote_outputs(
        self, replaced: dict[Any, Any] | None = None, errors: list[str] | None = None
    ) -> None:
        """Register remote outputs from the ``remote_outputs`` config section.

        Creates ``RemoteOutputBase`` instances and registers them in
        :class:`OutputManager` so they are available for irrigation,
        output groups, and frontend display.

        A new output starts in the state of the one it replaces under the
        same id, unless its device reports one: a CAN or MQTT output has no
        state cache, and starting OFF while its relay is ON would let an
        interlocked member turn on. Only then do the replaced outputs leave
        their interlock groups, so a group is never without them.

        Args:
            replaced: What ``unregister_remote_outputs`` took out.
            errors: Why an entry is not registered is added here, or that its
                device is not configured; a start, which gives none, keeps
                it. One whose device is only away follows it once it is there.
        """
        config = self._config_helper.get_config()
        starting = errors is None
        errors = [] if starting else errors
        # A start has it from the models already, and does not load them for this.
        remote_outputs_config: list[dict] = (
            config.get("remote_outputs", []) if starting else section_as_started(config, "remote_outputs", errors)
        )
        replaced = replaced or {}

        for out_cfg in remote_outputs_config:
            # One entry that cannot be built must not cost the others theirs.
            try:
                self._register_remote_output(out_cfg, config, replaced)
            except Exception as err:  # noqa: BLE001 - logged, and the next entry is built
                _LOGGER.exception("Remote output %s could not be set up; skipped", out_cfg.get("id") or out_cfg)
                entry = out_cfg.get("id") or out_cfg.get("output_id") or ""
                errors.append(reason_of(err, f"remote output '{entry}'"))
            else:
                if why := self.lacks_device(out_cfg):
                    errors.append(Reason(f"remote output '{out_cfg.get('id') or out_cfg['output_id']}': {why}"))
        if starting:
            self.keep_failed({("remote_outputs", "remote_outputs"): errors})

        outputs = self.outputs._outputs
        for members in self.outputs._interlock_manager.groups.values():
            members -= {m for m in members if getattr(m, "is_remote", False) and outputs.get(m.id) is not m}

        remote_output_count = sum(1 for o in self.outputs._outputs.values() if getattr(o, "is_remote", False))
        remote_cover_count = sum(1 for c in self.covers._covers.values() if getattr(c, "is_remote", False))
        _LOGGER.info(
            "Remote entities registered: %d outputs, %d covers",
            remote_output_count,
            remote_cover_count,
        )

    def lacks_device(self, entry: dict) -> str | None:
        """Why an entry on another device follows nothing: the configuration has no such device. Not for one that is only away."""
        config = self._config_helper.get_config()
        devices = config.get("remote_devices") or []
        name = entry.get("device_id")
        if config.get("can") is not None and re.fullmatch(r"can_\d+", str(name)):
            return None  # another boneIO Black, there once it is heard on the bus
        if self.remote_devices.get_device(name) is not None or any(isinstance(device, dict) and str(device.get("id")) == str(name) for device in devices):
            return None
        return f"its device '{name}' is not in remote_devices"

    def _register_remote_output(self, out_cfg: dict, config: dict, replaced: dict[Any, Any]) -> None:
        """Build one ``remote_outputs`` entry and register it; see ``register_remote_outputs``.

        Raises:
            ValueError: The entry cannot work; the text says why.
        """
        device_id = out_cfg.get("device_id", "")
        output_id = out_cfg.get("output_id", "")
        remote_source = out_cfg.get("remote_source", "esphome_api")

        if not device_id or not output_id:
            raise NotApplied("no device_id or output_id")

        if remote_source == "zigbee2mqtt":
            from boneio.core.remote.zigbee2mqtt import Zigbee2MQTTDevice

            device = self.remote_devices.get_device(device_id)
            if device is not None and not isinstance(device, Zigbee2MQTTDevice):
                raise NotApplied(
                    f"its remote_source is 'zigbee2mqtt', but device '{device_id}' is not a "
                    "Zigbee2MQTT bridge (protocol: zigbee2mqtt)"
                )

        # Build entity ID
        entity_id = out_cfg.get("id", "").strip()
        if not entity_id:
            entity_id = f"{device_id}_{output_id}".replace("-", "_")

        name = str(out_cfg.get("name") or entity_id)
        output_type = str(out_cfg.get("output_type", "switch"))
        show_in_ha = bool(out_cfg.get("show_in_ha", False))
        area = out_cfg.get("area")
        on_disconnect = str(out_cfg.get("on_disconnect", "ignore"))

        # Interlock configuration
        interlock_groups = out_cfg.get("interlock_group", [])
        if isinstance(interlock_groups, str):
            interlock_groups = [interlock_groups]
        enforce_interlock = bool(out_cfg.get("enforce_interlock", False))

        # Momentary actions
        momentary_turn_on = out_cfg.get("momentary_turn_on")
        momentary_turn_off = out_cfg.get("momentary_turn_off")

        # Adjustable duration
        adjustable_duration_enabled = bool(out_cfg.get("adjustable_duration", False))

        dur_default = parse_time_to_seconds(out_cfg.get("duration_default"), 60.0)
        dur_min = max(1.0, parse_time_to_seconds(out_cfg.get("duration_min"), 1.0))
        dur_max = max(dur_min, parse_time_to_seconds(out_cfg.get("duration_max"), 3600.0))
        dur_unit = str(out_cfg.get("duration_unit", "s"))

        # Check for duplicates
        if output_type == "cover":
            if self.covers.get_controllable(entity_id) is not None:
                raise NotApplied("another cover or cover group has this id")
        elif self.outputs.get_output(entity_id) is not None:
            raise NotApplied("another output has this id")

        if output_type == "cover":
            # ── Cover path ──────────────────────────────────────────
            # Determine cover kind from device entity data
            cover_kind = "cover"
            device = self.remote_devices.get_device(device_id)
            if device is not None:
                covers_list: list[dict] = getattr(device, "_covers_list", [])
                for cv in covers_list:
                    if cv.get("id") == output_id:
                        cover_kind = cv.get("kind", "cover") or "cover"
                        break

            if show_in_ha:
                _LOGGER.warning("Remote cover '%s': show_in_ha has no effect, it is not sent to Home Assistant", entity_id)

            remote_cover = RemoteCoverOutput(
                id=entity_id,
                name=name,
                device_id=device_id,
                cover_id=output_id,
                remote_source=remote_source,
                event_bus=self._event_bus,
                message_bus=self._message_bus,
                topic_prefix=self._topic_prefix,
                kind=cover_kind,
                show_in_ha=show_in_ha,
                area=area,
            )

            previous = replaced.get((COVER, entity_id))
            if previous is not None and previous.remote_target == remote_cover.remote_target:
                remote_cover.take_over(previous)

            # Set the device manager reference if the device is already loaded.
            device = self.remote_devices.get_device(device_id)
            if device is not None:
                remote_cover._device_manager = device
                remote_cover._register_state_callback()
            else:
                remote_cover._remote_devices_ref = self.remote_devices
                _LOGGER.debug(
                    "Remote cover '%s': device '%s' not yet available, will resolve lazily",
                    entity_id,
                    device_id,
                )

            # Register in CoverManager so conditions and UI work
            self.covers._covers[entity_id] = remote_cover  # type: ignore[assignment]
            _LOGGER.info(
                "Registered remote cover: id='%s' device='%s' cover='%s' kind='%s'",
                entity_id,
                device_id,
                output_id,
                cover_kind,
            )

        else:
            # ── Output path (switch / light / valve) ────────────────
            # Determine brightness support. Read from the config, not the
            # live device: remote devices are set up in the background,
            # after this runs at startup.
            sup_brightness = False
            if output_type == "light" and remote_source == "zigbee2mqtt":
                # Not built or not listed by the bridge yet (always at start): dimmable.
                device = self.remote_devices.get_device(device_id)
                z2m_entity = cast(Any, device).entity(output_id) if device is not None else None
                sup_brightness = z2m_entity is None or "brightness" in z2m_entity.features
            elif output_type == "light":
                sup_brightness = _remote_light_dims(
                    config, device_id, output_id, self.remote_devices.controllers
                )

            previous = replaced.get(entity_id)
            # An output with topics of its own needs no device to talk to.
            topics = MqttOutputTopics.of(out_cfg, getattr(previous, "topics", None)) if remote_source == "mqtt" else None

            remote_output = RemoteOutputBase(
                id=entity_id,
                name=name,
                device_id=device_id,
                output_id=output_id,
                remote_source=remote_source,
                event_bus=self._event_bus,
                message_bus=self._message_bus,
                topic_prefix=self._topic_prefix,
                output_type=output_type,
                show_in_ha=show_in_ha,
                area=area,
                on_disconnect=on_disconnect,
                interlock_manager=self.outputs._interlock_manager,
                interlock_groups=interlock_groups,
                enforce_interlock=enforce_interlock,
                momentary_turn_on=momentary_turn_on,
                momentary_turn_off=momentary_turn_off,
                adjustable_duration=adjustable_duration_enabled,
                duration_default=dur_default,
                duration_min=dur_min,
                duration_max=dur_max,
                duration_unit=dur_unit,
                supports_brightness=sup_brightness,
                topics=topics,
            )

            if previous is not None:
                remote_output._state = previous.state
                remote_output._brightness = previous._brightness
                # A pending turn is for the entity it was set on: repointed,
                # the previous copy keeps it and turns its own entity back.
                if (previous.device_id, previous.output_id_on_device) == (device_id, output_id):
                    remote_output.take_over_momentary(previous)
                    remote_output._forced_off = previous._forced_off
                    previous._successor = remote_output
                    remote_output._reported = previous._reported

            # Register in shared interlock manager
            if interlock_groups:
                self.outputs._interlock_manager.register(remote_output, interlock_groups)

            # Set the device manager reference if the device is already loaded.
            # ESPHome devices may not be in _devices yet (loaded in background),
            # so _device_manager may remain None — resolved lazily in
            # RemoteOutputBase.control_output() or when the device connects.
            device = topics or self.remote_devices.get_device(device_id)
            if device is not None:
                remote_output._device_manager = device
                if (
                    previous is not None
                    and previous._device_manager is device
                    and previous.output_id_on_device == output_id
                ):
                    # A loss while neither was registered is told as one.
                    remote_output._available = previous._available
                remote_output._register_state_callback()
            else:
                # Store reference to remote_devices so the output can
                # resolve its device manager lazily when needed.
                remote_output._remote_devices_ref = self.remote_devices
                _LOGGER.debug(
                    "Remote output '%s': device '%s' not yet available, will resolve lazily",
                    entity_id,
                    device_id,
                )

            # Register in OutputManager so it's available everywhere
            self.outputs._outputs[entity_id] = remote_output  # type: ignore[assignment]
            _LOGGER.info(
                "Registered remote output: id='%s' device='%s' output='%s' type='%s' interlock=%s",
                entity_id,
                device_id,
                output_id,
                output_type,
                interlock_groups or "none",
            )


    def unregister_remote_outputs(self) -> dict[Any, Any]:
        """Remove all remote outputs and covers from their managers.

        Their device callbacks are taken off, so a removed entry stops
        following its device; it can no longer bind to one lazily either. This
        runs before ``register_remote_outputs``: ESPHome and WLED keep one
        callback per entity, and a successor's must not be the one removed.
        A removed output refuses to turn on from now on. It stays in its
        interlock groups until ``register_remote_outputs`` has put its
        successor there.

        Returns:
            The removed outputs by id, and the covers by ``(COVER, id)``, for
            ``register_remote_outputs``.
        """
        from boneio.core.remote.zigbee2mqtt import Zigbee2MQTTDevice

        removed: dict[Any, Any] = {}
        remote_ids = [oid for oid, o in self.outputs._outputs.items() if getattr(o, "is_remote", False)]
        for oid in remote_ids:
            removed[oid] = self.outputs._outputs.pop(oid)
            removed[oid].unregister()
            _LOGGER.debug("Unregistered remote output: %s", oid)

        remote_cover_ids = [cid for cid, c in self.covers._covers.items() if getattr(c, "is_remote", False)]
        for cid in remote_cover_ids:
            cover = self.covers._covers.pop(cid)
            cover.let_go()
            removed[COVER, cid] = cover
            device = getattr(cover, "_device_manager", None)
            if isinstance(device, MQTTRemoteDevice):
                device.unregister_cover_callbacks(
                    cover.cover_id, cover.on_remote_state_change, cover.on_device_availability_change
                )
            elif isinstance(device, Zigbee2MQTTDevice):
                device.unregister_cover_callback(cover.cover_id, cover.on_remote_state_change)
                device.unregister_availability_callback(cover.cover_id, cover.on_device_availability_change)
            elif hasattr(device, "unregister_cover_callback"):
                device.unregister_cover_callback(cover.cover_id)
            _LOGGER.debug("Unregistered remote cover: %s", cid)
        return removed

    async def _follow_output_topics(self) -> None:
        """Listen on the topics of the remote outputs registered now, and no more on those of the ones before."""
        wanted = [
            output.topics for output in self.outputs._outputs.values()
            if isinstance(output, RemoteOutputBase) and output.topics is not None
        ]
        before, self._followed_topics = self._followed_topics, wanted
        for topics in wanted:
            if topics not in before:
                await topics.follow(self._message_bus)
        for topics in before:
            if topics not in wanted:
                await topics.leave(self._message_bus)

    async def _reload_remote_outputs(self) -> None:
        """Reload only the remote_outputs section.

        Used when remote output config changed but remote devices didn't.
        Every holder of an output (covers, irrigation, templates, energy
        sensors) is left on the object registered now under its id: the old
        one no longer follows its device.
        """
        _LOGGER.info("Reloading remote outputs configuration")
        errors: list[str] = []
        self.register_remote_outputs(self.unregister_remote_outputs(), errors)
        errors += self.outputs.rebind_dependents()
        without = self.covers.refresh_cover_groups()
        await self.remote_devices.follow_covers()  # it may wait for the broker: once all is in place
        await self._follow_output_topics()
        raise_failed({("remote_outputs", "remote_outputs"): errors, ("cover_group", "group_members"): without})

    async def _reload_templates_and_irrigation(self) -> None:
        """Reload templates and irrigation when the template section changes.

        The template section may contain irrigation-platform entries, so both
        TemplateManager and IrrigationManager must be reloaded together.
        TemplateManager.reload_templates filters out irrigation entries internally.

        Raises:
            ReloadFailed: Some entries do not work, by the section they are
                in. Raised after both were reloaded.
        """
        failed: dict[tuple[str, str], Reason] = {}
        try:
            await self.templates.reload_templates()
        except Exception as err:
            _LOGGER.error("Templates were not all reloaded: %s", err)
            failed["template", "template"] = reason_of(err)
        try:
            await self.irrigation.reload_irrigation()
        except ReloadFailed as err:
            failed |= err.failed
        except Exception as err:
            _LOGGER.exception("Irrigation was not reloaded")
            failed["irrigation", "irrigation"] = reason_of(err)
        if failed:
            raise ReloadFailed(failed)

    async def publish_discovery(self) -> None:
        """Publish all device discovery information to MQTT.

        This should be called after manager is fully initialized.
        """
        await self.send_all_ha_autodiscovery()

        if hasattr(self, "_discovery_publisher"):
            await self._discovery_publisher.publish_discovery()
        else:
            _LOGGER.warning("Discovery publisher not initialized")

    async def _publish_discovery_for_sections(self, sections: list[str]) -> None:
        """Publish discovery only for specific sections.

        Maps config sections to discovery topics:
        - output -> outputs
        - cover -> covers
        - input, event, binary_sensor -> inputs
        - sensor, virtual_energy_sensor -> sensors
        - modbus_devices -> modbus

        Args:
            sections: List of reloaded config section names
        """
        if not hasattr(self, "_discovery_publisher"):
            _LOGGER.warning("Discovery publisher not initialized")
            return

        publisher = self._discovery_publisher

        # Map config sections to discovery methods
        section_to_discovery = {
            "output": publisher.publish_outputs,
            "cover": publisher.publish_covers,
            "input": publisher.publish_inputs,
            "event": publisher.publish_inputs,
            "binary_sensor": publisher.publish_inputs,
            "sensor": publisher.publish_sensors,
            "virtual_energy_sensor": publisher.publish_sensors,
            "modbus_devices": publisher.publish_modbus,
            "adc": publisher.publish_sensors,
            "irrigation": publisher.publish_irrigation,
        }

        published = set()
        for section in sections:
            if section in section_to_discovery:
                method = section_to_discovery[section]
                method_name = method.__name__
                if method_name not in published:
                    method()
                    published.add(method_name)

        if published:
            _LOGGER.info("Published discovery for sections: %s", list(published))

    async def reload_config(self, reload_sections: list[str] | None = None) -> dict:
        """Reload configuration from file.

        This method allows hot-reloading of specific configuration sections
        without requiring a full application restart.

        Args:
            reload_sections: Optional list of section names to reload.
                           If None, reloads all supported sections (output, cover, input, modbus_devices).
                           Supported sections: 'output', 'cover', 'input', 'event', 'binary_sensor', 'adc',
                           'modbus_devices', 'sensor', 'virtual_energy_sensor', 'logger', 'remote_devices', 'oled'

        Returns:
            dict: Status of reload operation with details:
                - status: 'success', 'partial', or 'error'
                - reloaded_sections: List of successfully reloaded sections
                - failed_sections: Each section that is not applied, or not
                  all of it, with the reason (``error``). One that was not
                  asked for is there when what was asked for rebuilds it too.
                  Empty when the files do not load: ``message`` says so
                  then, and ``reason`` for an administrator.
                - cleared_sections: Sections that had a reason before this
                  reload and have none after it.
        """
        # What a reload builds (outputs, covers, timers, connections) outlives
        # whatever asked for it, and what it republishes is no change of its
        # own: both are caused by nothing.
        async with self._reload_lock:
            with caused(None):
                return await self._reload_config_locked(reload_sections)

    def keep_failed(self, failed: Mapping[tuple[str, str], list[str]]) -> None:
        """Keep why entries do not work that no reload found: until the next one of the reload named looks at them."""
        for where, errors in failed.items():
            if errors:
                self._reload_reasons[where] = joined([*filter(None, [self._reload_reasons.get(where)]), *errors])

    @property
    def failed_reloads(self) -> dict[str, Reason]:
        """Why a section is not applied, or not all of it, by section; until it is.

        A :class:`Reason` each: its text is for an administrator. It counts
        from the start: also what the start went on without.
        """
        return self._reasons_by_section(self._reload_reasons)

    @property
    def faults(self) -> dict[str, list[Reason]]:
        """The single reasons of :attr:`failed_reloads` by section, but for those that wait for a restart.

        An output without its expander is among the hardware errors, not here as well.
        """
        listed = tuple(f"output '{error['id']}': " for error in self._hardware_errors if error.get("type") == "output")
        found = {
            section: [part for part in why.parts if not part.restart and not (section == OUTPUT and part.startswith(listed))]
            for section, why in self.failed_reloads.items()
        }
        return {section: parts for section, parts in found.items() if parts}

    @property
    def shown_errors(self) -> list[dict[str, Any]]:
        """What the panel lists as not working: the hardware, and :attr:`faults`. For an administrator.

        Until a restart also what an update took out of config.yaml.
        """
        return self._hardware_errors + self._taken_out + [
            why.fault or
            {"type": "config", "id": section, "section": section, "message": f"{why} (config.yaml, {entry_sections(section)})"}
            for section, whys in self.faults.items() for why in whys
        ]

    @staticmethod
    def _reasons_by_section(found: dict[tuple[str, str], Reason]) -> dict[str, Reason]:
        sections = dict.fromkeys(section for section, _ in found)
        # Two reloads may look at one entry, as at irrigation in the template section.
        return {
            name: joined(dict.fromkeys(part for (section, _), why in found.items() if section == name for part in why.parts))
            for name in sections
        }

    async def _reload_section(self, section: str, reload: Callable[[], Any]) -> tuple[str, ...]:
        """Run one section's reload; its reasons replace those it found before. Never raises.

        The caller holds ``_reload_lock``. Returns whose reasons are new, as
        ``_reload_reasons`` names them.
        """
        own = RELOADED_AS.get(section, section)
        ran = (own, *_ALSO_RELOADED.get(own, ()))
        found: dict[tuple[str, str], Reason] = {}
        try:
            done = reload()
            if asyncio.iscoroutine(done):
                await done
            _LOGGER.info(f"Successfully reloaded section: {section}")
        except ReloadFailed as err:
            _LOGGER.error("Not all of section %s was reloaded: %s", section, err)
            found = err.failed
        except Exception as err:
            _LOGGER.error(f"Failed to reload section {section}: {err}", exc_info=not isinstance(err, EntriesFailed))
            found = {(own, own): reason_of(err)}
            if not isinstance(err, EntriesFailed):
                ran = (own,)  # how far it got is not known
        if "alarm_outputs" in ran and (without := self.templates.alarms_without()):
            found["template", "alarm_outputs"] = joined(without)
        found = await self._with_left_out(found, ran)
        self._reload_reasons = {
            where: why for where, why in self._reload_reasons.items() if where[1] not in ran
        } | found
        self._reloaded = self._reloaded | set(ran)
        return ran

    async def _with_left_out(
        self, found: dict[tuple[str, str], Reason], ran: tuple[str, ...]
    ) -> dict[tuple[str, str], Reason]:
        """What a reload ``found``, with what a start left out of the sections it looked at and would leave out still.

        An entry that a start built without something goes on so, and is told
        of as before. The file says whether that is still so: the
        configuration in memory may be the one the start left it out of.
        """
        before = {part: part.fault for why in self._reload_reasons.values() for part in why.parts if part.fault}
        found = {
            where: joined(
                told for part in as_reason(why).parts
                for told in (part.instead if part.instead and before.keys() >= {*part.instead} else (part,))
            )
            for where, why in found.items()
        }
        parts = [part for why in found.values() for part in why.parts]
        known = {*parts, *(told for part in parts for told in part.instead)}
        for section in dict.fromkeys(fault["section"] for fault in before.values()):
            own = RELOADED_AS.get(section, section)
            if own not in ran:
                continue
            try:
                still = reasons_of(await asyncio.to_thread(self._still_left_out, section))
            except Exception:  # noqa: BLE001 - the files do not load now, so nothing was put right
                still = [part for part, fault in before.items() if fault["section"] == section]
            if still := [reason for reason in still if reason not in known]:
                found[own, own] = joined([*filter(None, [found.get((own, own))]), *still])
        return found

    def _still_left_out(self, section: str) -> list[dict[str, str]]:
        """:func:`still_left_out` of what the file holds now; reads it and builds the models, so not on the event loop."""
        return still_left_out(section, (self._config_helper.get_config(as_stored=True) or {}).get(section))

    def reload_failed(self, section: str) -> bool:
        """Whether the last reload of a section, or the start, did not apply something that a reload may.

        Not what was only left out, as told by :attr:`~boneio.exceptions.Reason.fault`: the rest of that runs.
        """
        own = RELOADED_AS.get(section, section)
        return any(
            part.fault is None and not part.restart
            for where, why in self._reload_reasons.items() if where[1] == own for part in why.parts
        )

    async def look_again_at_left_out(self, section: str) -> None:
        """After a change of one entry that needed no reload: drop what the start left out of ``section`` and is put right."""
        async with self._reload_lock:
            own = RELOADED_AS.get(section, section)
            kept = {
                where: joined(parts) if parts else None
                for where, why in self._reload_reasons.items() if where == (own, own) and any(p.fault for p in why.parts)
                for parts in [[part for part in why.parts if not part.fault]]
            }
            if not kept:
                return
            found = await self._with_left_out({where: why for where, why in kept.items() if why}, (own,))
            self._reload_reasons = {where: why for where, why in self._reload_reasons.items() if where not in kept} | found

    async def _reload_by_button(self, section: str, reload: Callable[[], Any]) -> None:
        """Reload one section for a button in Home Assistant, from the configuration in memory."""
        async with self._reload_lock:
            await self._reload_section(section, reload)

    async def change_area(
        self, source: str, config_id: str, area: str | None, persist: Callable[[], Awaitable[None]]
    ) -> bool:
        """Move one output, group, cover or input of this controller to another area, without a reload.

        ``source`` is ``output``, ``group``, ``cover`` or ``input``, ``area``
        an area id or None. Under the reload lock: when the item is in
        ``area`` already nothing is called and the answer is False. Otherwise
        ``persist`` saves the change first; if it raises, nothing live has
        changed. Then the same live object takes the area and is announced
        again (see each manager's ``move_to_area``): no section is reloaded
        and no output switched. Should that move fail, the section is
        reloaded from the file ``persist`` wrote, so the controller does
        what its configuration says; only if that fails too is it an error.

        Raises:
            LookupError: Nothing of this controller's own under that source
                and id; nothing was written.
        """
        async with self._reload_lock:
            item = self.live_item(source, config_id)
            if item is None:
                raise LookupError(f"No {source} '{config_id}' whose area can be set")
            if getattr(item, "area", None) == area:
                return False
            await persist()
            try:
                if source == "cover":
                    await self.covers.move_to_area(config_id, area)
                elif source == "input":
                    await self.inputs.move_to_area(config_id, area)
                else:
                    await self.outputs.move_to_area(source, config_id, area)
            except Exception:
                section = "input" if source == "input" else "cover" if source == "cover" else OUTPUT
                if source == "cover" and self.covers.get_cover_group(config_id):
                    section = "cover_group"
                _LOGGER.exception("Could not move %s '%s' to area %s; reloading %s", source, config_id, area, section)
                with caused(None):  # a reload is caused by nothing, as in reload_config
                    result = await self._reload_config_locked([section])
                # With a list of what failed the reload was made, and may have
                # moved this one all the same.
                live = self.live_item(source, config_id)
                moved = result.get("failed_sections") and getattr(live, "area", None) == area
                if result.get("status") != "success" and not moved:
                    raise RuntimeError(f"{source} '{config_id}' is saved in area {area} but not moved") from None
            return True

    def live_item(self, source: str, config_id: str) -> Any:
        """The live output, group, cover or input of the configuration's own sections, or None."""
        if source == "output":
            item = self.outputs.get_output(config_id)
            return None if getattr(item, "is_remote", False) else item
        if source == "group":
            return self.outputs.get_output_group(config_id)
        if source == "cover":
            item = self.covers.get_controllable(config_id)
            return None if getattr(item, "is_remote", False) else item
        if source == "input":
            item = self.inputs.get_input(config_id)
            return None if isinstance(item, RemoteInputBase) else item
        return None

    async def _reload_config_locked(self, reload_sections: list[str] | None) -> dict:
        """Body of :meth:`reload_config`; the caller holds ``_reload_lock``."""
        _LOGGER.info("Starting config reload")

        failed: dict[str, Reason] = {}

        # Sections that support hot reload (some are async, some are sync)
        hot_reloadable_sections = {
            OUTPUT: self.outputs.reload_outputs,
            "output_group": self.outputs.reload_outputs,  # Alias for "output" (reloads both outputs and groups)
            COVER: self.covers.reload_covers,
            "cover_group": self.covers.reload_cover_groups,  # After covers and remote covers
            "input": self.inputs.reload_inputs,  # Reloads both event and binary_sensor (async)
            EVENT_ENTITY: self.inputs.reload_inputs,  # Alias for "input" (async)
            BINARY_SENSOR: self.inputs.reload_inputs,  # Alias for "input" (async)
            "modbus_devices": self.modbus.reload_modbus_devices,
            "sensor": self.sensors.reload_dallas_sensors,  # Dallas temperature sensors
            "virtual_energy_sensor": self.sensors.reload_virtual_energy_sensors,  # Virtual energy sensors
            "logger": self._reload_logger,  # Logger configuration
            MQTT: self._reload_mqtt_credentials,  # Broker host/port/credentials
            "remote_devices": self._reload_remote_devices,  # Remote devices configuration
            "remote_inputs": self._reload_remote_inputs,  # Remote inputs (binary sensors from remote devices)
            "remote_outputs": self._reload_remote_outputs,  # Remote outputs (switches/lights from remote devices)
            "template": self._reload_templates_and_irrigation,  # Thermostats, alarm panels, and irrigation
            "irrigation": self.irrigation.reload_irrigation,  # Irrigation controllers
            "adc": self.sensors.reload_adc_sensors,  # ADC analog sensors
            "areas": self.refresh_area_discovery,  # Mapping set above; device names follow it
            "location": self._reload_location,  # Coordinates for sun-based features
            "schedule": self._reload_schedule,  # Time and sun driven schedules
            "virtual_switch": self._reload_virtual_switches,  # Flags read by conditions
            "threshold": self._reload_thresholds,  # Numeric sensors as binary inputs; after their targets
            "oled": self.display.reload_oled,  # OLED display screens, screensaver
            # Read by reload_config above; the route then tells the clients.
            "client_permissions": lambda: None,
            "mcp": lambda: None,  # Read from the configuration on every request
            "usage_history": self._reload_usage_history,  # Usage counts for AI suggestions: on, off and forget
        }

        # Reload config cache in ConfigHelper
        # Uses fast path: load_yaml_file() + merge_board_config() (~0.5-1s)
        # instead of full validation. Run in thread executor
        # because it still does file I/O (reading YAML files from disk).
        try:
            config = await asyncio.to_thread(self._read_for_reload, reload_sections or _DEFAULT_RELOAD)
            # Update areas mapping from reloaded config
            self._config_helper.set_areas(config.get("areas", []))
        except Exception as e:
            _LOGGER.error("Failed to reload config: %s", getattr(e, "reason", e))
            # Safety net: if fast-reload fails, force-clear cache so the next
            # get_config() re-reads from disk (via full validation as fallback).
            self._config_helper._config_cache = None
            why = reason_of(e)
            for section in reload_sections or _DEFAULT_RELOAD:
                if section not in hot_reloadable_sections:
                    continue  # no reload would take it back
                own = RELOADED_AS.get(section, section)
                self._reload_reasons[own, own] = _NotLoaded(why, why.for_readers)
            return {"status": "error", "message": why.for_readers, "reason": str(why),
                    "reloaded_sections": [], "failed_sections": []}

        # The files load again; what was to be reloaded when they did not is still as it was.
        for where, why in self._reload_reasons.items():
            if isinstance(why, _NotLoaded):
                self._reload_reasons[where] = NOT_RELOADED_SINCE

        # If specific sections requested, filter
        if reload_sections:
            sections_to_reload = {}
            for section in reload_sections:
                if section in hot_reloadable_sections:
                    sections_to_reload[section] = hot_reloadable_sections[section]
                else:
                    _LOGGER.warning(f"Unknown reload section: {section}")
                    failed[section] = NEEDS_RESTART
                    # Those of RESTART_REQUIRED_SECTIONS the configuration helper keeps,
                    # and drops when they are put back as they run.
                    if section in SECTIONS - RESTART_REQUIRED_SECTIONS:
                        self._reload_reasons[section, section] = NEEDS_RESTART
        else:
            # By default, reload all supported sections (but only once for inputs)
            sections_to_reload = {section: hot_reloadable_sections[section] for section in _DEFAULT_RELOAD}

        # What actions target goes first: an action finds its output, cover or
        # virtual switch when it is parsed, so the inputs, schedules and
        # virtual switches reloaded with it would otherwise drop it.
        first = (OUTPUT, "output_group", COVER, "remote_devices", "remote_outputs", "cover_group", "virtual_switch")
        sections_to_reload = dict(sorted(
            sections_to_reload.items(), key=lambda item: first.index(item[0]) if item[0] in first else len(first)
        ))

        delayed_before = self._actions_of_inputs_with_delays()
        failed_before = set(self.failed_reloads)

        # Execute reloads (handle both sync and async functions)
        ran: set[str] = set()
        for section, reload_func in sections_to_reload.items():
            ran.update(await self._reload_section(section, reload_func))
        found = self._reasons_by_section({where: why for where, why in self._reload_reasons.items() if where[1] in ran})
        # Under the name it was asked for.
        for section in sections_to_reload:
            if (why := found.get(RELOADED_AS.get(section, section))) is not None:
                failed[section] = why
        asked = {RELOADED_AS.get(section, section) for section in sections_to_reload}
        failed.update({section: why for section, why in found.items() if section not in asked})
        reloaded_sections = [section for section in sections_to_reload if section not in failed]
        failed_sections = [{"section": section, "error": reason} for section, reason in failed.items()]

        # A delayed action scheduled by an input that is gone, or whose
        # actions changed, belongs to a config that no longer exists.
        for key, actions in delayed_before.items():
            if _plain_actions(getattr(self.inputs._inputs.get(key), "_actions", None)) != actions:
                self.cancel_delayed_actions(key)

        # Determine status
        if failed_sections:
            status = "partial" if reloaded_sections else "error"
        else:
            status = "success"

        result = {
            "status": status,
            "reloaded_sections": reloaded_sections,
            "failed_sections": failed_sections,
            # Also what was not asked for: names only, so anyone may read it.
            "cleared_sections": sorted(failed_before - set(self.failed_reloads)),
        }

        if status == "success":
            _LOGGER.info("Config reload completed successfully")
        elif status == "partial":
            _LOGGER.warning("Config reload completed with some failures")
        else:
            _LOGGER.error("Config reload failed")
        # Of a section that failed as well: all of it but the wrong entries is live.
        await self._publish_discovery_for_sections(list(sections_to_reload))

        return result

    def resend_autodiscovery(self) -> None:
        """Resend all HA autodiscovery messages."""
        for msg in self._config_helper.autodiscovery_msgs:
            self.send_message(**msg, retain=True)

    async def reconnect_callback(self) -> None:
        """Function to invoke when connection to MQTT is (re-)established.

        The bus has already queued :meth:`resend_states` - online status and
        every entity state, retained, for a broker that lost them on a
        restart. This subscribes the remote inputs and starts the automations.

        IMPORTANT: This is called on every MQTT reconnect, not just the first
        connection.  Schedule tasks must NOT be restarted here — they are
        long-lived ``asyncio.Task``s that sleep until the next fire time.
        Restarting them on reconnect would cancel the pending sleep and
        recalculate the next fire time from "now", potentially skipping
        a schedule that was about to fire.
        """
        # Immediately refresh OLED MQTT status (event-driven, no polling delay)
        self.display.notify_mqtt_state_changed()

        # Remote inputs carried over MQTT. On every connect, not just the
        # first: a broker restart drops subscriptions, and an input that
        # silently stopped following its peer is a fault nobody notices until
        # the light does not come on.
        await self.inputs._remote_registrar.start()

        await self.start_automations()

    async def start_automations(self) -> None:
        """Start thermostats, alarms, gates and irrigation; safe to call again.

        A repeat re-registers the same listeners and subscriptions and
        republishes retained states. Irrigation starts its schedules only
        while none are running, so a repeat never moves a pending run.
        """
        try:
            await self.templates.start()
        finally:  # none of these waits for a template that failed
            await self.irrigation.reconnect()
            if not self._switch_returns_armed:
                # Once per process: a repeat must not push an auto-off further away.
                self._switch_returns_armed = True
                await self.virtual_switches.arm_returns(list(self.virtual_switches._switches))

    async def resend_states(self) -> None:
        """Say the controller is online, then send every entity's state again.

        States are retained, so sending them twice is harmless; a bus that
        came up after the entities did still gets every current value. Nothing
        caused what is sent again.
        """
        _LOGGER.info("Sending online state and resending all entity states.")
        with caused(None):
            self.send_message(topic=f"{self._config_helper.topic_prefix}/{STATE}", payload=ONLINE, retain=True)
            await self._resend_all_states()

    async def _resend_all_states(self) -> None:
        """Resend current state of all entities via MQTT with retain.

        Called on MQTT reconnect to ensure the broker has up-to-date
        retained messages after a broker restart.  Each entity's
        ``send_state`` / ``async_send_state`` already publishes with
        ``retain=True``, so calling them here refreshes the broker's
        retained store.
        """
        # Resend output states
        for output in self.outputs.get_all_outputs().values():
            try:
                if output.output_type not in ("cover", "none"):
                    await output.async_send_state()
            except Exception as e:
                _LOGGER.debug("Error resending output state %s: %s", output.id, e)

        for group in self.outputs.get_all_output_groups().values():
            try:
                await group.async_send_state()
            except Exception as e:
                _LOGGER.debug("Error resending group state %s: %s", group.id, e)

        # Resend cover states (send_state now uses retain=True)
        self.covers._broadcast_all_states()

        # Resend virtual switches. A mode nobody can see is a mode nobody
        # trusts, and a reinstalled broker comes back with no retained set.
        await self.virtual_switches.republish_states()

        # Binary sensors are retained, so the broker would otherwise keep
        # serving whatever they were before this boot, however long ago that
        # was. Read the pins and publish what is true now.
        self.inputs.resend_binary_sensor_states()

        # Outputs and covers of slave Blacks this master shows in HA (CAN).
        if self.canopen is not None:
            self.canopen.republish_slave_states()

        _LOGGER.info(
            "Resent states: %d outputs, %d covers.",
            len([o for o in self.outputs.get_all_outputs().values() if o.output_type not in ("cover", "none")]),
            len(self.covers.get_all_covers()),
        )

    async def receive_message(self, topic: str, message: str) -> None:
        """Callback for receiving MQTT messages.

        Handles:
        - HA status messages (online/offline)
        - BoneIO discovery messages (autodiscovery of neighboring devices)
        - Relay/output commands (set, brightness)
        - Cover commands

        Args:
            topic: MQTT topic
            message: MQTT message payload
        """
        _LOGGER.debug("Processing topic %s with message %s.", topic, message)

        # Handle HA status messages
        if topic.startswith(f"{self._config_helper.ha_discovery_prefix}/status"):
            if message == ONLINE:
                self.resend_autodiscovery()
                self._event_bus.signal_ha_online()
            return

        # Handle BoneIO discovery messages (autodiscovery of neighboring devices)
        if self._config_helper.receive_boneio_autodiscovery and self.remote_devices.is_discovery_topic(topic):
            self.remote_devices.handle_discovery_message(topic, message)
            return

        if not topic.startswith(self._config_helper.cmd_topic_prefix):
            # The broker sends only what was asked for: this came for a
            # listener that a reload has just let go of, or that is gone.
            _LOGGER.debug("Nothing listens on %s any more.", topic)
            return

        # Parse topic parts
        topic_parts_raw = topic[len(self._config_helper.cmd_topic_prefix) :].split("/")
        topic_parts = deque(topic_parts_raw)

        try:
            msg_type = topic_parts.popleft()
            device_id = topic_parts.popleft()
            command = topic_parts.pop()
            _LOGGER.debug("Divide topic to: msg_type: %s, device_id: %s, command: %s", msg_type, device_id, command)
        except IndexError:
            _LOGGER.error("Part of topic is missing. Not invoking command.")
            return

        # Handle virtual switch commands — this is how Home Assistant flips a
        # flag. Nothing extra is subscribed for it: the controller already
        # listens to the whole cmd/+/+/# tree.
        if msg_type == VIRTUAL_SWITCH and command == "set":
            target_switch = self.virtual_switches.get(device_id)
            if target_switch is None:
                _LOGGER.debug("Virtual switch not found %s.", device_id)
                return
            action_from_msg = output_actions.get(message.upper())
            if action_from_msg:
                await getattr(target_switch, action_from_msg)()
            else:
                _LOGGER.debug("Unknown virtual switch command %s.", message.upper())
            return

        # Handle schedule enable/disable — the same path the web UI toggle
        # takes, so a schedule switched off in Home Assistant is switched off
        # everywhere and survives a restart.
        if msg_type == SCHEDULE and command == "set":
            scheduler = getattr(self, "scheduler", None)
            if scheduler is None:
                _LOGGER.debug("No scheduler to take a command for %s.", device_id)
                return
            wanted = message.upper()
            if wanted not in (ON, OFF):
                _LOGGER.debug("Unknown schedule command %s.", wanted)
                return
            if not scheduler.set_enabled(device_id, wanted == ON):
                _LOGGER.debug("Schedule not found %s.", device_id)
            return

        # A slave Black's output, through this master (CAN)
        if msg_type == "can_output":
            if self.canopen is not None:
                await self.canopen.ha_command(device_id, command, message)
            return
        if msg_type == "can_cover":
            if self.canopen is not None:
                await self.canopen.ha_cover_command(device_id, command, message)
            return

        # Handle relay/output commands
        if msg_type == OUTPUT and command in ("set", SET_BRIGHTNESS):
            target_device = self.outputs.get_output(device_id)
            if target_device is not None and target_device.output_type in ("cover", "none"):
                # A cover's relay moves only through the cover: its timing and
                # interlock, never both directions at once.
                _LOGGER.warning("MQTT command for output %s refused: it drives a cover", device_id)
                return

        if msg_type == OUTPUT and command == "set":
            target_device = self.outputs.get_output(device_id)
            if target_device:
                action_from_msg = output_actions.get(message.upper())
                if action_from_msg:
                    _f = getattr(target_device, action_from_msg)
                    await _f()
                else:
                    _LOGGER.debug("Action not exist %s.", message.upper())
            else:
                _LOGGER.debug("Target device not found %s.", device_id)
            return

        if msg_type == OUTPUT and command == SET_BRIGHTNESS:
            target_device = self.outputs.get_output(device_id)
            if target_device and message != "":
                try:
                    brightness_val = int(message)
                except ValueError:
                    _LOGGER.warning(
                        "Invalid brightness '%s' for output %s.", message, device_id
                    )
                    return
                # Brightness > 0 effectively turns ON — must respect interlock
                if brightness_val > 0 and hasattr(target_device, "check_interlock") and not target_device.check_interlock():
                    _LOGGER.warning(
                        "Interlock active: cannot set brightness on '%s'",
                        device_id,
                    )
                    return
                if getattr(target_device, "is_remote", False):
                    # Sent to the device; its state comes back from there.
                    await target_device.async_set_brightness(brightness_val)
                    return
                target_device.set_brightness(brightness_val)
                await target_device.async_send_state()  # setting brightness sends no state of itself
            else:
                _LOGGER.debug("Target device not found %s.", device_id)
            return

        # Handle adjustable duration commands (set_duration)
        if msg_type == OUTPUT and command == "set_duration":
            target_device = self.outputs.get_output(device_id)
            if target_device and target_device.adjustable_duration_enabled:
                try:
                    value = float(message)
                    # HA sends value in the user-configured unit — convert to seconds
                    if target_device.duration_unit == "min":
                        seconds = value * 60
                    else:
                        seconds = value
                    target_device.set_adjustable_duration(seconds)
                    # Persist to state manager (always in seconds)
                    self._state_manager.save_attribute(
                        attr_type="adjustable_duration",
                        attribute=device_id,
                        value=target_device.adjustable_duration,
                    )
                    # Publish updated duration back to MQTT (in the user's unit)
                    if target_device.duration_unit == "min":
                        publish_value = round(target_device.adjustable_duration / 60, 2)
                    else:
                        publish_value = target_device.adjustable_duration
                    self._message_bus.send_message(
                        topic=f"{self._topic_prefix}/{OUTPUT}/{device_id}/duration",
                        payload={"value": publish_value},
                        retain=True,
                    )
                except (TypeError, ValueError):
                    _LOGGER.warning("Invalid duration value '%s' for output '%s'", message, device_id)
            else:
                _LOGGER.debug("Output '%s' does not support adjustable duration", device_id)
            return

        if msg_type == COVER:
            cover = self.covers.get_controllable(device_id)
            if cover:
                if command == "pos":
                    # Set cover position
                    try:
                        position = int(message)
                        await cover.set_cover_position(position)
                    except ValueError:
                        _LOGGER.warning("Invalid cover position value: %s", message)
                elif command == "tilt":
                    # Set cover tilt position (only for VenetianCover)
                    from boneio.components.cover.venetian import VenetianCover

                    # A group refuses tilt itself unless every member has it.
                    if isinstance(cover, VenetianCover) or getattr(cover, "is_group", False) is True:
                        try:
                            tilt = int(message)
                            await cover.set_tilt(tilt)
                        except ValueError:
                            _LOGGER.warning("Invalid cover tilt value: %s", message)
                    else:
                        _LOGGER.debug("Cover %s does not support tilt control", device_id)
                else:
                    # Handle open/close/stop/toggle actions; a tilt step may follow: "TILT_STEP_OPEN 25"
                    try:
                        name, step = split_cover_action(message)
                    except ValueError:
                        _LOGGER.warning("Invalid cover tilt step value: %s", message)
                    else:
                        action = cover_actions.get(name.upper())
                        if step is not None:
                            await getattr(cover, action)(step)
                        elif action:
                            _f = getattr(cover, action)
                            await _f()
                        else:
                            _LOGGER.debug("Cover action not exist %s.", message.upper())
            else:
                _LOGGER.debug("Cover not found %s.", device_id)
            return

        if msg_type == "group" and command == "set":
            target_device = self.outputs.get_output_group(device_id)
            if target_device and target_device.output_type != NONE:
                action_from_msg = output_actions.get(message.upper())
                if action_from_msg:
                    asyncio.create_task(getattr(target_device, action_from_msg)())
                else:
                    _LOGGER.debug("Action not exist %s.", message.upper())
            else:
                _LOGGER.debug("Target device not found %s.", device_id)
            return

        if msg_type == BUTTON and command == "set":
            # A reload, as reload_config: caused by nothing.
            with caused(None):
                if device_id == "inputs_reload" and message == "inputs_reload":
                    _LOGGER.info("Reloading events and binary sensors actions")
                    asyncio.create_task(self._reload_by_button("input", self.inputs.reload_inputs))
                elif device_id == "cover_reload" and message == "cover_reload":
                    _LOGGER.info("Reloading covers actions")
                    asyncio.create_task(self._reload_by_button(COVER, self.covers.reload_covers))
                elif device_id == "outputs_reload" and message == "outputs_reload":
                    _LOGGER.info("Reloading outputs and groups")
                    asyncio.create_task(self._reload_by_button(OUTPUT, self.outputs.reload_outputs))
            return

        if msg_type == "modbus" and command == "set_polling":
            target_device = self.modbus.get_all_coordinators().get(device_id)
            if target_device and isinstance(message, str):
                enabled = message.upper() == ON
                target_device.set_polling_enabled(enabled)
                _LOGGER.info(
                    "Modbus polling for %s set to %s via MQTT",
                    device_id,
                    "enabled" if enabled else "disabled",
                )
            else:
                _LOGGER.debug("Modbus coordinator not found: %s", device_id)
            return

        # Heat pump thermostat and hot water: cmd/modbus/<id>/heat_pump/<field>/set.
        # Before the plain "set" below, which ends the same way.
        if msg_type == "modbus" and command == "set" and len(topic_parts) == 2 and topic_parts[0] == "heat_pump":
            target_device = self.modbus.get_all_coordinators().get(device_id)
            if not target_device:
                _LOGGER.debug("Modbus coordinator not found: %s", device_id)
            elif not isinstance(message, str):
                _LOGGER.debug("Heat pump command for %s is not text: %r", device_id, message)
            else:
                try:
                    await target_device.set_heat_pump(topic_parts[1], message)
                except ModbusWriteRejected as err:
                    _LOGGER.warning("Heat pump command rejected: %s", err)
                except ModbusWriteFailed as err:
                    _LOGGER.warning("Heat pump command failed: %s", err)
            return

        if msg_type == "modbus" and command == "set":
            target_device = self.modbus.get_all_coordinators().get(device_id)
            if target_device and isinstance(message, str):
                try:
                    parsed_msg: dict = json.loads(message)
                    device_name = parsed_msg.get("device")
                    value = parsed_msg.get("value")
                    if device_name and value is not None:
                        entity = target_device.find_entity(device_name)
                        if entity:
                            await target_device.write_register(value=value, entity=entity)
                except ModbusWriteRejected as err:
                    _LOGGER.warning("Modbus write rejected: %s", err)
                except ModbusWriteFailed as err:
                    _LOGGER.warning("Modbus write failed: %s", err)
                except json.JSONDecodeError:
                    _LOGGER.warning("Invalid JSON in modbus message: %s", message)
            return

        _LOGGER.debug("Unknown message type %s.", msg_type)

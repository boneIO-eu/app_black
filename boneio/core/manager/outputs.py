"""Output manager - handles all output devices.

This module manages all output devices including:
- Relays (GPIO, MCP23017, PCF8575, PCA9685)
- Switches
- Lights
- LEDs
- Valves
- Output groups
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, Literal

from boneio.components.output.basic import BasicOutput
from boneio.components.output.buzzer import BuzzerOutput
from boneio.components.output.mcp import MCPOutput
from boneio.components.output.pca import PWMOutput
from boneio.components.output.pcf import PCFOutput
from boneio.const import (
    ADDRESS,
    COVER,
    GPIO,
    ID,
    INIT_SLEEP,
    KIND,
    MCP,
    MCP_ID,
    NONE,
    ON,
    OUTPUT,
    OUTPUT_TYPE,
    PCA,
    PCA_ID,
    PCF,
    PCF_ID,
    PIN,
    RESTORE_STATE,
    SET_BRIGHTNESS,
    output_actions,
)
from boneio.core.cause import caused
from boneio.core.config.yaml_util import section_as_started
from boneio.core.utils import TimePeriod, strip_accents
from boneio.core.utils.util import registered_id
from boneio.core.utils.util import sanitize_string
from boneio.exceptions import EntriesFailed, NotApplied, Reason, goes_on, joined, reason_of
from boneio.hardware.gpio.expanders import MCP23017, PCA9685, PCF8575
from boneio.integration.homeassistant import (
    ha_group_availabilty_message,
    ha_led_availabilty_message,
    ha_light_availabilty_message,
    ha_output_duration_number_message,
    ha_switch_availabilty_message,
    ha_valve_availabilty_message,
    set_meta,
)
from boneio.integration.interlock import SoftwareInterlockManager

if TYPE_CHECKING:
    from boneio.core.manager import Manager

_LOGGER = logging.getLogger(__name__)

# Expander class mapping
_EXPANDER_CLASS = {MCP: MCP23017, PCA: PCA9685, PCF: PCF8575}

# How often to re-check that MCP23017 expanders still hold their output
# configuration. A brown-out or electrical noise can reset an expander back to
# all-inputs, which silently stops the relays from following commanded state
# without producing a single I2C error (see MCP23017.health_check).
EXPANDER_HEALTH_CHECK_INTERVAL = TimePeriod(seconds=30)
# Keep the first check off the startup critical path.
EXPANDER_HEALTH_CHECK_INITIAL_DELAY = TimePeriod(seconds=30)
#: Seconds Home Assistant is given to drop an entity's old discovery before
#: the entity is announced on its new device.
DISCOVERY_REMOVAL_PAUSE = 1.0


# Map output_type -> HA availability message builder
_OUTPUT_HA_FUNC = {
    "light": ha_light_availabilty_message,
    "led": ha_led_availabilty_message,
    "switch": ha_switch_availabilty_message,
    "valve": ha_valve_availabilty_message,
}


def _remote_meta(payload: dict[str, Any], output_id: str, output: Any) -> None:
    """Mark a remote output's entity as on the device it drives.

    An output on a CAN module or slave is part of this installation
    (``can``); one on any other device mirrors that device (``remote``).
    """
    source = "can" if getattr(output, "remote_source", None) == "can" else "remote"
    set_meta(payload, source=source, config_id=output_id, parent=output.device_id)


class OutputManager:
    """Manages all outputs (relay, switch, light, led, valve).
    
    This manager handles:
    - Hardware expanders (MCP23017, PCF8575, PCA9685)
    - Output devices (relays, switches, lights, LEDs, valves)
    - Output groups
    - Interlock management
    - State restoration
    - Home Assistant autodiscovery
    
    Args:
        manager: Parent Manager instance
        relay_pins: List of relay configurations
        pca9685: List of PCA9685 expander configurations
        mcp23017: List of MCP23017 expander configurations
        pcf8575: List of PCF8575 expander configurations
        output_group: List of output group configurations
    """

    def __init__(
        self,
        manager: Manager,
        relay_pins: list[dict],
        pca9685: list[dict],
        mcp23017: list[dict],
        pcf8575: list[dict],
        output_group: list[dict],
    ):
        """Initialize output manager."""
        self._manager = manager
        self._outputs: dict[str, BasicOutput] = {}
        self._configured_output_groups = {}
        # (ha_type, id) of every discovery topic this manager announced for
        # its own outputs and groups. A reload removes what it no longer
        # announces; the shared types (switch, valve…) are not cleared.
        self._ha_topics: set[tuple[str, str]] = set()
        self._interlock_manager = SoftwareInterlockManager()
        self._outputs_group = output_group
        
        # Hardware expanders
        self._mcp = {}
        self._pcf = {}
        self._pca = {}
        self.grouped_outputs_by_expander = {}
        
        # Initialize hardware expanders
        self._initialize_hardware_expanders(
            mcp23017=mcp23017,
            pcf8575=pcf8575,
            pca9685=pca9685,
        )
        
        # Initialize outputs. The groups are built by the manager once the
        # remote outputs are registered too: a group may hold one.
        self._initialize_outputs(relay_pins=relay_pins, reload_config=False)

        _LOGGER.info("OutputManager initialized with %d outputs", len(self._outputs))

    def _initialize_hardware_expanders(
        self,
        mcp23017: list[dict],
        pcf8575: list[dict],
        pca9685: list[dict],
    ) -> None:
        """Initialize I2C hardware expanders (MCP23017, PCF8575, PCA9685)."""
        _LOGGER.debug("Initializing hardware expanders")
        
        self.grouped_outputs_by_expander = self._create_expander(
            expander_dict=self._mcp,
            expander_config=mcp23017,
            exp_type=MCP,
        )
        self.grouped_outputs_by_expander.update(
            self._create_expander(
                expander_dict=self._pcf,
                expander_config=pcf8575,
                exp_type=PCF,
            )
        )
        self.grouped_outputs_by_expander.update(
            self._create_expander(
                expander_dict=self._pca,
                expander_config=pca9685,
                exp_type=PCA,
            )
        )

        if self._mcp:
            self._manager.append_task(
                self._expander_health_watchdog,
                name="mcp23017_health_watchdog",
            )

    async def _expander_health_watchdog(self) -> None:
        """Periodically re-assert MCP23017 output configuration.

        An expander that has been reset back to all-inputs keeps accepting
        writes, so nothing in the write path reports a problem — the relays
        simply stop switching until something reconfigures the chip. Without
        this loop the only recovery is restarting boneIO.

        The check is a handful of I2C reads per expander, run in the default
        executor so the blocking bus access stays off the event loop.
        """
        loop = asyncio.get_running_loop()
        await asyncio.sleep(EXPANDER_HEALTH_CHECK_INITIAL_DELAY.total_seconds)
        while True:
            for expander_id, mcp in list(self._mcp.items()):
                try:
                    repaired = await loop.run_in_executor(None, mcp.health_check)
                except Exception as err:  # noqa: BLE001 - watchdog must never die
                    _LOGGER.error(
                        "Health check for MCP %s raised: %s", expander_id, err
                    )
                    continue
                if repaired:
                    _LOGGER.warning(
                        "MCP %s (0x%02X) was reconfigured by the health watchdog; "
                        "its outputs are driving again.",
                        expander_id,
                        mcp.address,
                    )
            await asyncio.sleep(EXPANDER_HEALTH_CHECK_INTERVAL.total_seconds)

    def _create_expander(
        self,
        expander_dict: dict,
        expander_config: list,
        exp_type: Literal['mcp', 'pcf', 'pca'],
    ) -> dict:
        """Create and initialize hardware expanders.
        
        Args:
            expander_dict: Dictionary to store expander instances
            expander_config: List of expander configurations
            exp_type: Type of expander (MCP, PCF, PCA)
            
        Returns:
            Dictionary of grouped outputs by expander ID
        """
        grouped_outputs = {}
        for expander in expander_config:
            id = expander[ID] or expander[ADDRESS]
            address = expander[ADDRESS]
            try:
                kwargs = {"i2c": self._manager._i2cbusio, "address": address, "reset": False}
                if exp_type == MCP:
                    kwargs["inverted"] = expander.get("inverted", None)
                    kwargs["state_manager"] = getattr(self._manager, "_state_manager", None)
                expander_dict[id] = _EXPANDER_CLASS[exp_type](**kwargs)
                sleep_time = expander.get(INIT_SLEEP, TimePeriod(seconds=0))
                if sleep_time.total_seconds > 0:
                    _LOGGER.debug(
                        "Sleeping for %ss while %s %s is initializing.",
                        sleep_time.total_seconds, exp_type, id
                    )
                    time.sleep(sleep_time.total_seconds)
                else:
                    _LOGGER.debug("%s %s is initializing.", exp_type, id)
                grouped_outputs[id] = {}
            except (TimeoutError, OSError) as err:
                error_msg = f"Can't connect to {exp_type} at address {address:#x} (ID: {id}): {err}"
                _LOGGER.error(error_msg)
                # Store error in manager for WebUI display
                if not hasattr(self._manager, '_hardware_errors'):
                    self._manager._hardware_errors = []
                self._manager._hardware_errors.append({
                    'type': 'expander',
                    'expander_type': exp_type,
                    'id': id,
                    'address': address,
                    'error': str(err),
                    'message': error_msg
                })
        return grouped_outputs

    def _configure_output_groups(self, errors: list[str] | None = None) -> None:
        """Configure output groups; ``errors`` as in :meth:`_initialize_outputs`."""
        _LOGGER.info("Configuring output groups. Found %d groups in config.", len(self._outputs_group))
        
        def get_outputs(group_id, output_list, left_out):
            outputs = []
            for x in output_list:
                x = registered_id(x, self._outputs.get)
                if x in self._outputs:
                    output = self._outputs[x]
                    if output.output_type == COVER:
                        _LOGGER.warning("You can't add cover output to group.")
                        left_out.append(Reason(f"output '{x}' drives a cover"))
                    else:
                        outputs.append(output)
                        _LOGGER.debug("Found output '%s' -> %s", x, output.id)
                else:
                    _LOGGER.warning("Output '%s' not found in _outputs. Available keys: %s", 
                                   x, list(self._outputs.keys())[:10])
                    left_out.append(Reason(f"output '{x}' not found", lacks=[x]))
            if errors is not None:
                errors.extend(joined([why], f"output group '{group_id}'") for why in left_out)
            return outputs

        def configure(group: dict) -> None:
            # Create a copy to avoid modifying the cached config
            group_copy = group.copy()
            
            member_ids = group_copy.pop("outputs")
            left_out: list[Reason] = []
            members = get_outputs(group_copy.get(ID), member_ids, left_out)
            if not members:
                _LOGGER.warning(
                    "Output group %s doesn't have any members. Omitting.", group_copy.get(ID)
                )
                raise NotApplied("no output is left in it", lacks=joined(left_out).lacks if left_out else None)
            
            _id = sanitize_string(group_copy.pop(ID))
            _name = group_copy.pop("name", _id)
            area = group_copy.pop("area", None)
            
            output_group = self._create_output_group(
                id=_id,
                name=_name,
                members=members,
                **group_copy,
            )
            
            # Store area on group object for later use
            output_group.area = area
            output_group.all_members_known = all(
                registered_id(x, self._outputs.get) in self._outputs for x in member_ids
            )
            
            self._configured_output_groups[_id] = output_group
            _LOGGER.info("Created output group '%s' with %d members, area='%s'", _id, len(members), area)
            
            # Send HA autodiscovery for group
            _announce_group(self, _id, output_group)
            
            # Send initial state to WebSocket
            self._manager.loop.create_task(self._delayed_send_state(output_group))

        for group in self._outputs_group:
            try:
                configure(group)
            except Exception as err:
                if not goes_on(err, errors):
                    raise
                _LOGGER.error("Could not set up output group '%s'", group.get(ID), exc_info=not isinstance(err, NotApplied))
                errors.append(reason_of(err, f"output group '{group.get(ID)}'"))

    def _create_output_group(self, id: str, name: str, members: list, **kwargs) -> Any:
        """Create an output group instance.
        
        Args:
            id: Group identifier
            name: Group display name
            members: List of BasicOutput instances to group
            **kwargs: Additional configuration
            
        Returns:
            OutputGroup instance
        """
        from boneio.components.group import OutputGroup
        
        return OutputGroup(
            message_bus=self._manager._message_bus,
            event_bus=self._manager._event_bus,
            topic_prefix=self._manager._topic_prefix,
            id=id,
            name=name,
            members=members,
            callback=lambda: None,
            **kwargs,
        )

    def _configure_relay(
        self,
        entity_id: str,
        name: str,
        config: dict,
        restore_state: bool = False,
    ) -> Any:
        """Configure a relay output.
        
        Args:
            relay_id: Relay identifier
            name: Display name
            config: Configuration dictionary
            restore_state: Whether to restore previous state
            
        Returns:
            Configured relay instance or None on error
        """
        output_type = config.pop(OUTPUT_TYPE)
        restored_state = (
            self._manager._state_manager.get(attr_type=OUTPUT, attr=entity_id, default_value=False)
            if restore_state
            else False
        )
        if output_type == NONE and self._manager._state_manager.get(
            attr_type=OUTPUT, attr=entity_id
        ):
            self._manager._state_manager.del_attribute(attr_type=OUTPUT, attribute=entity_id)
            restored_state = False

        # Determine output class and expander based on kind
        output_kind = config.pop(KIND)
        
        if output_kind == MCP:
            expander_id = config.pop(MCP_ID, None)
            mcp_expander = self._mcp.get(expander_id)
            if not mcp_expander:
                _LOGGER.error("No such MCP configured: %s", expander_id)
                return None
            OutputClass = MCPOutput
            extra_args = {
                "pin": config.pop(PIN),
                "mcp": mcp_expander,
                "mcp_id": expander_id,
                "output_type": output_type,
            }
        elif output_kind == PCA:
            expander_id = config.pop(PCA_ID, None)
            pca_expander = self._pca.get(expander_id)
            if not pca_expander:
                _LOGGER.error("No such PCA configured: %s", expander_id)
                return None
            OutputClass = PWMOutput
            extra_args = {
                "pin": int(config.pop(PIN)),
                "pca": pca_expander,
                "pca_id": expander_id,
                "output_type": output_type,
            }
        elif output_kind == PCF:
            expander_id = config.pop(PCF_ID, None)
            pcf_expander = self._pcf.get(expander_id)
            if not pcf_expander:
                _LOGGER.error("No such PCF configured: %s", expander_id)
                return None
            OutputClass = PCFOutput
            extra_args = {
                "pin": int(config.pop(PIN)),
                "expander": pcf_expander,
                "expander_id": expander_id,
                "output_type": output_type,
            }
        elif output_kind == GPIO:
            expander_id = GPIO
            if GPIO not in self.grouped_outputs_by_expander:
                self.grouped_outputs_by_expander[GPIO] = {}
            OutputClass = BasicOutput
            extra_args = {
                "pin": config.pop(PIN),
            }
        elif output_kind == "buzzer":
            expander_id = "buzzer"
            if "buzzer" not in self.grouped_outputs_by_expander:
                self.grouped_outputs_by_expander["buzzer"] = {}
            OutputClass = BuzzerOutput
            sysfs_path = config.pop("sysfs_path", "/sys/class/leds/boneio:buzzer/brightness")
            extra_args = {
                "sysfs_path": sysfs_path,
                "output_type": output_type,
            }
        else:
            _LOGGER.error("Unknown output kind: %s", output_kind)
            return None

        interlock_groups = config.get("interlock_group", [])
        if isinstance(interlock_groups, str):
            interlock_groups = [interlock_groups]

        relay = OutputClass(
            **config,
            message_bus=self._manager._message_bus,
            event_bus=self._manager._event_bus,
            topic_prefix=self._manager._topic_prefix,
            id=entity_id,
            restored_state=restored_state,
            interlock_manager=self._interlock_manager,
            interlock_groups=interlock_groups,
            name=name,
            **extra_args,
        )
        self._interlock_manager.register(relay, interlock_groups)
        self.grouped_outputs_by_expander[expander_id][entity_id] = relay
        relay.terminal = (expander_id, relay.pin_id)
        return relay

    def _kept_cover_relay(self, relay: BasicOutput | None, name: str, config: dict) -> BasicOutput | None:
        """The relay of a cover from before a reload, with its new name and interlock, while it is on the same terminal.

        A new one starts turned off, which would stop a moving cover that goes
        on counting its position. Nor can it start as the pin is now: the
        movement ends in a thread of its own, and one ending in between would
        leave the motor on.
        """
        kind = config.get(KIND)
        expander_id = config.get(f"{kind}_id") if kind in (MCP, PCF, PCA) else kind
        if (
            relay is None
            or getattr(relay, "is_remote", False)
            or not relay.output_type == config.get(OUTPUT_TYPE) == COVER
            or relay.terminal != (expander_id, str(config.get(PIN)))
        ):
            return None
        groups = config.get("interlock_group") or []
        groups = [groups] if isinstance(groups, str) else groups
        relay._name = name
        relay.set_interlock(self._interlock_manager, groups)
        self._interlock_manager.register(relay, groups)
        return relay

    def _expanders(self, kind: str | None) -> dict[str, Any]:
        """The expanders of a kind that work, by id."""
        return {MCP: self._mcp, PCF: self._pcf, PCA: self._pca}.get(kind, {})

    def _known_fault(self, config: dict) -> str | None:
        """Why the driver refused an output, in words of ours that say what to correct; None when it is something else."""
        kind, pin = config.get(KIND), config.get(PIN)
        expander_id = config.get(f"{kind}_id") if kind in (MCP, PCF, PCA) else kind
        if kind is None:
            return "it has no kind"
        if pin is None and kind != "buzzer":
            return "it has no pin"
        if kind in (MCP, PCF, PCA) and str(pin) not in map(str, range(16)):
            return "its pin is out of range: on an expander it is a number from 0 to 15"
        holder = next((output.id for output in self._outputs.values()
                       if getattr(output, "terminal", None) == (expander_id, str(pin))), None)
        return f"output '{holder}' is on this terminal already" if holder else None

    async def _delayed_send_state(self, output: BasicOutput) -> None:
        """Send output state after a delay, caused by nothing."""
        await asyncio.sleep(0.5)
        with caused(None):
            await output.async_send_state()
        
        # Publish initial adjustable duration value (in the user's selected unit)
        if output.adjustable_duration_enabled:
            if output.duration_unit == "min":
                publish_value = round(output.adjustable_duration / 60, 2)
            else:
                publish_value = output.adjustable_duration
            self._manager._message_bus.send_message(
                topic=f"{self._manager._topic_prefix}/{OUTPUT}/{output.id}/duration",
                payload={"value": publish_value},
                retain=True,
            )

    async def _relay_callback(self, event: Any) -> None:
        """Handle relay state change events.
        
        Saves relay state to state manager.
        
        Args:
            event: OutputEvent object containing entity_id and state (OutputState)
        """
        if not event:
            return
        
        # event is OutputEvent with entity_id and state (OutputState)
        # OutputState has 'state' field with ON/OFF value
        entity_id = getattr(event, 'entity_id', None)
        output_state = getattr(event, 'state', None)
        
        if not entity_id or not output_state:
            _LOGGER.warning("Invalid relay callback event: %s", event)
            return
        
        # Get the actual state value from OutputState
        state_value = getattr(output_state, 'state', None)
        if state_value is None:
            return
            
        # Save state to state manager
        self._manager._state_manager.save_attribute(
            attr_type=OUTPUT,
            attribute=entity_id,
            value=state_value == ON,
        )

    def get_output(self, id: str) -> BasicOutput | None:
        """Get output by ID.
        
        Args:
            id: Output identifier
            
        Returns:
            Output instance or None if not found
        """
        return self._outputs.get(id)

    def get_output_group(self, id: str) -> Any | None:
        """Get output group by ID.
        
        Args:
            id: Output group identifier
            
        Returns:
            Output group instance or None if not found
        """
        return self._configured_output_groups.get(id)

    def dead_ids(self) -> set[str]:
        """Ids, in lower case, of the outputs without their expander and of the groups that have only such ones."""
        dead = {str(e["id"]).lower() for e in self._manager._hardware_errors if e.get("type") == "output"}
        groups = {
            str(group[ID]).lower() for group in self._outputs_group
            if group.get("outputs") and self.get_output_group(sanitize_string(str(group[ID]))) is None
            and dead.issuperset(str(member).lower() for member in group["outputs"])
        }
        return dead | groups

    def boneio_output(self, output_id: str) -> str:
        """The board terminal (``boneio_output``, lower case) an output is on, or ""."""
        return getattr(self._outputs.get(output_id), "boneio_output", "") or ""

    def get_all_outputs(self) -> dict[str, BasicOutput]:
        """Get all outputs.
        
        Returns:
            Dictionary of all outputs
        """
        return self._outputs

    def get_all_output_groups(self) -> dict:
        """Get all output groups.
        
        Returns:
            Dictionary of all output groups
        """
        return self._configured_output_groups

    async def toggle_output(self, output_id: str) -> str:
        """Toggle output state.
        
        Args:
            output_id: Output identifier
            
        Returns:
            Status string ('ok', 'not_allowed', or 'not_found')
        """
        output = self._outputs.get(output_id)
        if output:
            if output.output_type == NONE or output.output_type == COVER:
                return "not_allowed"
            await output.async_toggle()
            return "ok"
        return "not_found"

    def handle_relay_command(self, device_id: str, command: str, message: str) -> None:
        """Handle MQTT relay command.
        
        Args:
            device_id: Device identifier
            command: Command type ('set' or 'set_brightness')
            message: Command payload
        """
        if command == "set":
            target_device = self._outputs.get(device_id)
            if target_device and target_device.output_type != NONE:
                action_from_msg = output_actions.get(message.upper())
                if action_from_msg:
                    getattr(target_device, action_from_msg)()
                else:
                    _LOGGER.debug("Unknown action %s for device %s", message, device_id)
            else:
                _LOGGER.debug("Target device not found %s", device_id)
                
        elif command == SET_BRIGHTNESS:
            target_device = self._outputs.get(device_id)
            if target_device and target_device.output_type != NONE and message != "":
                target_device.set_brightness(int(message))
            else:
                _LOGGER.debug("Can't set brightness for %s", device_id)

    def _initialize_outputs(
        self, 
        relay_pins: list[dict], 
        reload_config: bool = False,
        preserved_states: dict[str, bool] | None = None,
        errors: list[str] | None = None,
        unread: Iterable[str] = (),
    ) -> None:
        """Initialize outputs (relays, switches, lights, LEDs, valves).
        
        Args:
            relay_pins: List of relay configurations
            reload_config: If True, reload configuration from file and clear existing outputs
            preserved_states: Optional dict of output_id -> is_active state to preserve during reload
            errors: What failed is added here and the other outputs are built;
                an output that fails stays as it was. Without it the first
                failure is raised.
            unread: Outputs left out of ``relay_pins`` that stay as they were too.
        """
        # Remote outputs come from the remote_outputs section and are not
        # rebuilt here. They are kept as the same objects: a new one would
        # also mean a second state callback on the remote device.
        remote_outputs: dict[str, Any] = {}
        previous = dict(self._outputs)
        failed: list[str] = [*unread]
        skipped: list[dict[str, Any]] = []
        if reload_config:
            remote_outputs = {
                output_id: output
                for output_id, output in self._outputs.items()
                if getattr(output, "is_remote", False)
            }
            # Clear existing outputs and event listeners
            for output_id, output in list(self._outputs.items()):
                # Remove event listeners
                if output.output_type not in (NONE, COVER):
                    try:
                        self._manager._event_bus.remove_event_listener(
                            event_type="output",
                            entity_id=output_id,
                            listener_id=f"manager_output_{output_id}"
                        )
                    except Exception as e:
                        _LOGGER.debug(f"Could not remove event listener for {output_id}: {e}")
            self._outputs.clear()
            # Clear interlock manager to remove stale output references
            self._interlock_manager.clear()
            # The discovery cache is not cleared here: switch, light and valve
            # are shared with schedules, virtual switches, irrigation, modbus
            # and remote outputs, and the MQTT client deletes from HA any
            # discovery topic the cache does not hold. reload_outputs removes
            # the topics this manager stopped announcing.
        
        _LOGGER.debug("Initializing outputs")
        
        def set_up(_config: dict) -> None:
            # Create a copy to avoid modifying the cached config
            config_copy = _config.copy()
            
            # Handle new schema: name and id are optional
            # 1. Determine Display Name (_name)
            if "name" in config_copy:
                _name = config_copy.pop("name")
            elif "id" in config_copy:
                 # Fallback to id if name is missing
                _name = config_copy.get(ID)
            elif "boneio_output" in config_copy:
                 # Fallback to boneio_output if name and id are missing
                _name = config_copy.get("boneio_output")
            else:
                # Last resort fallback
                if errors is not None:
                    raise NotApplied("no id or name")
                _name = "unknown_output"

            # 2. Determine MQTT ID (_id)
            # Strategy: explicit 'id' > 'boneio_output' > 'name' (slugified)
            if ID in config_copy:
                _id = config_copy.pop(ID)
            elif "boneio_output" in config_copy:
                _id = config_copy.get("boneio_output")
            else:
                _id = strip_accents(_name) if _name else None

            # Skip if we couldn't determine valid id or name
            if not _id or not _name:
                _LOGGER.warning("Skipping output with missing id or name: %s", config_copy)
                if errors is not None:
                    raise NotApplied("no id or name")
                return

            restore_state = config_copy.pop(RESTORE_STATE, False)
            area = config_copy.pop("area", None)
            
            # During reload, use preserved state instead of restore_state from config
            # This prevents outputs from switching during reload
            if preserved_states is not None and _id in preserved_states:
                effective_restore_state = preserved_states[_id]
                _LOGGER.debug(f"Using preserved state for {_id}: {effective_restore_state}")
            else:
                effective_restore_state = restore_state
            
            try:
                out = self._kept_cover_relay(previous.get(_id), _name, config_copy) or self._configure_relay(
                    entity_id=_id,
                    name=_name,
                    config=config_copy,
                    restore_state=effective_restore_state,
                )
            except Exception as err:
                if why := self._known_fault(_config):
                    raise NotApplied(why) from err
                raise
            
            # Check if output was successfully configured
            if out is None:
                _LOGGER.warning("Skipping output '%s' - failed to configure (expander not available)", _id)
                # Add to hardware errors for WebUI display
                skipped.append({
                    'type': 'output',
                    'id': _id,
                    'name': _name,
                    'error': 'Expander not available',
                    'message': f"Output '{_id}' ({_name}) skipped - expander not initialized"
                })
                if errors is not None:
                    kind = _config.get(KIND)
                    there = ", ".join(f"'{name}'" for name in self._expanders(kind))
                    raise NotApplied(f"its expander is not available: {kind} '{_config.get(f'{kind}_id')}'"
                                     + (f"; there are: {there}" if there else ""))
                return
            
            # Store area on output object for later use
            out.area = area
            
            # Subscribe to output state changes
            if out.output_type not in (NONE, COVER):
                self._manager._event_bus.add_event_listener(
                    event_type="output",
                    entity_id=_id,
                    listener_id=f"manager_output_{_id}",
                    target=self._relay_callback,
                )
            
            self._outputs[_id] = out
            # The board terminal it is on: a CAN slave's output number comes from it.
            out.boneio_output = str(_config.get("boneio_output") or "").lower()
            _LOGGER.debug("Registered output: id='%s', name='%s', boneio_output='%s', area='%s'", 
                         _id, _name, _config.get("boneio_output", "N/A"), area)
            
            # Send HA autodiscovery
            if out.output_type not in (NONE, COVER):
                ha_func = _OUTPUT_HA_FUNC.get(out.output_type, ha_switch_availabilty_message)
                payload = ha_func(
                    id=_id,
                    name=_name,
                    config_helper=self._manager._config_helper,
                    area=area,
                )
                self._publish_discovery(
                    id=_id, ha_type=out.output_type, payload=payload,
                )
                
                # Adjustable duration: restore state, publish HA number discovery, publish initial value
                if out.adjustable_duration_enabled:
                    saved_dur = self._manager._state_manager.get(
                        attr_type="adjustable_duration", attr=_id, default_value=None
                    )
                    if saved_dur is not None:
                        out.restore_adjustable_duration(int(saved_dur))
                    
                    number_payload = ha_output_duration_number_message(
                        id=_id,
                        name=f"{_name} Duration",
                        min_val=out.duration_min,
                        max_val=out.duration_max,
                        unit=out.duration_unit,
                        config_helper=self._manager._config_helper,
                        output_discovery_payload=payload,
                        area=area,
                    )
                    self._publish_discovery(
                        id=f"{_id}_duration", ha_type="number", payload=number_payload,
                    )
            
            # Delayed state send
            self._manager.loop.create_task(self._delayed_send_state(out))

        for _config in relay_pins:
            try:
                set_up(_config)
            except Exception as err:
                if errors is None:
                    raise
                output_id = _config.get(ID) or _config.get("boneio_output") or strip_accents(_config.get("name") or "")
                _LOGGER.exception("Could not set up output '%s'", output_id)
                errors.append(reason_of(err, f"output '{output_id}'"))
                failed.append(output_id)

        self._keep_replaced(previous, failed)

        # Every output was looked at anew: those of an earlier look are over,
        # and one that goes on as before the reload works.
        hardware_errors = getattr(self._manager, "_hardware_errors", [])
        hardware_errors[:] = [error for error in hardware_errors if error["type"] != "output"] + [
            error for error in skipped if error["id"] not in self._outputs
        ]

        if reload_config:
            self._prune_expander_groups()

        for output_id, output in remote_outputs.items():
            if output_id in self._outputs:
                # Same rule as at startup: the local output wins.
                _LOGGER.warning(
                    "Remote output '%s' conflicts with existing output, dropping it", output_id
                )
                output.unregister()
                continue
            self._outputs[output_id] = output
            if output.interlock_groups:
                self._interlock_manager.register(output, output.interlock_groups)

    def _keep_replaced(self, previous: dict[str, BasicOutput], failed: list[str]) -> None:
        """Leave the ``failed`` outputs as they were before the reload.

        Not one whose terminal another output drives now: the two would
        switch the same relay.
        """
        taken = {getattr(output, "terminal", None) for output in self._outputs.values()}
        for output_id in failed:
            output = previous.get(output_id)
            if output is None or output_id in self._outputs or getattr(output, "is_remote", False):
                continue
            if output.terminal in taken:
                continue
            self._outputs[output_id] = output
            self._interlock_manager.register(output, output._interlock_groups)
            if output.output_type not in (NONE, COVER):
                self._manager._event_bus.add_event_listener(
                    event_type="output",
                    entity_id=output_id,
                    listener_id=f"manager_output_{output_id}",
                    target=self._relay_callback,
                )
            _announce_output(self, output_id, output)
            _LOGGER.warning("Output '%s' stays as it was before the reload", output_id)

    async def reload_outputs(self) -> None:
        """Reload output configuration from file.
        
        This reloads outputs and output groups from the config file.
        Existing outputs are cleared and recreated based on the current config.
        
        IMPORTANT: Groups must be cleaned up BEFORE outputs are cleared,
        because groups hold references to output objects. If outputs are
        cleared first, groups will try to use stale references with closed
        I2C bus connections, causing "Bad file descriptor" errors.
        
        NOTE: Current output states are preserved during reload to avoid
        unwanted switching. The actual hardware state is maintained.

        Raises:
            RuntimeError: Some outputs or groups could not be set up. Raised
                at the end: the others are reloaded, and such an output works
                as before the reload.
        """
        _LOGGER.info("Reloading output configuration")
        
        # Get config from ConfigHelper (already reloaded by Manager)
        config = self._manager._config_helper.get_config()
        
        # Get new relay pins and output groups, as start-up would have read them
        errors: list[str] = []
        def output_id_of(cfg: dict) -> str:
            """An output's ID (same logic as in _initialize_outputs)."""
            return str(cfg.get(ID) or cfg.get("boneio_output") or strip_accents(str(cfg.get("name") or "")))

        relay_pins = section_as_started(config, OUTPUT, errors, lambda cfg: output_id_of(cfg) in self._outputs)
        output_groups = section_as_started(
            config, "output_group", errors,
            lambda cfg: sanitize_string(str(cfg.get(ID))) in self._configured_output_groups,
        )

        # Build map of new areas from config for outputs
        new_output_areas = {output_id_of(cfg): cfg.get("area") for cfg in relay_pins}
        # An output whose entry does not read goes on as it was.
        unread = {output_id_of(cfg) for cfg in config.get(OUTPUT) or []} - new_output_areas.keys()
        
        # Build map of new areas from config for groups
        new_group_areas: dict[str, str | None] = {}
        for cfg in output_groups:
            group_id = cfg.get("id")
            if group_id:
                new_group_areas[group_id] = cfg.get("area")
        # Nor is a group whose entry does not read a deleted one.
        read_groups = {sanitize_string(str(cfg[ID])) for cfg in output_groups if cfg.get(ID)}
        unread_groups = {
            group_id: self._configured_output_groups[group_id]
            for cfg in config.get("output_group") or [] if cfg.get(ID)
            if (group_id := sanitize_string(str(cfg[ID]))) in self._configured_output_groups.keys() - read_groups
        }
        
        # FIRST: Check for area changes and remove old HA Discovery BEFORE clearing cache
        # This must happen before _initialize_outputs clears the autodiscovery cache
        area_changed = False
        for output_id, output in self._outputs.items():
            # Remote outputs are not in this section, so they would always
            # look moved to no area; the remote devices reload owns them.
            if getattr(output, "is_remote", False) or output_id in unread:
                continue
            old_area = getattr(output, 'area', None)
            new_area = new_output_areas.get(output_id)
            
            if old_area != new_area:
                area_changed = True
                _LOGGER.debug(
                    f"Output {output_id} area changed: {old_area} -> {new_area}, "
                    "removing old HA Discovery"
                )
                # Remove old HA Discovery for this output (pass old_area to find correct device identifier)
                self._remove_output_ha_discovery(output_id, old_area)
        
        # Check for area changes in groups
        for group_id, group in self._configured_output_groups.items():
            if group_id in unread_groups:
                continue
            old_area = getattr(group, 'area', None)
            new_area = new_group_areas.get(group_id)
            
            if old_area != new_area:
                area_changed = True
                _LOGGER.debug(
                    f"Output group {group_id} area changed: {old_area} -> {new_area}, "
                    "removing old HA Discovery"
                )
                # Remove old HA Discovery for this group
                self._remove_group_ha_discovery(group_id)
        
        # SECOND: Cleanup existing output groups before clearing outputs
        # Groups hold references to outputs, so they must be cleaned up first.
        # Their discovery stays: a group that is gone or changed type (e.g.
        # switch -> light) is removed by the diff below. Removing every group
        # here made HA delete and recreate each one on every reload.
        for group_id, group in self._configured_output_groups.items():
            if group_id in unread_groups:
                continue
            try:
                group.cleanup()
            except Exception as e:
                _LOGGER.warning(f"Error cleaning up group {group.id}: {e}")
        self._configured_output_groups.clear()
        self._configured_output_groups.update(unread_groups)
        
        # Wait for HA to process the removal before sending new discovery
        if area_changed:
            _LOGGER.debug("Waiting for HA to process discovery removal...")
            await asyncio.sleep(DISCOVERY_REMOVAL_PAUSE)
        
        # PRESERVE current output states before reload,
        # after the pause: what was switched during it counts too.
        # This prevents outputs from switching off during reload
        current_states: dict[str, bool] = {}
        for output_id, output in self._outputs.items():
            try:
                current_states[output_id] = output.is_active
            except Exception as err:
                current_states[output_id] = output.state == ON
                _LOGGER.warning("Could not read output '%s', taking its last known state: %s", output_id, err)
            _LOGGER.debug("Preserving state for %s: %s", output_id, current_states[output_id])
        
        # THIRD: Reload outputs (this clears old outputs and sends new HA discovery)
        # Pass preserved states to maintain current output states during reload
        announced_before = self._ha_topics
        self._ha_topics = set()
        replaced = dict(self._outputs)
        self._initialize_outputs(
            relay_pins=relay_pins, 
            reload_config=True,
            preserved_states=current_states,
            errors=errors,
            unread=unread,
        )
        self._take_over_timed_turns(replaced)
        for output_id, old in replaced.items():
            if output_id not in self._outputs and not getattr(old, "is_remote", False):
                old.gone = functools.partial(self._gone_is_switched, output_id, old)
            if self._outputs.get(output_id) is not old and hasattr(old, "stop_melody"):
                old.stop_melody()
        
        # FOURTH: Reload output groups with new output references
        self._outputs_group = output_groups
        self._configure_output_groups(errors)
        for group_id, group in unread_groups.items():
            _announce_group(self, group_id, group)

        # Deleted outputs, a changed type, an output now driving a cover, a
        # dropped duration number: announced before, not any more.
        for ha_type, entity_id in announced_before - self._ha_topics:
            self._unpublish_discovery(ha_type, entity_id)

        # Outputs and groups are new objects now. Covers, irrigation,
        # templates and virtual energy sensors took theirs at their own setup
        # and would keep driving and reading the old ones.
        errors += self.rebind_dependents()
        
        _LOGGER.info(
            "Output reload complete: %d outputs, %d groups",
            len(self._outputs),
            len(self._configured_output_groups)
        )
        
        # Broadcast updated states to WebSocket clients
        self._broadcast_all_states()

        if errors:  # all the rest works; whoever asked for the reload is told
            raise EntriesFailed(errors)
    
    def _take_over_timed_turns(self, replaced: dict[str, BasicOutput]) -> None:
        """Hand the timed turns the ``replaced`` outputs still had to do to the current ones.

        The turn goes with the id, as the state does. A terminal that was to
        be turned off later is turned off now when nothing drives it any more,
        or an output does that has no such turn: a new id or a cover's relay.
        """
        kept = {
            output.terminal
            for output_id, output in self._outputs.items()
            if output_id in replaced and getattr(output, "terminal", None) and output.output_type != COVER
        }
        for output_id, old in replaced.items():
            if getattr(old, "is_remote", False) or getattr(old, "_momentary_due", None) is None:
                continue
            to_turn_off = old._momentary_due[0] == ON
            current = self._outputs.get(output_id)
            if current is None or getattr(current, "is_remote", False):
                old._cancel_momentary()
                goes_on = False
            else:
                current.take_over_momentary(old)
                goes_on = current.output_type != COVER
            if to_turn_off and not goes_on:
                self.leave_off(output_id)
            if to_turn_off and old.terminal not in kept:
                try:
                    old.turn_off(timestamp=time.time())  # a time given: no turn on is armed after it
                except Exception:
                    _LOGGER.exception("Could not turn off the terminal output '%s' was on", output_id)

    def leave_off(self, output_id: str) -> None:
        """Save an output that is gone, or drives a cover now, as off: saved as on, it would come on by itself when it is back.

        Its state is followed no more, so whoever ends what it was on for says so here.
        """
        self._manager._state_manager.save_to_the_end(attr_type=OUTPUT, attribute=output_id, value=False)

    def _gone_is_switched(self, output_id: str, output: BasicOutput, on: bool) -> bool:
        """Save what an output that is gone is turned to; whether to switch its terminal, which another output may drive by now.

        Not turned on then either: it could not be turned off again. One that is
        there again under this id is no other: whoever turned the old one on, as
        a gate with its pulse, still turns that one off.
        """
        free = not any(
            name != output_id and getattr(other, "terminal", None) == output.terminal for name, other in self._outputs.items()
        )
        if output_id not in self._outputs:  # else it came back, and is followed again
            self._manager._state_manager.save_to_the_end(attr_type=OUTPUT, attribute=output_id, value=on and free)
        return free

    def _prune_expander_groups(self) -> None:
        """Drop deleted or moved outputs from ``grouped_outputs_by_expander``.

        A reload writes the rebuilt outputs into these per-expander dicts but
        never took anything out, so a deleted output stayed on its OLED screen.
        Each group gets a new dict instead of being changed in place: the OLED
        thread iterates them, and the outer dict is shared with it by
        reference, so it must stay the same object.
        """
        for expander_id, group in list(self.grouped_outputs_by_expander.items()):
            current = {
                output_id: output
                for output_id, output in group.items()
                if self._outputs.get(output_id) is output
            }
            if len(current) != len(group):
                self.grouped_outputs_by_expander[expander_id] = current

    def resolve_current(self, output: Any, include_groups: bool = False, holder: str = "") -> Any:
        """The object registered now under ``output``'s id.

        A reload rebuilds local outputs and groups as new objects, so whoever
        kept one swaps it for this. An id that is gone keeps the old object:
        the owner's own reload deals with a config that no longer has it.

        Args:
            output: The output (or group) held so far, or None.
            include_groups: Also look among output groups.
            holder: Who holds it, named in the warning when its id is gone.

        Returns:
            The current object, the old one if its id is gone, or None.
        """
        if output is None:
            return None
        current = self._outputs.get(output.id)
        if current is None and include_groups:
            current = self._configured_output_groups.get(output.id)
        if current is None:
            _LOGGER.warning(
                "%s uses output '%s', which is gone after the reload; it keeps the old object",
                holder or "Something", output.id,
            )
            return output
        return current

    def rebind_dependents(self) -> list[str]:
        """Point every subsystem holding outputs at the current objects; returns what could not be."""
        errors: list[str] = []
        for group in self._configured_output_groups.values():
            try:
                group.rebind_outputs(
                    lambda o, g=group: self.resolve_current(o, holder=f"Output group '{g.id}'")
                )
            except Exception as err:
                _LOGGER.exception("Could not rebind outputs in output group %s", group.id)
                errors.append(reason_of(err, f"output group '{group.id}'"))
        for name in ("covers", "irrigation", "templates", "sensors"):
            owner = getattr(self._manager, name, None)
            rebind = getattr(owner, "rebind_outputs", None)
            if rebind is None:
                continue
            try:
                rebind()
            except Exception as err:
                _LOGGER.exception("Could not rebind outputs in %s", name)
                errors.append(reason_of(err, name))
        return errors

    def _publish_discovery(
        self, id: str, ha_type: str, payload: dict, remote: bool = False
    ) -> None:
        """Announce an entity to HA and remember it as this manager's own.

        Args:
            id: Entity identifier.
            ha_type: HA entity type.
            payload: Discovery payload.
            remote: A remote output — announced here, but owned by the remote
                devices reload, so a reload of outputs must not remove it.
        """
        self._manager.publish_ha_discovery(id=id, ha_type=ha_type, payload=payload)
        if not remote:
            self._ha_topics.add((ha_type, id))

    def _unpublish_discovery(self, ha_type: str, entity_id: str) -> None:
        """Remove one discovery topic from HA and from the cache."""
        config_helper = self._manager._config_helper
        topic = f"{config_helper.ha_discovery_prefix}/{ha_type}/{config_helper.serial_number}/{entity_id}/config"
        _LOGGER.info("Output %s no longer announced as %s, removing %s", entity_id, ha_type, topic)
        self._manager.send_message(topic=topic, payload=None, retain=True)
        config_helper.remove_autodiscovery_msg(ha_type, topic)

    def _remove_output_ha_discovery(self, output_id: str, old_area: str | None = None) -> None:
        """Remove HA Discovery entries for an output.
        
        This sends empty payloads to all discovery topics for the output,
        which removes the entity from Home Assistant. This is needed when
        an output's area changes (different area = different device identifier).
        
        Args:
            output_id: ID of the output to remove from HA Discovery
            old_area: The previous area of the output (used to construct old device identifier)
        """
        topic_prefix = self._manager._config_helper.topic_prefix
        
        if old_area:
            if self._manager._config_helper.ha_child_devices:
                # Child devices mode: identifier is "{topic}_{device_type}_{id}_{area}"
                # We need to match the output's own device identifier
                old_device_identifier = f"{topic_prefix}_{OUTPUT}_{output_id}_{old_area}"
            else:
                # Normal mode: area sub-device identifier is "{topic}_{area}"
                old_device_identifier = f"{topic_prefix}_{old_area}"
        else:
            if self._manager._config_helper.ha_child_devices:
                # Child device without area: identifier is "{topic}_{device_type}_{id}"
                old_device_identifier = f"{topic_prefix}_{OUTPUT}_{output_id}"
            else:
                # No area = main device identifier
                old_device_identifier = topic_prefix
        
        # Find all autodiscovery topics for this output ID with the old device identifier
        matching_topics = self._manager._config_helper.get_autodiscovery_topics_for_id(
            output_id, old_device_identifier
        )
        
        if not matching_topics:
            _LOGGER.debug(
                "No matching HA Discovery topics found for output %s with device identifier '%s'. "
                "Trying without device identifier filter...",
                output_id, old_device_identifier
            )
            # Fallback: try without filtering by device identifier
            matching_topics = self._manager._config_helper.get_autodiscovery_topics_for_id(output_id)
        
        for ha_type, topic in matching_topics:
            _LOGGER.debug("Removing HA Discovery for output %s (old area: %s): %s", output_id, old_area, topic)
            # Send empty/null payload to remove from HA (HA requires zero-length retained message)
            self._manager.send_message(topic=topic, payload=None, retain=True)
            # Remove from internal cache
            self._manager._config_helper.remove_autodiscovery_msg(ha_type, topic)
            self._ha_topics.discard((ha_type, output_id))

    def _remove_group_ha_discovery(self, group_id: str) -> None:
        """Remove HA Discovery entries for a group.
        
        This sends empty payloads to all discovery topics for the group,
        which removes the entity from Home Assistant. This is needed when
        a group's type changes (e.g., from switch to light).
        
        Args:
            group_id: ID of the group to remove from HA Discovery
        """
        # Find all autodiscovery topics for this group ID
        matching_topics = self._manager._config_helper.get_autodiscovery_topics_for_id(group_id)
        
        for ha_type, topic in matching_topics:
            _LOGGER.debug(f"Removing HA Discovery for group {group_id}: {topic}")
            # Send empty/null payload to remove from HA (HA requires zero-length retained message)
            self._manager.send_message(topic=topic, payload=None, retain=True)
            # Remove from internal cache
            self._manager._config_helper.remove_autodiscovery_msg(ha_type, topic)
            self._ha_topics.discard((ha_type, group_id))

    def _broadcast_all_states(self) -> None:
        """Broadcast current state of all outputs and groups via WebSocket, caused by nothing."""
        with caused(None):  # the tasks take the context as it is here
            # Send output states
            for output in self._outputs.values():
                if output.output_type not in (NONE, COVER):
                    try:
                        self._manager.loop.create_task(output.async_send_state())
                    except Exception as e:
                        _LOGGER.debug(f"Error broadcasting output state {output.id}: {e}")

            # Send group states
            for group in self._configured_output_groups.values():
                try:
                    self._manager.loop.create_task(group.async_send_state())
                except Exception as e:
                    _LOGGER.debug(f"Error broadcasting group state {group.id}: {e}")

    async def send_ha_autodiscovery(self) -> None:
        """Send Home Assistant autodiscovery for all outputs and groups."""
        deadline = time.monotonic() + 0.015
        for items, announce in (
            (self._outputs, _announce_output),
            (self._configured_output_groups, _announce_group),
        ):
            for key, entity in tuple(items.items()):
                if time.monotonic() >= deadline:
                    await asyncio.sleep(0)
                    deadline = time.monotonic() + 0.015
                if items.get(key) is entity:
                    announce(self, key, entity)

    async def move_to_area(self, kind: Literal["output", "group"], item_id: str, area: str | None) -> None:
        """Put one output or group in ``area`` and announce it there.

        The live object stays and no pin is written. Its discovery is taken
        down and announced again in the order a reload of the section uses,
        a pause for Home Assistant between; an output's energy sensors that
        follow its area are announced again with it.
        """
        if kind == "output":
            item = self._outputs[item_id]
            self._remove_output_ha_discovery(item_id, item.area)
        else:
            item = self._configured_output_groups[item_id]
            self._remove_group_ha_discovery(item_id)
        await asyncio.sleep(DISCOVERY_REMOVAL_PAUSE)
        item.area = area
        if kind == "output":
            _announce_output(self, item_id, item)
            self._manager.sensors.announce_energy_of(item_id)
        else:
            _announce_group(self, item_id, item)


def _announce_output(outputs: OutputManager, output_id: str, output: Any) -> None:
    """Announce one output, and its duration number when it has one, as it is now."""
    # Remote outputs are published only when show_in_ha is set
    if not getattr(output, "show_in_ha", True):
        return
    remote = bool(getattr(output, "is_remote", False))
    if output.output_type not in (NONE, COVER):
        ha_func = _OUTPUT_HA_FUNC.get(output.output_type, ha_switch_availabilty_message)
        extra: dict[str, Any] = {}
        if remote and output.output_type == "light" and getattr(output, "supports_brightness", False):
            # A dimmable remote light: the state carries brightness 0-255.
            ha_func = ha_led_availabilty_message
            extra["brightness_scale"] = 255
        payload = ha_func(
            id=output_id,
            name=output.name if hasattr(output, 'name') else output_id,
            config_helper=outputs._manager._config_helper,
            area=getattr(output, 'area', None),
            **extra,
        )
        if remote:
            _remote_meta(payload, output_id, output)
        outputs._publish_discovery(
            id=output_id, ha_type=output.output_type, payload=payload, remote=remote,
        )

        # Duration number entity for adjustable outputs
        if output.adjustable_duration_enabled:
            number_payload = ha_output_duration_number_message(
                id=output_id,
                name=f"{output.name} Duration",
                min_val=output.duration_min,
                max_val=output.duration_max,
                unit=output.duration_unit,
                config_helper=outputs._manager._config_helper,
                output_discovery_payload=payload,
                area=getattr(output, 'area', None),
            )
            if remote:
                _remote_meta(number_payload, output_id, output)
            outputs._publish_discovery(
                id=f"{output_id}_duration", ha_type="number", payload=number_payload,
                remote=remote,
            )

def _announce_group(outputs: OutputManager, group_id: str, group: Any) -> None:
    """Announce one output group as it is now."""
    topic_prefix = outputs._manager._config_helper.topic_prefix
    member_unique_ids = [
        f"{topic_prefix.replace('/', '_')}_{OUTPUT}{m.id}"
        for m in group.group_members
    ]
    payload = ha_group_availabilty_message(
        id=group_id,
        name=group.name if hasattr(group, 'name') else group_id,
        config_helper=outputs._manager._config_helper,
        output_type=group.output_type,
        area=getattr(group, 'area', None),
        member_unique_ids=member_unique_ids,
    )
    # A member that was not found when the group was made may be a remote one.
    if not getattr(group, "all_members_known", False) or any(
        getattr(m, "is_remote", False) for m in group.group_members
    ):
        set_meta(payload, foreign_members=True)
    outputs._publish_discovery(
        id=group_id, ha_type=group.output_type, payload=payload,
    )

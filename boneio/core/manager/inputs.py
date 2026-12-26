"""Input manager - handles all input devices.

This module manages all input devices including:
- Event buttons (single, double, long press)
- Binary sensors (on/off states)
- Input actions and callbacks
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from boneio.components.input import (
    CANInput,
    GpioEventButton,
    GpioInputBinarySensor,
    RemoteInputBase,
)
from boneio.const import (
    ACTIONS,
    BINARY_SENSOR,
    DEVICE_CLASS,
    EVENT_ENTITY,
    HOLD_SECONDS,
    ID,
    INPUT,
    INPUT_SENSOR,
    LONG,
    PIN,
    RELEASED,
    SHOW_HA,
)
from boneio.core.cause import caused, current, resumed
from boneio.core.config.yaml_util import section_as_started
from boneio.core.manager.remote_input_registrar import RemoteInputRegistrar
from boneio.exceptions import (
    EntriesFailed,
    FailedAtStart,
    GPIOInputException,
    NotApplied,
    Reason,
    StartErrors,
    goes_on,
    reason_of,
)
from boneio.integration.homeassistant import (
    ha_binary_sensor_availabilty_message,
    ha_event_availabilty_message,
    set_meta,
)
from boneio.models.control import InputEvent

if TYPE_CHECKING:
    from boneio.core.manager import Manager

_LOGGER = logging.getLogger(__name__)

#: Seconds Home Assistant is given to drop an input's old discovery before
#: the input is announced on its new device.
DISCOVERY_REMOVAL_PAUSE = 1.0

#: Where a hold's reports have no number: reports of one hold are 0.2 s apart, the last may follow sooner. One that
#: grew by less than ``SHORT_STEP`` seconds but came ``NEW_PRESS`` seconds later than that is of another press. One
#: that grew by more may have been held up on its way, for up to ``STALL_SECONDS``: a second press within that time
#: that lasts a step longer than the first, from a source that tells each hold once, is taken for the same.
SHORT_STEP = 0.15
NEW_PRESS = 0.45
STALL_SECONDS = 20.0


@dataclass(slots=True)
class _Hold:
    """A long press being held on."""

    #: Of its last report, in seconds.
    duration: float
    #: The cause of its first report.
    cause: dict | None
    #: Its number, from a source that numbers its presses.
    press: int | None
    #: When it began, from a detector here.
    began: float | None
    #: When its last report was made.
    heard: float
    #: It was reported again a step later, so its source reports a hold periodically.
    periodic: bool = False
    #: What has run in it, for such a source: the actions, and when each repeating one last did, in ms.
    executed: set[int] = field(default_factory=set)
    repeated: dict[int, float] = field(default_factory=dict)

    def goes_on(self, event: InputEvent, duration: float) -> bool:
        """Whether a long report belongs to this hold. A number tells it even if the rounded duration did not grow."""
        if (event.press, event.began) != (self.press, self.began):
            return False
        if event.press is not None and event.made - self.heard > HOLD_SECONDS:
            return False
        grown = duration - self.duration
        if event.press == 0 and event.made - self.heard - grown > STALL_SECONDS:
            return False
        if event.press == 0 and not self.periodic and grown < SHORT_STEP:
            # Told once a hold, two presses last nearly the same.
            return event.duration is not None and grown >= 0 and event.made - self.heard - grown < NEW_PRESS
        return grown > 0 or (not grown and event.press is not None)


#: Sequences that end with a hold.
_ENDS_HELD = ("double_then_long", "single_then_long")


@dataclass(slots=True)
class _HeldSequence:
    """A sequence whose last press may be held on. It is told once; the reports of its hold are long presses."""

    event: InputEvent
    #: Which of its actions have run.
    executed: set[int]
    #: The long press being held on is its hold.
    found: bool = False

    def is_over(self, event: InputEvent) -> bool:
        """Whether nothing can follow any more: any click but a long press ends it, and one known to be of another press."""
        return event.click_type != LONG or (
            event.began is not None and self.event.began is not None and event.began != self.event.began
        )

    def goes_on(self, event: InputEvent) -> bool:
        """Whether a long press is the hold the sequence ended with."""
        if event.began is not None and self.event.began is not None:
            return event.began == self.event.began
        # From elsewhere the two carry no common number, but they began at one moment.
        held, before = event.duration or 0.0, self.event.duration or 0.0
        return held >= before and abs((event.made - held) - (self.event.made - before)) < NEW_PRESS


class InputManager:
    """Manages all inputs (event buttons, binary sensors).

    This manager handles:
    - Event buttons with multiclick detection
    - Binary sensors with state tracking
    - Input actions and callbacks
    - Dynamic input reconfiguration
    - Home Assistant autodiscovery

    Args:
        manager: Parent Manager instance
        event_pins: List of event button configurations
        binary_pins: List of binary sensor configurations
        thresholds: The ``threshold`` section; each entry becomes an input
    """

    def __init__(
        self,
        manager: Manager,
        event_pins: list[dict],
        binary_pins: list[dict],
        thresholds: list[dict] | None = None,
    ):
        """Initialize input manager."""
        self._manager = manager
        self._inputs: dict[str, GpioEventButton | GpioInputBinarySensor | RemoteInputBase] = {}
        self._event_pins = event_pins
        self._binary_pins = binary_pins
        # Remote input helper — handles ESPHome / CAN / MQTT input registration
        self._remote_registrar = RemoteInputRegistrar(
            manager,
            ha_discovery_fn=self._publish_input_ha_discovery,
        )

        # Track inputs that already had first long press published to MQTT (for single mode)
        # Maps input_id -> timestamp of last long press MQTT publish
        self._long_press_mqtt_last_ts: dict[str, float] = {}

        # The hold an input's button is in, by input id.
        self._holds: dict[str, _Hold] = {}
        # The sequence it was in just before, whose actions may wait for a longer hold.
        self._held_sequences: dict[str, _HeldSequence] = {}

        # Inputs whose presses run nothing for a while (learning mode), by id
        # -> monotonic deadline. Kept apart from _inputs so a reload keeps it.
        self._muted_until: dict[str, float] = {}

        #: Why inputs did not come up with the controller.
        self.failed_at_start: FailedAtStart = {
            ("input", "input"): StartErrors(), ("threshold", "threshold"): StartErrors()
        }
        # Configure inputs
        self._configure_inputs(errors=self.failed_at_start["input", "input"])
        # Thresholds are inputs fed by sensors; their actions target the
        # outputs, covers and virtual switches the manager built before this.
        self.register_thresholds(thresholds, self.failed_at_start["threshold", "threshold"])

        # Register global input event listener
        # This catches all input events (entity_id="" means all entities)
        self._manager._event_bus.add_event_listener(
            event_type="input",
            entity_id="",
            listener_id="input_manager",
            target=self.handle_input_event,
        )

        _LOGGER.info(
            "InputManager initialized with %d inputs (%d events, %d binary sensors)",
            len(self._inputs),
            len(event_pins),
            len(binary_pins),
        )

    def _configure_inputs(self, reload_config: bool = False, errors: list[str] | None = None) -> None:
        """Configure inputs (events and binary sensors).

        Args:
            reload_config: If True, update existing inputs
            errors: What failed is added here and the other inputs are
                configured; see ``goes_on``.
        """

        def get_input_id_from_gpio(gpio: dict, pin: str) -> str:
            """Get input ID from gpio config (same logic as in _configure_event_sensor).

            Note: boneio_input is normalized to lowercase to match yaml_util.py behavior.
            """
            if ID in gpio:
                return str(gpio.get(ID))
            elif "boneio_input" in gpio:
                # Normalize to lowercase (consistent with yaml_util.py input_mapping lookup)
                return str(gpio.get("boneio_input", pin)).lower()
            return pin

        def check_if_input_configured(input_id: str) -> bool:
            """Check if input is already configured (only blocks new configs, not reloads)."""
            if input_id in self._inputs:
                if not reload_config:
                    _LOGGER.warning("Input %s is already configured. Omitting it.", input_id)
                    if errors is not None:
                        raise NotApplied("two inputs have this id; the first one is used")
                    return True
                # During reload, we want to update existing inputs - don't block
                return False
            return False

        def configure_single_input(
            configure_sensor_func: Callable, gpio: dict, expected_class: type
        ) -> None:
            """Configure a single input (event or binary sensor).

            Args:
                configure_sensor_func: The _configure_event_sensor or _configure_binary_sensor method.
                gpio: GPIO configuration dictionary.
                expected_class: The expected class type (GpioEventButton or GpioInputBinarySensor).
            """
            # Work on a copy to avoid modifying the cached config
            gpio_copy = gpio.copy()

            try:
                pin = gpio_copy.pop(PIN)
            except (AttributeError, KeyError) as err:
                _LOGGER.error("PIN is required for input configuration: %s", err)
                if errors is not None:
                    raise NotApplied("no pin") from err
                return

            # Get input_id to check if already configured (uses same logic as _configure_*_sensor)
            input_id = get_input_id_from_gpio(gpio_copy, pin)

            if check_if_input_configured(input_id):
                return
            if errors is not None and reload_config:
                if input_id in configured:
                    raise NotApplied("two inputs have this id; the first one is used")
                configured.add(input_id)

            existing_input = self._inputs.get(input_id, None) if reload_config else None

            # Guard: if the existing input is a different class (type changed,
            # e.g. event → binary_sensor), do NOT pass it as existing_input.
            # A new object with the correct detector must be created instead.
            if existing_input is not None and not isinstance(existing_input, expected_class):
                _LOGGER.info(
                    "Input %s type changed from %s to %s, creating new input object",
                    input_id,
                    type(existing_input).__name__,
                    expected_class.__name__,
                )
                existing_input = None

            input_device = configure_sensor_func(
                gpio=gpio_copy,
                pin=pin,
                existing_input=existing_input,
                actions=self._manager.parse_actions(pin, gpio_copy.pop(ACTIONS, {})),
            )
            if input_device is None and errors is not None:
                raise NotApplied(f"its pin {pin} cannot be used")

            if input_device:
                self._inputs[input_device.id] = input_device
                if errors is not None and reload_config:
                    # The lines are requested once, at the start, and an input stays on the one it was made for.
                    if existing_input is not None and existing_input.pin != pin:
                        raise NotApplied(
                            f"it stays on pin {existing_input.pin}; it moves to {pin} after a restart", restart=True)
                    self.refuse_unused_pin(pin)

        configured: set[str] = set()  # by this reload

        # On a reload the discovery cache is left alone: an input whose HA
        # fields did not change is not re-published, so its entry must stay.
        # The MQTT client deletes any discovery topic it receives that is not
        # in the cache — including the echo of our own publish — and the cache
        # is shared with entities that are not inputs (security events, the
        # OLED button). Removed and hidden inputs take their own entries out.
        for kind, pins, configure, expected_class in (
            (EVENT_ENTITY, self._event_pins, self._configure_event_sensor, GpioEventButton),
            (BINARY_SENSOR, self._binary_pins, self._configure_binary_sensor, GpioInputBinarySensor),
        ):
            for gpio in pins:
                try:
                    configure_single_input(configure_sensor_func=configure, gpio=gpio, expected_class=expected_class)
                except Exception as err:
                    if not isinstance(err, GPIOInputException) and not goes_on(err, errors):
                        raise
                    _LOGGER.error("Failed to configure %s input: %s", kind, err)
                    if errors is not None:
                        errors.append(reason_of(err, f"{kind} '{get_input_id_from_gpio(gpio, gpio.get(PIN, ''))}'"))

    def _configure_event_sensor(
        self,
        gpio: dict,
        pin: str,
        existing_input: GpioEventButton | None = None,
        actions: dict | None = None,
    ) -> GpioEventButton | None:
        """Configure event input sensor with multiclick detection.

        Args:
            gpio: GPIO configuration dictionary
            pin: Pin name (e.g., "P8_30")
            existing_input: Existing input instance (for reload)
            actions: Dictionary of actions for different click types

        Returns:
            Configured GpioEventButton instance or None on error
        """
        actions = actions or {}
        try:
            # Determine display name (ensure it's always a string)
            if "name" in gpio:
                name: str = str(gpio.pop("name"))
            elif ID in gpio:
                name = str(gpio.get(ID, pin))
            elif "boneio_input" in gpio:
                name = str(gpio.get("boneio_input", pin))
            else:
                name = pin

            # ID strategy: explicit 'id' > 'boneio_input' > 'pin'
            # Note: boneio_input is normalized to lowercase to match yaml_util.py behavior
            if ID in gpio:
                input_id: str = str(gpio.pop(ID))
            elif "boneio_input" in gpio:
                input_id = str(gpio.get("boneio_input", pin)).lower()
            else:
                input_id = pin

            # Get area for HA assignment
            area = gpio.pop("area", None)

            # Reload: update existing input's actions and name
            if existing_input:
                # Check if HA-relevant fields changed (name, area, device_class, mqtt_sequences)
                old_name = existing_input._name if hasattr(existing_input, "_name") else None
                old_area = getattr(existing_input, "area", None)
                old_device_class = getattr(existing_input, "_device_class", None)
                new_device_class = gpio.get(DEVICE_CLASS)
                old_mqtt_sequences = existing_input.mqtt_sequences if hasattr(existing_input, "mqtt_sequences") else {}
                new_mqtt_sequences = gpio.get("mqtt_sequences", {})
                was_shown = getattr(existing_input, "show_in_ha", True)
                ha_fields_changed = (
                    (old_name != name) or (old_area != area)
                    or (old_device_class != new_device_class)
                    or (old_mqtt_sequences != new_mqtt_sequences)
                    or was_shown != gpio.get(SHOW_HA, True)
                )

                # Update actions (always - this is internal to the controller)
                existing_input.set_actions(actions=actions)

                # Update name if changed
                if hasattr(existing_input, "_name"):
                    existing_input._name = name

                # Store area on input
                existing_input.area = area
                existing_input.show_in_ha = gpio.get(SHOW_HA, True)

                # Update device_class from new config
                existing_input._device_class = gpio.get(DEVICE_CLASS)

                # Update mqtt_sequences configuration
                if hasattr(existing_input, "_mqtt_sequences"):
                    existing_input._mqtt_sequences = new_mqtt_sequences

                # Update timing parameters if this is an event button
                existing_input.update_timings(
                    double_click_duration=gpio.get("double_click_duration"),
                    long_press_duration=gpio.get("long_press_duration"),
                    sequence_window_duration=gpio.get("sequence_window_duration"),
                    sequence_mode=gpio.get("sequence_mode"),
                    actions=actions,
                    mqtt_sequences=new_mqtt_sequences,
                    enable_triple_click=gpio.get("enable_triple_click"),
                    long_press_mqtt_mode=gpio.get("long_press_mqtt_mode"),
                    max_long_press_duration=gpio.get("max_long_press_duration"),
                    bounce_time=gpio.get("bounce_time"),
                )

                # Re-send HA discovery only if HA-relevant fields changed (name, area, mqtt_sequences)
                # Actions are internal to the controller and don't need HA update
                hidden = not gpio.get(SHOW_HA, True)
                if hidden and was_shown:
                    self._unpublish_input_ha_discovery(EVENT_ENTITY, input_id)
                if hidden or ha_fields_changed:
                    if ha_fields_changed:
                        _LOGGER.debug(f"HA-relevant fields changed for {input_id}, re-sending discovery")
                    self._publish_input_ha_discovery(
                        ha_type=EVENT_ENTITY,
                        input_id=input_id,
                        name=name,
                        device_class=existing_input.device_class,
                        area=area,
                        mqtt_sequences=gpio.get("mqtt_sequences"),
                        enable_triple_click=gpio.get("enable_triple_click", False),
                        hidden=hidden,
                    )
                return existing_input

            # Create new event input
            input_device = GpioEventButton(
                pin=pin,
                name=name,
                id=input_id,
                input_type=INPUT,
                actions=actions,
                event_bus=self._manager._event_bus,
                **gpio,
            )

            # Store area on input
            input_device.area = area
            input_device.show_in_ha = gpio.get(SHOW_HA, True)

            # Register with Home Assistant
            self._publish_input_ha_discovery(
                ha_type=EVENT_ENTITY,
                input_id=input_id,
                name=name,
                device_class=input_device.device_class,
                area=area,
                mqtt_sequences=gpio.get("mqtt_sequences"),
                enable_triple_click=gpio.get("enable_triple_click", False),
                hidden=not input_device.show_in_ha,
            )

            return input_device

        except GPIOInputException as err:
            _LOGGER.error("Failed to configure event input on pin %s: %s", pin, err)
            return None

    def _configure_binary_sensor(
        self,
        gpio: dict,
        pin: str,
        existing_input: GpioInputBinarySensor | None = None,
        actions: dict | None = None,
    ) -> GpioInputBinarySensor | None:
        """Configure binary sensor input with state detection.

        Args:
            gpio: GPIO configuration dictionary
            pin: Pin name (e.g., "P8_30")
            existing_input: Existing input instance (for reload)
            actions: Dictionary of actions for different states

        Returns:
            Configured GpioInputBinarySensor instance or None on error
        """
        actions = actions or {}
        try:
            # Determine display name (ensure it's always a string)
            if "name" in gpio:
                name: str = str(gpio.pop("name"))
            elif ID in gpio:
                name = str(gpio.get(ID, pin))
            elif "boneio_input" in gpio:
                name = str(gpio.get("boneio_input", pin))
            else:
                name = pin

            # ID strategy: explicit 'id' > 'boneio_input' > 'pin'
            # Note: boneio_input is normalized to lowercase to match yaml_util.py behavior
            if ID in gpio:
                input_id: str = str(gpio.pop(ID))
            else:
                input_id = str(gpio.get("boneio_input", pin)).lower()

            # Get area for HA assignment
            area = gpio.pop("area", None)

            # Reload: update existing input's actions and name
            if existing_input:
                # Check if HA-relevant fields changed (name, area, device_class)
                old_name = existing_input._name if hasattr(existing_input, "_name") else None
                old_area = getattr(existing_input, "area", None)
                old_device_class = getattr(existing_input, "_device_class", None)
                new_device_class = gpio.get(DEVICE_CLASS)
                was_shown = getattr(existing_input, "show_in_ha", True)
                ha_fields_changed = (
                    (old_name != name) or (old_area != area)
                    or (old_device_class != new_device_class)
                    or was_shown != gpio.get(SHOW_HA, True)
                )

                # Update actions (always - this is internal to the controller)
                existing_input.set_actions(actions=actions)

                # Update name if changed
                if hasattr(existing_input, "_name"):
                    existing_input._name = name

                # Store area on input
                existing_input.area = area
                existing_input.show_in_ha = gpio.get(SHOW_HA, True)

                # Update device_class from new config
                existing_input._device_class = gpio.get(DEVICE_CLASS)

                # Apply polarity live — 'inverted' is baked into the detector at
                # construction, so without this the change only took effect after
                # an application restart.
                inverted_changed = existing_input.update_inverted(gpio.get("inverted", False))

                # Same story for the debounce window.
                existing_input.update_bounce_time(gpio.get("bounce_time"))

                # Re-send HA discovery only if HA-relevant fields changed (name, area)
                # Actions are internal to the controller and don't need HA update
                hidden = not gpio.get(SHOW_HA, True)
                if hidden and was_shown:
                    self._unpublish_input_ha_discovery(BINARY_SENSOR, input_id)
                if hidden or ha_fields_changed:
                    if ha_fields_changed:
                        _LOGGER.debug(f"HA-relevant fields changed for {input_id}, re-sending discovery")
                    self._publish_input_ha_discovery(
                        ha_type=BINARY_SENSOR,
                        input_id=input_id,
                        name=name,
                        device_class=existing_input.device_class,
                        area=area,
                        hidden=hidden,
                    )

                # Publish the current state when polarity flipped (the reported
                # state is now the opposite one) or when initial_send asks for it,
                # so the user doesn't need to restart.
                if inverted_changed or gpio.get("initial_send", False):
                    _LOGGER.debug(f"Sending current state for {input_id} after reload")
                    existing_input.send_current_state()

                return existing_input

            # Create new binary sensor input
            input_device = GpioInputBinarySensor(
                pin=pin,
                name=name,
                id=input_id,
                actions=actions,
                input_type=INPUT_SENSOR,
                event_bus=self._manager._event_bus,
                **gpio,
            )

            # Store area on input
            input_device.area = area
            input_device.show_in_ha = gpio.get(SHOW_HA, True)

            # Register with Home Assistant
            self._publish_input_ha_discovery(
                ha_type=BINARY_SENSOR,
                input_id=input_id,
                name=name,
                device_class=input_device.device_class,
                area=area,
                hidden=not input_device.show_in_ha,
            )

            return input_device

        except GPIOInputException as err:
            _LOGGER.error("Failed to configure binary sensor on pin %s: %s", pin, err)
            return None

    def get_input(self, pin: str) -> GpioEventButton | GpioInputBinarySensor | RemoteInputBase | None:
        """Get input by pin.

        Args:
            pin: Pin identifier

        Returns:
            Input instance or None if not found
        """
        return self._inputs.get(pin)

    def get_all_inputs(self) -> dict[str, GpioEventButton | GpioInputBinarySensor | RemoteInputBase]:
        """Get all inputs.

        Returns:
            Dictionary of all inputs
        """
        return self._inputs

    def get_inputs_list(self) -> list[GpioEventButton | GpioInputBinarySensor | RemoteInputBase]:
        """Get list of all inputs.

        Returns:
            List of all input instances
        """
        return list(self._inputs.values())

    def silent(self) -> list[str]:
        """Ids of the event and binary_sensor inputs that are set up and report nothing: their line is not read."""
        from boneio.hardware.gpio.input import get_gpio_manager

        found = []
        for gpio in [*self._event_pins, *self._binary_pins]:
            input_id = str(gpio.get(ID) or str(gpio.get("boneio_input") or "").lower() or gpio.get(PIN) or "")
            device = self._inputs.get(input_id)
            if device is not None and get_gpio_manager().is_unread(device.pin):
                found.append(input_id)
        return found

    @staticmethod
    def refuse_unused_pin(pin: str) -> None:
        """Raise NotApplied for a pin added since the start: the lines are requested once, then."""
        from boneio.hardware.gpio.input import get_gpio_manager

        if not get_gpio_manager().is_pin_registered(pin):
            raise NotApplied(f"its pin {pin} was not in use at the start; it works after a restart", restart=True)

    def send_current_state_for_input(self, input_id: str) -> bool:
        """Schedule sending current GPIO state for a specific input.

        Registers a callback on the GPIO manager so that send_current_state()
        runs after GPIO lines are fully configured. If the GPIO manager is
        already running, the callback executes immediately.

        Args:
            input_id: Input entity ID (boneio_input).

        Returns:
            True if the input was found and callback registered, False otherwise.
        """
        from boneio.hardware.gpio.input import get_gpio_manager

        inp = self._inputs.get(input_id)
        if inp is None:
            _LOGGER.warning("send_current_state_for_input: input '%s' not found", input_id)
            return False
        if not isinstance(inp, GpioInputBinarySensor):
            _LOGGER.warning("send_current_state_for_input: input '%s' is not a binary sensor", input_id)
            return False

        gpio_manager = get_gpio_manager(loop=inp._loop)
        gpio_manager.register_on_start_callback(inp.send_current_state)
        _LOGGER.debug("send_current_state_for_input: registered on-start callback for '%s'", input_id)
        return True

    async def reload_inputs(self) -> None:
        """Reload input configuration from file.

        This handles:
        - Updating existing inputs (actions, area, name)
        - Removing deleted inputs (from internal state and HA Discovery)
        - Adding inputs that use already-registered GPIO pins (e.g., moving from event to binary_sensor)

        Raises:
            RuntimeError: Some inputs do not work. Raised at the end: the
                others are reloaded.
        """
        _LOGGER.info("Reloading input configuration")

        # Get config from ConfigHelper (already reloaded by Manager)
        config = self._manager._config_helper.get_config()

        def input_id_of(gpio: dict) -> str:
            """An input's ID (same logic as in _configure_event_sensor/_configure_binary_sensor), or ""."""
            return str(gpio.get(ID) or str(gpio.get("boneio_input") or "").lower() or gpio.get(PIN) or "")

        # as start-up would have read them
        errors: list[str] = []
        self._event_pins, self._binary_pins = (
            section_as_started(config, section, errors, lambda gpio: input_id_of(gpio) in self._inputs)
            for section in (EVENT_ENTITY, BINARY_SENSOR)
        )

        # Build map of new inputs from config (input_id -> {pin, area, ha_type})
        new_input_map: dict[str, dict] = {
            input_id: {"pin": gpio.get(PIN), "area": gpio.get("area"), "ha_type": ha_type}
            for ha_type, gpio_list in ((EVENT_ENTITY, self._event_pins), (BINARY_SENSOR, self._binary_pins))
            for gpio in gpio_list
            if (input_id := input_id_of(gpio))
        }
        # One whose entry does not read goes on as it was.
        unread = {
            input_id_of(gpio) for section in (EVENT_ENTITY, BINARY_SENSOR) for gpio in config.get(section) or []
        } - new_input_map.keys()

        # Find inputs to remove (in current config but not in new config).
        # Only the inputs these two sections own: remote inputs and the OLED
        # button share the map but come from elsewhere, and dropping them here
        # took their HA entities away on the first reload after start.
        current_input_ids = {
            input_id
            for input_id, device in self._inputs.items()
            if input_id != "oled_button" and not isinstance(device, RemoteInputBase) and input_id not in unread
        }
        new_input_ids = set(new_input_map.keys())

        inputs_to_remove = current_input_ids - new_input_ids

        _LOGGER.info("Input reload: current=%s, new=%s, to_remove=%s", current_input_ids, new_input_ids, inputs_to_remove)

        # Detect inputs whose type changed (event <-> binary_sensor).
        # These must be removed and re-created with the correct detector class.
        inputs_type_changed: set[str] = set()
        for input_id, new_info in new_input_map.items():
            existing = self._inputs.get(input_id)
            if existing is None:
                continue
            new_ha_type = new_info["ha_type"]
            # GpioEventButton has input_type=INPUT, GpioInputBinarySensor has input_type=INPUT_SENSOR
            if new_ha_type == EVENT_ENTITY and not isinstance(existing, GpioEventButton):
                inputs_type_changed.add(input_id)
            elif new_ha_type == BINARY_SENSOR and not isinstance(existing, GpioInputBinarySensor):
                inputs_type_changed.add(input_id)

        if inputs_type_changed:
            _LOGGER.info("Input type changed for: %s — will recreate with new detector", inputs_type_changed)

        # Remove deleted inputs from internal state (GPIO pin stays registered - minimal overhead)
        ha_discovery_changed = False

        for input_id in inputs_to_remove | inputs_type_changed:
            input_device = self._inputs.get(input_id)
            if input_device:
                # Remove HA Discovery
                self._remove_input_ha_discovery(input_id)
                ha_discovery_changed = True

                # Remove from internal state (GPIO detector will be replaced by new input class)
                del self._inputs[input_id]
                # Its delayed actions belong to the config that is gone.
                self._manager.cancel_delayed_actions(input_id)
                _LOGGER.info("Removed input %s (type_changed=%s)", input_id, input_id in inputs_type_changed)

        # Check for area changes on remaining inputs
        for input_id in current_input_ids - inputs_to_remove - inputs_type_changed:
            input_device = self._inputs[input_id]
            old_area = getattr(input_device, "area", None)
            new_area = new_input_map.get(input_id, {}).get("area")

            if old_area != new_area:
                ha_discovery_changed = True
                _LOGGER.info("Input %s area changed: %s -> %s, removing old HA Discovery", input_id, old_area, new_area)
                self._remove_input_ha_discovery(input_id, moving=True)

        # Wait for HA to process the removal before sending new discovery
        if ha_discovery_changed:
            _LOGGER.debug("Waiting for HA to process discovery removal...")
            await asyncio.sleep(DISCOVERY_REMOVAL_PAUSE)

        # _configure_inputs with reload_config=True will:
        # - Update existing inputs (actions, area, name)
        # - Create new inputs for type-changed entries (old objects removed above)
        # - Add new inputs if their GPIO pin is already registered
        self._configure_inputs(reload_config=True, errors=errors)

        # Broadcast all input states to WebSocket clients
        # Global listeners will receive these events for all inputs (including new ones)
        self._broadcast_all_input_states()
        if errors:
            raise EntriesFailed(errors)

    def resend_binary_sensor_states(self) -> None:
        """Publish the pin state of every GPIO binary sensor, MQTT only.

        Called on each MQTT connect. The topics are retained, and nothing else
        corrects the broker's copy when an input changed while boneIO was off.
        Actions do not run: these are ``publish_only`` events.
        """
        for input_ in self._inputs.values():
            if isinstance(input_, GpioInputBinarySensor):
                try:
                    input_.send_current_state_when_ready()
                except Exception as e:
                    _LOGGER.debug("Error resending binary sensor state %s: %s", input_.id, e)

    def _broadcast_all_input_states(self) -> None:
        """Broadcast current state of all inputs via WebSocket.

        This is called after reload to ensure frontend receives
        the updated input list immediately.
        """
        import time

        from boneio.models.control import InputState

        timestamp = time.time()

        for input_ in self._inputs.values():
            try:
                input_state = InputState(
                    name=input_.name,
                    state=input_.last_state,
                    type=input_.input_type,
                    pin=input_.pin,
                    timestamp=timestamp,
                    boneio_input=input_.boneio_input,
                    area=input_.area,
                    remote=isinstance(input_, RemoteInputBase),
                )
                event = InputEvent(entity_id=input_.id, state=input_state, click_type=None, duration=None)
                self._manager._event_bus.trigger_event(event)
            except Exception as e:
                _LOGGER.debug("Error broadcasting input state %s: %s", input_.id, e)

    def _remove_input_ha_discovery(self, input_id: str, moving: bool = False) -> None:
        """Take an input's announcement back, from whoever it was made to.

        Args:
            input_id: ID of the input, still registered as it was announced.
            moving: It is announced again at once in another area, which is
                another device to HA. With child devices the new announcement
                replaces the old one in place.
        """
        config_helper = self._manager._config_helper
        if moving and config_helper.ha_child_devices:
            return
        device = self._inputs.get(input_id)
        ha_type = EVENT_ENTITY if isinstance(device, GpioEventButton) else BINARY_SENSOR
        if getattr(device, "show_in_ha", True):
            self._unpublish_input_ha_discovery(ha_type, input_id)
        elif config_helper.native_api_enabled is True:
            self._manager.announce_hidden(input_id, ha_type, None)

    # Sequence click types that require mqtt_sequences configuration
    SEQUENCE_CLICK_TYPES = {"double_then_long", "single_then_long", "double_then_single"}

    def _publish_input_event_to_mqtt(
        self,
        input_instance: GpioEventButton | GpioInputBinarySensor | RemoteInputBase,
        event: InputEvent,
        continued_hold: bool = False,
    ) -> None:
        """Publish input event to MQTT for Home Assistant.

        For event buttons (input_type=INPUT): sends JSON with event_type
        For binary sensors (input_type=INPUT_SENSOR): sends pressed/released state

        Sequence events (double_then_long, single_then_long, double_then_single) are only
        published if explicitly enabled in mqtt_sequences configuration.

        Args:
            input_instance: The input device instance
            event: The input event data
            continued_hold: It reports a hold again that was published already
        """
        topic_prefix = self._manager._config_helper.topic_prefix
        input_id = input_instance.id
        input_type = input_instance.input_type
        click_type = event.click_type
        topic = f"{topic_prefix}/input/{input_id}"

        if input_type == INPUT:
            # Check if this is a sequence event that requires mqtt_sequences config
            if click_type in self.SEQUENCE_CLICK_TYPES:
                _LOGGER.debug(
                    "Sequence event %s on %s, mqtt_sequences=%s, should_publish=%s",
                    click_type,
                    input_id,
                    input_instance.mqtt_sequences,
                    input_instance.should_publish_sequence_to_mqtt(click_type),
                )
                if not input_instance.should_publish_sequence_to_mqtt(click_type):
                    _LOGGER.debug(
                        "Skipping MQTT publish for sequence %s on %s (not enabled in mqtt_sequences)",
                        click_type,
                        input_id,
                    )
                    return

            # Long press MQTT mode filtering:
            # In 'single' mode, only publish the first long press event per press cycle.
            # Periodic updates (with growing duration) are skipped to avoid
            # triggering repeated actions in Node-RED or other MQTT consumers.
            # A new press cycle is detected when duration resets (new duration < last duration).
            if click_type == LONG:
                mqtt_mode = getattr(input_instance, "long_press_mqtt_mode", "single")
                if mqtt_mode == "single":
                    current_duration = event.duration or 0.0
                    last_duration = self._long_press_mqtt_last_ts.get(input_id, 0.0)
                    if continued_hold or (current_duration > last_duration and last_duration > 0.0):
                        # Duration is growing — this is a periodic update, skip it
                        _LOGGER.debug(
                            "Skipping periodic long press MQTT for %s (mode=single, duration=%.3f > last=%.3f)",
                            input_id,
                            current_duration,
                            last_duration,
                        )
                        self._long_press_mqtt_last_ts[input_id] = current_duration
                        return
                    # New press cycle (duration reset) or first long press — publish
                    self._long_press_mqtt_last_ts[input_id] = current_duration
            else:
                # Any non-long event clears the tracking
                self._long_press_mqtt_last_ts.pop(input_id, None)

            event_payload: dict[str, str | float | None] = {"event_type": click_type}
            if event.duration is not None:
                event_payload["duration"] = round(event.duration, 3)

            self._manager.send_message(
                topic=topic,
                payload=json.dumps(event_payload),
            )
            _LOGGER.debug("Published event to MQTT: topic=%s, payload=%s", topic, event_payload)

        elif input_type == INPUT_SENSOR:
            payload = str(click_type)  # "pressed" or "released"

            # Retained: a float switch can hold one position for weeks, and
            # without the broker's copy HA shows `unknown` after every restart
            # until the input moves. Events above stay unretained — a click
            # replayed on subscribe would be a click that never happened.
            self._manager.send_message(
                topic=topic,
                payload=payload,
                retain=True,
            )
            _LOGGER.debug("Published binary sensor state to MQTT: topic=%s, payload=%s", topic, payload)

    def mute(self, input_id: str, seconds: float) -> None:
        """Run no actions for this input's presses for ``seconds``; 0 ends it."""
        if seconds > 0:
            self._muted_until[input_id] = time.monotonic() + seconds
        else:
            self._muted_until.pop(input_id, None)

    def muted_for(self, input_id: str) -> float:
        """Seconds this input stays muted, 0 when it is not."""
        left = self._muted_until.get(input_id, 0.0) - time.monotonic()
        if left <= 0:
            self._muted_until.pop(input_id, None)
            return 0.0
        return left

    async def handle_input_event(self, event: InputEvent) -> None:
        """Handle an input event; its publication and everything it starts are caused by the input.

        A state sync (``publish_only``) is caused by nothing. What was told too
        late to act on is caused by the input, and is of no hold. A long press held
        on is reported again with a growing duration; those reports belong to
        the same hold and carry the cause of its first long press. Any other
        click, a duration that starts again, or another press ends the hold; a
        state sync does not.
        """
        hold = self._holds.get(event.entity_id)
        duration = event.duration or 0.0
        if event.click_type == LONG and hold is not None and hold.goes_on(event, duration):
            hold.periodic = hold.periodic or duration - hold.duration >= SHORT_STEP
            hold.duration, hold.heard = duration, event.made
            with resumed(hold.cause):
                await self._handle_input_event(event, continued_hold=True)
            return
        input_instance = self._inputs.get(event.entity_id)
        name = getattr(input_instance, "name", None)
        click = event.click_type or event.late
        with caused(
            None if event.publish_only or not click else "input",
            id=event.entity_id,
            name=None if name == event.entity_id else name,
            event_type=click,
        ):
            if event.click_type == LONG:
                self._holds[event.entity_id] = _Hold(duration, current(), event.press, event.began, event.made)
                # Its first report is published whatever the last hold's duration was.
                self._long_press_mqtt_last_ts.pop(event.entity_id, None)
            elif event.click_type:
                self._holds.pop(event.entity_id, None)
            await self._handle_input_event(event)

    async def _handle_input_event(self, event: InputEvent, continued_hold: bool = False) -> None:
        """Handle input event from EventBus.

        A long event that continues a hold does not cancel delayed actions:
        the hold cancelled them once, on its first long event, and what that
        event scheduled belongs to the same hold.

        Called when an input (event or binary_sensor) triggers.
        This is the central handler for all input events.

        Args:
            event_data: Event data containing:
                - entity_id: Input identifier
                - click_type: Type of click (pressed, released, single, double, long)
                - duration: Duration of the event
                - event_state: Input state information
        """

        if event.late:
            self._handle_late(event)
            return
        if not event.entity_id or not event.click_type:
            # State-sync events (e.g. from _broadcast_all_input_states after reload)
            # have click_type=None — this is expected, not an error.
            _LOGGER.debug(
                "Ignoring input event without click_type (state sync): entity_id=%s",
                event.entity_id,
            )
            if event.hold_lost and (lost := self._inputs.get(event.entity_id)):
                # For what waits to be cancelled, a release that cannot be heard is a release.
                self._cancel_delayed_if_matching(lost, event.entity_id, RELEASED)
            return
        # Get the input instance and retrieve actions for this click type
        input_instance = self._inputs.get(event.entity_id)
        if not input_instance:
            _LOGGER.warning("Input %s not found for event handling", event.entity_id)
            return

        actions = input_instance.get_actions_of_click(event.click_type)

        _LOGGER.debug(
            "Handling input event: entity_id=%s, click_type=%s, actions=%d",
            event.entity_id,
            event.click_type,
            len(actions),
        )

        # Send event to MQTT for Home Assistant
        self._publish_input_event_to_mqtt(input_instance, event, continued_hold)

        # If publish_only is set, skip action execution AND template routing.
        # publish_only events come from initial state sync (binary_sensor
        # initial_send) — routing them to gate covers would cause spurious
        # state transitions that trigger HA automations on every restart.
        # Gate covers read sensor state silently during their own start().
        if event.publish_only:
            _LOGGER.debug("Skipping actions and template routing for %s (publish_only=True)", event.entity_id)
            return
        # Muted while someone learns which button this is: still published
        # (Home Assistant keeps the right state), but no action, gate or alarm.
        if self.muted_for(event.entity_id):
            _LOGGER.info("Input %s is muted for learning, %s runs nothing", event.entity_id, event.click_type)
            return

        # Route to template entities (gate covers, alarm panels)
        self._manager.templates.on_input_event(event.entity_id, event.click_type)

        # Cancel pending delayed actions if this event matches delay_cancel_on
        # Check ALL click types' actions for delay_cancel_on (not just current click_type)
        if not continued_hold:
            self._cancel_delayed_if_matching(input_instance, event.entity_id, event.click_type)

        if (sequence := self._held_sequences.get(event.entity_id)) is not None:
            if sequence.is_over(event):
                del self._held_sequences[event.entity_id]
            else:
                # A report held up on its way does not fit by its time. Of a hold
                # already found it is all the same; else the next one may fit.
                sequence.found = (continued_hold and sequence.found) or sequence.goes_on(event)
                if sequence.found:
                    await self._go_on_with_sequence(input_instance, sequence, event.duration)

        # Execute actions with duration threshold support
        if actions and event.click_type == LONG:
            # What this hold has run already: kept by the detector, or with the
            # hold when the source numbers its presses.
            hold = self._holds[event.entity_id] if event.press is not None else None
            detector = getattr(input_instance, "_detector", None)
            if hold:
                executed_actions, last_repeat_times = hold.executed, hold.repeated
            else:
                executed_actions = getattr(detector._state, "executed_long_actions", set()) if detector else set()
                last_repeat_times = getattr(detector._state, "last_repeat_times", {}) if detector else {}

            # Lazy evaluation: Check if there are any pending actions
            duration_ms = (event.duration or 0) * 1000
            has_pending_actions = False
            for idx, action in enumerate(actions):
                is_repeat = action.get("repeat", False)
                if is_repeat:
                    # Repeat actions are always potentially pending (throttled in execute_actions)
                    repeat_interval_ms = action.get("repeat_interval", 1000)
                    last_time = last_repeat_times.get(idx, 0.0)
                    if last_time == 0 or (duration_ms - last_time) >= repeat_interval_ms:
                        has_pending_actions = True
                        break
                    continue
                if idx in executed_actions:
                    continue  # Already executed
                min_dur = action.get("min_duration")
                max_dur = action.get("max_duration")
                if min_dur is not None or max_dur is not None:
                    # Has duration thresholds - might need to execute
                    has_pending_actions = True
                    break
                elif not executed_actions:
                    # No thresholds and nothing executed yet - first event
                    has_pending_actions = True
                    break

            # Skip execute_actions if no pending actions (optimization for periodic events)
            if not has_pending_actions:
                _LOGGER.debug(
                    "Skipping execute_actions for %s - no pending actions (executed=%s)",
                    event.entity_id,
                    executed_actions,
                )
            else:
                # Execute actions with duration checking
                new_executed = await self._manager.execute_actions(
                    actions=actions,
                    duration=event.duration,
                    executed_actions=executed_actions,
                    last_repeat_times=last_repeat_times,
                    input_id=event.entity_id,
                )

                # Update detector state
                if hold:
                    hold.executed = new_executed
                elif detector:
                    detector._state.executed_long_actions = new_executed
                    detector._state.last_repeat_times = last_repeat_times
        elif actions and event.click_type in _ENDS_HELD:
            executed = await self._manager.execute_actions(
                actions=actions, duration=event.duration, input_id=event.entity_id
            )
            if event.duration is not None:
                self._held_sequences[event.entity_id] = _HeldSequence(event, executed)
        elif actions:
            # Non-long events - execute all actions normally
            await self._manager.execute_actions(actions=actions, input_id=event.entity_id)

    async def _go_on_with_sequence(
        self,
        input_instance: GpioEventButton | GpioInputBinarySensor | RemoteInputBase,
        sequence: _HeldSequence,
        duration: float | None,
    ) -> None:
        """Run what a sequence's actions still wait for, now that its last press has been held for ``duration``."""
        for idx, action in enumerate(input_instance.get_actions_of_click(sequence.event.click_type)):
            if not action.get("min_duration") or idx in sequence.executed:
                continue
            if await self._manager.execute_actions([action], duration=duration, input_id=sequence.event.entity_id):
                sequence.executed.add(idx)

    def _handle_late(self, event: InputEvent) -> None:
        """What was told too late to act on: no action runs, but what follows the input's state hears of it.

        That is the alarm and the gate covers, and the delayed actions it
        cancels, unless the input is muted. The state of a binary sensor is
        published as any other, a press is not.
        """
        input_instance = self._inputs.get(event.entity_id)
        if input_instance is None:
            return
        if input_instance.input_type == INPUT_SENSOR:
            self._publish_input_event_to_mqtt(input_instance, replace(event, click_type=event.late))
        if self.muted_for(event.entity_id):
            _LOGGER.info("Input %s is muted for learning, a late %s reaches nothing", event.entity_id, event.late)
            return
        self._manager.templates.on_input_event(event.entity_id, event.late)
        self._cancel_delayed_if_matching(input_instance, event.entity_id, event.late)

    def _cancel_delayed_if_matching(
        self,
        input_instance: GpioEventButton | GpioInputBinarySensor | RemoteInputBase,
        entity_id: str,
        click_type: str,
    ) -> None:
        """Cancel pending delayed actions if this event matches delay_cancel_on.

        Scans ALL click types' actions (not just the current) to find
        any with ``delay_cancel_on`` containing the current ``click_type``.
        If a match is found and there are pending delayed tasks for this
        input, they are cancelled.

        Args:
            input_instance: The input that triggered the event
            entity_id: Input entity ID
            click_type: The event type that just occurred (e.g. 'pressed')
        """
        # Quick check: any pending tasks for this input?
        if entity_id not in self._manager._pending_delayed_actions:
            return

        # Check all click types for delay_cancel_on matching current event
        all_actions = input_instance._actions
        should_cancel = False
        for _ct, action_list in all_actions.items():
            for action_def in action_list:
                cancel_events = action_def.get("delay_cancel_on", [])
                if click_type in cancel_events:
                    should_cancel = True
                    break
            if should_cancel:
                break

        if should_cancel:
            self._manager.cancel_delayed_actions(entity_id)

    async def send_ha_autodiscovery(self) -> None:
        """Send Home Assistant autodiscovery for all inputs.

        This is typically handled during input configuration,
        but can be called manually if needed.
        """
        # A large announcement burst must leave time for GPIO and CAN.
        # A reload between batches can replace or remove an input.
        deadline = time.monotonic() + 0.015
        for pin, input_device in tuple(self._inputs.items()):
            if time.monotonic() >= deadline:
                await asyncio.sleep(0)
                deadline = time.monotonic() + 0.015
            if self._inputs.get(pin) is not input_device:
                continue
            try:
                self._announce_input(input_device.id if hasattr(input_device, "id") else pin, input_device)
            except Exception as err:
                _LOGGER.error("Failed to send HA discovery for input %s: %s", pin, err)

    def _announce_input(self, input_id: str, input_device: Any) -> None:
        """Announce one input as it is now; one hidden from HA to the native API only, a remote one not at all."""
        hidden = not getattr(input_device, "show_in_ha", True)
        if hidden and isinstance(input_device, RemoteInputBase):
            return
        input_name = input_device.name if hasattr(input_device, "name") else input_id
        input_area = getattr(input_device, "area", None)

        # Determine HA type from input class/mode
        if isinstance(input_device, GpioEventButton):
            self._publish_input_ha_discovery(
                ha_type=EVENT_ENTITY,
                input_id=input_id,
                name=input_name,
                device_class=input_device.device_class,
                area=input_area,
                mqtt_sequences=input_device.mqtt_sequences,
                enable_triple_click=getattr(
                    input_device._detector,
                    "_enable_triple_click",
                    False,
                ),
                hidden=hidden,
            )
        elif isinstance(input_device, RemoteInputBase):
            ha_type = EVENT_ENTITY if input_device.mode == "event" else BINARY_SENSOR
            self._publish_input_ha_discovery(
                ha_type=ha_type,
                input_id=input_id,
                name=input_name,
                device_class=input_device.device_class,
                area=input_area,
                mqtt_sequences=getattr(input_device, "mqtt_sequences", None),
                enable_triple_click=getattr(input_device, "_enable_triple_click", False),
                extra_availability_topic=getattr(input_device, "availability_topic", None),
                ha_device=getattr(input_device, "ha_device", None),
                remote_device=getattr(input_device, "_device_id", None),
                remote_source="can" if isinstance(input_device, CANInput) else None,
            )
        elif isinstance(input_device, GpioInputBinarySensor):
            self._publish_input_ha_discovery(
                ha_type=BINARY_SENSOR,
                input_id=input_id,
                name=input_name,
                device_class=input_device.device_class,
                area=input_area,
                hidden=hidden,
            )

    async def move_to_area(self, input_id: str, area: str | None) -> None:
        """Put one input in ``area`` and announce it there.

        The live input stays, and with it its detector and its pin. As a
        reload of the inputs does, the old discovery is taken down, Home
        Assistant given a pause, and the input announced again.
        """
        input_device = self._inputs[input_id]
        self._remove_input_ha_discovery(input_id, moving=True)
        await asyncio.sleep(DISCOVERY_REMOVAL_PAUSE)
        input_device.area = area
        self._announce_input(input_id, input_device)

    async def register_startup_inputs(
        self, devices: Any, entries: list[dict[str, Any]], errors: list[str] | None = None
    ) -> None:
        """Keep the loop responsive while binding a whole remote board."""
        deadline = time.monotonic() + 0.015
        for _ in self._remote_registrar.register_steps(self._inputs, devices, entries, errors):
            if time.monotonic() >= deadline:
                await asyncio.sleep(0)
                deadline = time.monotonic() + 0.015

    def register_remote_inputs(
        self,
        remote_device_manager: Any,
        remote_inputs_config: list[dict[str, Any]] | None = None,
        errors: list[str] | None = None,
    ) -> None:
        """Register remote inputs — delegates to :class:`RemoteInputRegistrar`.

        Args:
            remote_device_manager: Initialized :class:`RemoteDeviceManager`.
            remote_inputs_config: List of remote input dicts from
                ``config['remote_inputs']``.
            errors: Why an entry is not registered is added here.
        """
        self._remote_registrar.register_all(self._inputs, remote_device_manager, remote_inputs_config, errors)

    # Keep backward-compatible alias
    register_esphome_binary_sensors = register_remote_inputs

    def unregister_remote_inputs(self) -> None:
        """Remove all remote (virtual) input instances.

        Used during remote device reload to clean up before re-registering.
        """
        self._remote_registrar.unregister_all(self._inputs)

    # Keep backward-compatible alias
    unregister_esphome_binary_sensors = unregister_remote_inputs

    def register_thresholds(
        self, thresholds_config: list[dict[str, Any]] | None, errors: list[str] | None = None
    ) -> None:
        """Register the ``threshold`` section — delegates to :class:`RemoteInputRegistrar`."""
        self._remote_registrar.register_thresholds(self._inputs, thresholds_config, errors)

    def unregister_thresholds(self) -> None:
        """Remove every threshold and its sensor listener."""
        self._remote_registrar.unregister_thresholds(self._inputs)

    # ------------------------------------------------------------------
    # HA Discovery helpers
    # ------------------------------------------------------------------

    def _publish_input_ha_discovery(
        self,
        *,
        ha_type: str,
        input_id: str,
        name: str,
        device_class: str | None = None,
        area: str | None = None,
        mqtt_sequences: dict | None = None,
        enable_triple_click: bool = False,
        extra_availability_topic: str | None = None,
        ha_device: dict | None = None,
        remote_device: str | None = None,
        remote_source: str | None = None,
        hidden: bool = False,
    ) -> None:
        """Build and publish HA autodiscovery payload for an input.

        Handles both ``EVENT_ENTITY`` and ``BINARY_SENSOR`` types.
        This is the single entry point for all HA discovery calls in
        :class:`InputManager`, avoiding code duplication.

        Args:
            ha_type: HA entity type constant (EVENT_ENTITY or BINARY_SENSOR).
            input_id: Unique input identifier.
            name: Human-readable name.
            device_class: Optional HA device class (e.g. "motion", "door").
            area: Optional area name.
            mqtt_sequences: Event-mode only — MQTT sequence definitions.
            enable_triple_click: Event-mode only — whether triple click is on.
            extra_availability_topic: A second topic the entity also needs
                "online" on - the CAN module the input is on.
            ha_device: The device the input is on instead of this
                controller (a slave Black's input). An input given an area
                stays in the area's sub-device.
            remote_device: The remote device the input is on, if any.
            remote_source: Its protocol. An input over CAN is part of this
                installation (``can``); any other mirrors its device
                (``remote``).
            hidden: Hidden from HA: only the native API is told, if it is on.
                The screen's own button is no input of the configuration, so
                nobody is.
        """
        if hidden and (input_id == "oled_button" or self._manager._config_helper.native_api_enabled is not True):
            return
        extra: dict = {}
        if extra_availability_topic:
            extra = {
                "availability": [
                    {"topic": f"{self._manager._config_helper.topic_prefix}/state"},
                    {"topic": extra_availability_topic},
                ],
                "availability_mode": "all",
            }
        if ha_type == EVENT_ENTITY:
            payload = ha_event_availabilty_message(
                id=input_id,
                name=name,
                config_helper=self._manager._config_helper,
                device_class=device_class,
                area=area,
                mqtt_sequences=mqtt_sequences,
                enable_triple_click=enable_triple_click,
                **extra,
            )
        else:
            payload = ha_binary_sensor_availabilty_message(
                id=input_id,
                name=name,
                config_helper=self._manager._config_helper,
                device_class=device_class,
                area=area,
                **extra,
            )
        if ha_device and not area:
            payload["device"] = ha_device
            payload["name"] = name  # child-device mode names the entity after its device
        if remote_device:
            set_meta(payload, source="can" if remote_source == "can" else "remote", parent=remote_device)
        announce = self._manager.announce_hidden if hidden else self._manager.publish_ha_discovery
        announce(
            id=input_id,
            ha_type=ha_type,
            payload=payload,
        )

    def _unpublish_input_ha_discovery(self, ha_type: str, input_id: str) -> None:
        """Take an input out of Home Assistant and out of the discovery cache.

        Args:
            ha_type: HA entity type the input was published as.
            input_id: Unique input identifier.
        """
        config_helper = self._manager._config_helper
        topic = f"{config_helper.ha_discovery_prefix}/{ha_type}/{config_helper.serial_number}/{input_id}/config"
        _LOGGER.info("Input %s no longer announced to HA, removing discovery %s", input_id, topic)
        self._manager.send_message(topic=topic, payload=None, retain=True)
        config_helper.remove_autodiscovery_msg(ha_type, topic)

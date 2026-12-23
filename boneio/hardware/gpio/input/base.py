"""Base class for GPIO inputs using libgpiod.

This module provides the base class for all GPIO input types.
It handles low-level GPIO operations and event processing.
"""

from __future__ import annotations

import asyncio
import logging
import time

from boneio.const import BOUNCE_TIME_MAX_MS, PRESSED, RELEASED, ClickTypes
from boneio.core.events import EventBus
from boneio.core.utils.timeperiod import parse_time_to_ms
from boneio.models.control import InputEvent, InputState

_LOGGER = logging.getLogger(__name__)

# Fallback debounce when a config carries no bounce_time at all. The per-type
# schema defaults (120ms binary_sensor, 30ms event) normally win long before
# this, via the section models at startup or the update_* methods on reload.
DEFAULT_BOUNCE_TIME_MS = 50


def warn_if_bounce_too_long(seconds: float, name: str | None, pin: str | None) -> None:
    """Log a debounce past what the panel accepts.

    The panel refuses such a value on save, but one already in a config (or
    written by hand) still loads — refusing it would stop the controller.
    """
    if seconds * 1000 > BOUNCE_TIME_MAX_MS:
        _LOGGER.warning(
            "Input %s (%s): bounce_time %.0fms is over the %dms limit; "
            "presses shorter than that are ignored",
            name,
            pin,
            seconds * 1000,
            BOUNCE_TIME_MAX_MS,
        )


class GpioBaseClass:
    """Base class for GPIO inputs.

    This class provides common functionality for all GPIO input types:
    - Pin configuration and reading
    - Bounce time handling
    - Event publishing to EventBus
    - Action management

    Subclasses should implement specific input behavior (binary sensor, event button, etc.)

    Args:
        pin: GPIO pin name (e.g., "P8_30")
        name: Human-readable name
        actions: Dictionary of actions for different click types
        input_type: Type of input (e.g., "event", "binary_sensor")
        event_bus: EventBus instance for publishing events
        boneio_input: Optional BoneIO input identifier
        **kwargs: Additional options (bounce_time, etc.)

    Example:
        >>> class MyInput(GpioBaseClass):
        ...     def __init__(self, **kwargs):
        ...         super().__init__(input_type="custom", **kwargs)
    """

    def __init__(
        self,
        pin: str,
        name: str,
        actions: dict,
        input_type: str,
        event_bus: EventBus,
        id: str | None = None,
        boneio_input: str = "",
        **kwargs,
    ) -> None:
        """Initialize GPIO input base class."""
        self._pin = pin
        # A TimePeriod at startup, where validation has coerced it — but the
        # hot-reload path reads the YAML without validation, so an input added
        # while the app runs arrives with a bare number of milliseconds (WebUI)
        # or a string such as "30ms" (hand-written config).
        self._bounce_time = (
            parse_time_to_ms(kwargs.get("bounce_time"), DEFAULT_BOUNCE_TIME_MS) / 1000.0
        )
        self._loop = asyncio.get_running_loop()
        self._name = name
        warn_if_bounce_too_long(self._bounce_time, name, pin)
        self._actions = actions
        self._input_type = input_type
        # Normalize boneio_input to lowercase for consistent ID matching
        self._boneio_input = boneio_input.lower() if boneio_input else boneio_input
        self._id = id or self._boneio_input or pin
        self._click_type = (PRESSED, RELEASED)
        self._state = False  # Will be updated by subclass
        self._last_state = "Unknown"
        self._last_timestamp = 0.0
        self._event_bus = event_bus
        self._event_lock = asyncio.Lock()
        self.area: str | None = None  # HA area/room assignment
        # MQTT sequences configuration - which sequences to publish to MQTT
        mqtt_seq = kwargs.get("mqtt_sequences")
        self._mqtt_sequences: dict[str, bool] = mqtt_seq if isinstance(mqtt_seq, dict) else {}
        # Sequence mode: 'immediate' or 'exclusive'
        self._sequence_mode: str = kwargs.get("sequence_mode", "exclusive")
        # Long press MQTT mode: 'single' (only first + final) or 'periodic' (all events with duration)
        self._long_press_mqtt_mode: str = kwargs.get("long_press_mqtt_mode", "single")
        # Device class for HA discovery (e.g. "button", "doorbell", "motion")
        self._device_class: str | None = kwargs.get("device_class")

    @property
    def boneio_input(self) -> str:
        """Get BoneIO input identifier.

        Returns:
            BoneIO input identifier string
        """
        return self._boneio_input or ""

    def press_callback(
        self,
        click_type: ClickTypes,
        duration: float | None = None,
        start_time: float | None = None,
        began: float | None = None,
    ) -> None:
        """Handle press callback - schedule async processing.

        This method is called from GpioManager when a GPIO event occurs.
        It schedules async processing to avoid blocking the GPIO event loop.

        Args:
            click_type: Type of click (pressed, released, single, double, long)
            duration: Duration of the press in seconds (for long press)
            start_time: Start time of the press (for duration calculation)
            began: Loop time the press began, from a click detector
        """
        asyncio.create_task(self._handle_press_with_lock(click_type, duration, start_time, began))

    async def _handle_press_with_lock(
        self,
        click_type: ClickTypes,
        duration: float | None = None,
        start_time: float | None = None,
        began: float | None = None,
    ):
        """Handle press event with a lock to ensure sequential execution.

        This method publishes the event to EventBus for any listeners
        (Manager, MQTT, etc.) to process.

        Args:
            click_type: Type of click
            duration: Duration of the press
            start_time: Start time of the press
            began: Loop time the press began
        """
        async with self._event_lock:
            self._last_timestamp = time.time()
            self._last_state = click_type

            _LOGGER.debug(
                "Input event: %s on %s (%s), entity_id=%s, duration=%s",
                click_type.upper(),
                self._name,
                self._pin,
                self.id,
                duration,
            )

            # Create event state
            event = InputState(
                name=self.name,
                pin=self._pin,
                state=self.last_state,
                type=self.input_type,
                timestamp=self.last_press_timestamp,
                boneio_input=self.boneio_input,
                area=self.area,
            )

            self._event_bus.trigger_event(
                InputEvent(
                    entity_id=self.id,
                    click_type=click_type,
                    duration=duration,
                    state=event,
                    began=began,
                )
            )

    def set_actions(self, actions: dict) -> None:
        """Set actions for this input.

        Args:
            actions: Dictionary mapping click types to action lists
        """
        self._actions = actions

    def get_actions_of_click(self, click_type: ClickTypes) -> list:
        """Get actions for a specific click type.

        Args:
            click_type: Type of click

        Returns:
            List of actions for the click type
        """
        return self._actions.get(click_type, [])

    @property
    def name(self) -> str:
        """Get input name.

        Returns:
            Human-readable name
        """
        return self._name

    @property
    def pin(self) -> str:
        """Get configured pin.

        Returns:
            Pin name (e.g., "P8_30")
        """
        return self._pin

    @property
    def id(self) -> str:
        """Get input ID.

        Returns user-defined ID, boneio_input, or pin as fallback.

        Returns:
            Input identifier (e.g., "IN_01" or user-defined ID)
        """
        return self._id

    @property
    def device_class(self) -> str | None:
        """Get HA device class.

        Returns:
            Device class string (e.g., "button", "doorbell", "motion") or None
        """
        return self._device_class

    @property
    def last_state(self) -> str:
        """Get last state.

        Returns:
            Last click type or "Unknown"
        """
        return self._last_state

    @property
    def is_active(self) -> bool:
        """Whether the input is currently in the active (pressed) state.

        Used by the action conditions system to evaluate ``is_on`` / ``is_off``
        checks for binary sensors.

        Returns:
            True if the input is currently pressed/active.
        """
        return self._state

    @property
    def input_type(self) -> str:
        """Get input type.

        Returns:
            Input type string (e.g., "event", "binary_sensor")
        """
        return self._input_type

    @property
    def last_press_timestamp(self) -> float:
        """Get timestamp of last press.

        Returns:
            Unix timestamp
        """
        return self._last_timestamp

    @property
    def long_press_mqtt_mode(self) -> str:
        """Get long press MQTT mode.

        Returns:
            'single' (first + final only) or 'periodic' (all events with duration)
        """
        return self._long_press_mqtt_mode

    @property
    def mqtt_sequences(self) -> dict[str, bool]:
        """Get MQTT sequences configuration.

        Returns:
            Dictionary mapping sequence types to boolean (publish to MQTT or not)
        """
        return self._mqtt_sequences

    @property
    def sequence_mode(self) -> str:
        """Get sequence mode.

        Returns:
            'immediate' or 'exclusive'
        """
        return self._sequence_mode

    def should_publish_sequence_to_mqtt(self, sequence_type: ClickTypes | None) -> bool:
        """Check if a sequence type should be published to MQTT.

        Args:
            sequence_type: Type of sequence (e.g., 'double_then_long'), or None

        Returns:
            True if the sequence should be published to MQTT
        """
        if sequence_type is None:
            return False
        return self._mqtt_sequences.get(sequence_type, False)

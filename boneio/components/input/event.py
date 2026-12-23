"""GpioEventButton to receive signals."""

from __future__ import annotations

import logging
import time

from boneio.components.input.detectors import MultiClickDetector
from boneio.const import ClickTypes
from boneio.core.utils.timeperiod import parse_time_to_ms
from boneio.hardware.gpio.input import GpioBaseClass, get_gpio_manager
from boneio.hardware.gpio.input.base import warn_if_bounce_too_long

_LOGGER = logging.getLogger(__name__)

# DEFAULT TIMINGS FOR BUTTONS (can be overridden in config)
DEFAULT_DOUBLE_CLICK_DURATION_MS = 220
DEFAULT_LONG_PRESS_DURATION_MS = 400
DEFAULT_SEQUENCE_WINDOW_MS = 500
# Matches the event bounce_time default in its model. Needed on the hot-reload
# path, which reads the YAML without validating it, so an omitted bounce_time
# arrives as None rather than as the schema default.
DEFAULT_BOUNCE_TIME_MS = 30


def _to_milliseconds(value, default_ms: int) -> int:
    """Convert a value to milliseconds.

    Args:
        value: TimePeriod, bare number of milliseconds, string with a unit
            (e.g. "300ms"), or None.
        default_ms: Default value in milliseconds if value is None or unusable.

    Returns:
        Value in milliseconds as integer.

    Note:
        Strings have to be handled here, not just TimePeriod: validation coerces
        these fields at startup, but the hot-reload path reads the YAML without
        validating, and EventForm writes them as strings like "300ms". Falling
        back to the default for those quietly reset every custom click timing on
        each reload.
    """
    return parse_time_to_ms(value, default_ms)


class GpioEventButton(GpioBaseClass):
    """Represent Gpio input switch with multiclick detection."""

    def __init__(self, **kwargs) -> None:
        """Setup GPIO Event Button with multiclick support.

        Args:
            double_click_duration: Time window in ms to detect double click (default: 220ms)
            long_press_duration: Time in ms to detect long press (default: 400ms)
            sequence_window_duration: Time window in ms to detect sequences (default: 500ms)
            **kwargs: Additional arguments passed to GpioBaseClass
        """
        super().__init__(**kwargs)

        # Get timing values from config or use defaults, converting TimePeriod to ms
        double_click_duration = _to_milliseconds(kwargs.get("double_click_duration"), DEFAULT_DOUBLE_CLICK_DURATION_MS)
        long_press_duration = _to_milliseconds(kwargs.get("long_press_duration"), DEFAULT_LONG_PRESS_DURATION_MS)
        sequence_window_duration = _to_milliseconds(kwargs.get("sequence_window_duration"), DEFAULT_SEQUENCE_WINDOW_MS)

        # Determine which sequences are enabled based on configured actions OR mqtt_sequences
        # A sequence is enabled if it has actions defined OR is set to publish to MQTT
        enabled_sequences: set[str] = set()
        sequence_types = {"double_then_long", "single_then_long", "double_then_single"}

        # Check actions
        actions = kwargs.get("actions", {})
        if isinstance(actions, dict):
            for seq_type in sequence_types:
                if seq_type in actions and actions[seq_type]:
                    enabled_sequences.add(seq_type)

        # Check mqtt_sequences
        mqtt_sequences = kwargs.get("mqtt_sequences", {})
        if isinstance(mqtt_sequences, dict):
            for seq_type in sequence_types:
                if mqtt_sequences.get(seq_type):
                    enabled_sequences.add(seq_type)

        _LOGGER.debug("Enabled sequences for %s: %s", self._name, enabled_sequences)

        # Get enable_triple_click setting (default: False)
        enable_triple_click = kwargs.get("enable_triple_click", False)

        # Safety timeout for long press (default: 30s, hard max: 30s)
        max_long_press_seconds = (
            _to_milliseconds(
                kwargs.get("max_long_press_duration"),
                30 * 1000,  # 30s default
            )
            / 1000.0
        )
        # Clamp to hard maximum of 30s — no one holds a button longer
        if max_long_press_seconds > 30.0:
            _LOGGER.info(
                "max_long_press_duration for %s clamped from %.1fs to 30s (hard max)",
                kwargs.get("name", "unknown"),
                max_long_press_seconds,
            )
            max_long_press_seconds = 30.0
        # Guard: if resolved to < 0.8s (misconfigured or zero), use default 30s
        if max_long_press_seconds < 0.8:
            raw = kwargs.get("max_long_press_duration")
            if raw is not None:
                _LOGGER.warning(
                    "max_long_press_duration for %s resolved to %.1fs (too small), using default 30s",
                    kwargs.get("name", "unknown"),
                    max_long_press_seconds,
                )
            max_long_press_seconds = 30.0
        _LOGGER.debug(
            "max_long_press_seconds for %s = %.1fs",
            kwargs.get("name", "unknown"),
            max_long_press_seconds,
        )

        # Create multiclick detector
        self._detector = MultiClickDetector(
            loop=self._loop,
            callback=self._on_click_detected,
            debounce_ms=self._bounce_time * 1000,  # Convert to ms
            multiclick_window_ms=double_click_duration,
            hold_threshold_ms=long_press_duration,
            sequence_window_ms=sequence_window_duration,
            sequence_mode=self._sequence_mode,
            enabled_sequences=enabled_sequences,
            enable_triple_click=enable_triple_click,
            name=self._name,
            pin=self._pin,
            max_long_press_seconds=max_long_press_seconds,
        )

        # Register with GPIO manager
        gpio_manager = get_gpio_manager(loop=self._loop)
        gpio_manager.add_input(
            name=self._name,
            pin=self._pin,
            detector=self._detector,
        )

        _LOGGER.debug("Configured event input %s on pin %s", self._name, self._pin)

    def _on_click_detected(self, click_type: ClickTypes, duration: float | None) -> None:
        """Called by MultiClickDetector when a click is detected.

        Args:
            click_type: Type of click (SINGLE, DOUBLE, LONG)
            duration: Duration of the press (for LONG press)
        """
        start_time = time.time()
        _LOGGER.debug(
            "Click detected on %s (%s): %s, duration=%s",
            self._name,
            self._pin,
            click_type,
            duration,
        )

        # Call the base class press_callback which handles manager callback and events
        self.press_callback(
            click_type=click_type,
            duration=duration,
            start_time=start_time,
            began=self._detector.press_began,
        )

    def update_timings(
        self,
        double_click_duration: int | float | None = None,
        long_press_duration: int | float | None = None,
        sequence_window_duration: int | float | None = None,
        sequence_mode: str | None = None,
        actions: dict | None = None,
        mqtt_sequences: dict | None = None,
        enable_triple_click: bool | None = None,
        long_press_mqtt_mode: str | None = None,
        max_long_press_duration: int | float | None = None,
        bounce_time: object | None = None,
    ) -> None:
        """Update timing parameters for click detection.

        This method allows updating timing parameters at runtime without
        recreating the detector. Useful for config reload.

        Args:
            double_click_duration: Time window in ms to detect double click
            long_press_duration: Time in ms to detect long press
            sequence_window_duration: Time window in ms to detect sequences
            sequence_mode: 'immediate' or 'exclusive'
            actions: Actions dict to determine enabled sequences
            mqtt_sequences: MQTT sequences dict to determine enabled sequences
            enable_triple_click: Enable triple click detection
            long_press_mqtt_mode: 'single' or 'periodic' for MQTT long press events
            max_long_press_duration: Safety timeout for long press in ms (default: 120000ms)
            bounce_time: Debounce window — a TimePeriod at startup, but a bare
                number of milliseconds or a string such as "30ms" on the
                hot-reload path, which skips validation
        """
        from boneio.const import CLICK_SEQUENCES

        if double_click_duration is not None:
            value_ms = _to_milliseconds(double_click_duration, DEFAULT_DOUBLE_CLICK_DURATION_MS)
            self._detector._multiclick_window = value_ms / 1000.0
            _LOGGER.debug("Updated double_click_duration to %dms for %s", value_ms, self._name)

        if long_press_duration is not None:
            value_ms = _to_milliseconds(long_press_duration, DEFAULT_LONG_PRESS_DURATION_MS)
            self._detector._hold_threshold = value_ms / 1000.0
            _LOGGER.debug("Updated long_press_duration to %dms for %s", value_ms, self._name)

        if sequence_window_duration is not None:
            value_ms = _to_milliseconds(sequence_window_duration, DEFAULT_SEQUENCE_WINDOW_MS)
            self._detector._sequence_window = value_ms / 1000.0
            _LOGGER.debug("Updated sequence_window_duration to %dms for %s", value_ms, self._name)

        if sequence_mode is not None:
            self._sequence_mode = sequence_mode
            self._detector._sequence_mode = sequence_mode
            _LOGGER.debug("Updated sequence_mode to %s for %s", sequence_mode, self._name)

        if enable_triple_click is not None:
            self._detector._enable_triple_click = enable_triple_click
            _LOGGER.debug("Updated enable_triple_click to %s for %s", enable_triple_click, self._name)

        # Update enabled sequences based on actions and mqtt_sequences
        sequence_types = {"double_then_long", "single_then_long", "double_then_single"}
        enabled_sequences: set[str] = set()

        if actions is not None and isinstance(actions, dict):
            for seq_type in sequence_types:
                if seq_type in actions and actions[seq_type]:
                    enabled_sequences.add(seq_type)

        if mqtt_sequences is not None and isinstance(mqtt_sequences, dict):
            for seq_type in sequence_types:
                if mqtt_sequences.get(seq_type):
                    enabled_sequences.add(seq_type)

        if actions is not None or mqtt_sequences is not None:
            self._detector._enabled_sequences = enabled_sequences

            # Recompute delay_click_types
            self._detector._delay_click_types = set()
            if self._detector._sequence_mode == "exclusive" and enabled_sequences:
                for seq in enabled_sequences:
                    for (first, _second), seq_name in CLICK_SEQUENCES.items():
                        if seq_name == seq:
                            self._detector._delay_click_types.add(first)
                            break
            _LOGGER.debug("Updated enabled_sequences to %s for %s", enabled_sequences, self._name)

        if max_long_press_duration is not None:
            value_ms = _to_milliseconds(max_long_press_duration, 120 * 1000)
            value_s = value_ms / 1000.0
            # Guard: if resolved to < 1s (misconfigured or zero), use default 120s
            if value_s < 1.0:
                _LOGGER.warning(
                    "max_long_press_duration for %s resolved to %.1fs (too small), using default 120s",
                    self._name,
                    value_s,
                )
                value_s = 120.0
            self._detector._max_long_press_seconds = value_s
            _LOGGER.debug("Updated max_long_press_duration to %.0fs for %s", value_s, self._name)

        if long_press_mqtt_mode is not None:
            self._long_press_mqtt_mode = long_press_mqtt_mode
            _LOGGER.debug("Updated long_press_mqtt_mode to %s for %s", long_press_mqtt_mode, self._name)

        # bounce_time is handed to the detector in __init__, so it needs pushing
        # through explicitly — None here means "back to the schema default".
        seconds = parse_time_to_ms(bounce_time, DEFAULT_BOUNCE_TIME_MS) / 1000.0
        if seconds != self._bounce_time:
            self._bounce_time = seconds
            self._detector.set_debounce(seconds)
            _LOGGER.info(
                "Event input %s (%s): bounce_time changed to %.0fms without restart",
                self._name,
                self._pin,
                seconds * 1000,
            )
            warn_if_bounce_too_long(seconds, self._name, self._pin)

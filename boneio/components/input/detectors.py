"""Event detectors for GPIO inputs with debounce and multiclick support."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import cast

import gpiod

from boneio.const import (
    CLICK_SEQUENCES,
    DEFAULT_SEQUENCE_WINDOW_MS,
    DOUBLE,
    LONG,
    PRESSED,
    RELEASED,
    SINGLE,
    TRIPLE,
    BinaryStateTypes,
    ClickTypes,
)

_LOGGER = logging.getLogger(__name__)


@dataclass
class ClickState:
    """State for tracking multi-click detection."""
    click_count: int = 0
    last_press_ts: float | None = None
    last_press_loop_ts: float | None = None  # Event loop time of last press (for duration calc)
    last_release_ts: float | None = None
    finalizer: asyncio.TimerHandle | None = None
    finalizer_scheduled_loop_ts: float | None = None
    long_press_timer: asyncio.TimerHandle | None = None
    long_press_scheduled_loop_ts: float | None = None
    # Sequence tracking
    last_click_type: str | None = None
    last_click_time: float | None = None
    # Exclusive mode: pending click waiting for sequence window
    pending_click_type: str | None = None
    pending_click_duration: float | None = None
    pending_click_timer: asyncio.TimerHandle | None = None
    # Long hold periodic events
    long_hold_periodic_timer: asyncio.TimerHandle | None = None
    executed_long_actions: set[int] = field(default_factory=set)  # Track which long actions already executed
    last_repeat_times: dict[int, float] = field(default_factory=dict)  # Track last execution time per repeat action index


@dataclass
class BinarySensorState:
    """State for binary sensor detection."""
    last_press_ts: float | None = None
    last_state: bool = False
    current_state: bool = False


class MultiClickDetector:
    """Detects single, double, triple, long-press events and sequences with software debounce.
    
    Supports sequence detection like double_then_long, single_then_long, etc.
    Based on multiclick_detector.py from tests.
    """

    # How often (in seconds) to verify physical GPIO state during long press
    _GPIO_READBACK_INTERVAL_S = 3.0

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        callback: Callable[[ClickTypes, float | None], None],
        debounce_ms: float = 50.0,
        multiclick_window_ms: float = 220.0,
        hold_threshold_ms: float = 400.0,
        sequence_window_ms: float = DEFAULT_SEQUENCE_WINDOW_MS,
        sequence_mode: str = "immediate",
        enabled_sequences: set[str] | None = None,
        enable_triple_click: bool = False,
        name: str = "unknown",
        pin: str = "unknown",
        max_long_press_seconds: float = 30.0,
    ):
        """Initialize multiclick detector.
        
        Args:
            loop: Asyncio event loop
            callback: Callback(click_type, duration) - called on detection
            debounce_ms: Debounce time in milliseconds
            multiclick_window_ms: Window for double-click detection
            hold_threshold_ms: Time threshold for long press
            sequence_window_ms: Window for sequence detection (e.g., double_then_long)
            sequence_mode: 'immediate' (default) or 'exclusive'
            enabled_sequences: Set of enabled sequence types (e.g., {'double_then_long'})
            enable_triple_click: Enable triple click detection (default: False)
            name: Name of the input
            pin: Pin name for logging
            max_long_press_seconds: Safety timeout for long press in seconds (default: 30s)
        """
        self._loop = loop
        self._callback = callback
        self._debounce_seconds = debounce_ms / 1000.0
        self._multiclick_window = multiclick_window_ms / 1000.0
        self._hold_threshold = hold_threshold_ms / 1000.0
        self._sequence_window = sequence_window_ms / 1000.0
        self._sequence_mode = sequence_mode
        self._enabled_sequences = enabled_sequences or set()
        self._enable_triple_click = enable_triple_click
        self._name = name
        self._pin = pin
        self._max_long_press_seconds = min(max_long_press_seconds, 30.0)
        self._state = ClickState()
        self._boot_press_suppressed = False  # Set by GpioManager._seed_initial_states
        # Optional GPIO readback function: returns True if pin is HIGH (released)
        # Set by GpioManager after startup to enable physical state verification
        self._gpio_readback_fn: Callable[[], bool | None] | None = None
        # Track last readback time to avoid reading GPIO too often
        self._last_readback_time: float = 0.0
        
        _LOGGER.debug(
            "MultiClickDetector init: %s (%s) max_long_press=%.1fs",
            name, pin, self._max_long_press_seconds,
        )
        
        # Pre-compute which click types should be delayed in exclusive mode
        # based on enabled sequences
        self._delay_click_types: set[str] = set()
        if sequence_mode == "exclusive" and self._enabled_sequences:
            for seq in self._enabled_sequences:
                # Find which click type starts this sequence
                for (first, _second), seq_name in CLICK_SEQUENCES.items():
                    if seq_name == seq:
                        self._delay_click_types.add(first)
                        break

    def set_debounce(self, debounce_seconds: float) -> None:
        """Change the debounce window on a running detector.

        Only the window is replaced; timestamps already recorded stay valid
        and are simply compared against the new window from now on.
        """
        self._debounce_seconds = debounce_seconds

    @property
    def press_began(self) -> float | None:
        """Loop time the last press began: the same for every report of one hold."""
        return self._state.last_press_loop_ts

    @property
    def is_held(self) -> bool:
        """Whether the input is down, as far as was heard."""
        return self._state.last_press_loop_ts is not None and self._state.last_release_ts is None

    def abort(self) -> bool:
        """Forget the press, the clicks counted and any pending sequence; tells nothing, and the next press starts clean.

        Returns whether any of that had not been told.
        """
        state, self._state = self._state, ClickState()
        for timer in (
            state.finalizer, state.long_press_timer, state.pending_click_timer, state.long_hold_periodic_timer
        ):
            if timer is not None:
                timer.cancel()
        return bool(state.long_press_timer or state.click_count or state.pending_click_type)

    def _finalize_clicks(self) -> None:
        """Finalize a multi-click sequence."""
        count = self._state.click_count
        
        if count == 1:
            click_type = SINGLE
            _LOGGER.info("Detected SINGLE click on %s (%s)", self._name, self._pin)
        elif count == 2:
            click_type = DOUBLE
            _LOGGER.info("Detected DOUBLE click on %s (%s)", self._name, self._pin)
        elif count == 3:
            if self._enable_triple_click:
                click_type = TRIPLE
                _LOGGER.info("Detected TRIPLE click on %s (%s)", self._name, self._pin)
            else:
                # Triple click disabled - emit double + single instead
                _LOGGER.info("Triple click disabled on %s (%s), emitting DOUBLE + SINGLE", self._name, self._pin)
                self._state.click_count = 0
                self._state.finalizer = None
                self._state.finalizer_scheduled_loop_ts = None
                self._emit_click(DOUBLE, None)
                self._emit_click(SINGLE, None)
                return
        else:
            click_type = SINGLE  # Fallback for 4+ clicks
            _LOGGER.info("Detected %d clicks on %s (%s), treating as SINGLE", count, self._name, self._pin)
        
        self._state.click_count = 0
        self._state.finalizer = None
        self._state.finalizer_scheduled_loop_ts = None
        
        # Emit the click
        self._emit_click(click_type, None)

    def _emit_click(self, click_type: ClickTypes, duration: float | None) -> None:
        """Emit a click event, checking for sequences first.
        
        In 'immediate' mode: emit events immediately, sequences are additional.
        In 'exclusive' mode: delay single/double, if sequence detected only emit sequence.
        
        Args:
            click_type: The detected click type (single, double, triple, long)
            duration: Duration of the click (for long press)
        """
        current_time = self._loop.time()
        
        if self._sequence_mode == "exclusive":
            self._emit_click_exclusive(click_type, duration, current_time)
        else:
            self._emit_click_immediate(click_type, duration, current_time)

    def _emit_click_immediate(self, click_type: ClickTypes, duration: float | None, current_time: float) -> None:
        """Immediate mode: emit events immediately, sequences are additional."""
        # Check if this click forms a sequence with the previous one
        sequence_type = self._check_sequence(click_type, current_time)
        if sequence_type:
            _LOGGER.info(
                "Detected sequence %s on %s (%s)",
                sequence_type.upper(), self._name, self._pin
            )
            try:
                self._callback(sequence_type, duration)
            except Exception as exc:
                _LOGGER.error("Error in sequence callback for %s: %s", self._name, exc, exc_info=True)
        
        # Always emit the basic click type
        try:
            self._callback(click_type, duration)
        except Exception as exc:
            _LOGGER.error("Error in click callback for %s: %s", self._name, exc, exc_info=True)
        
        # Remember this click for potential sequence detection
        self._state.last_click_type = click_type
        self._state.last_click_time = current_time

    def _emit_click_exclusive(self, click_type: ClickTypes, duration: float | None, current_time: float) -> None:
        """Exclusive mode: delay single/double, if sequence detected only emit sequence.
        
        Logic:
        - For single/double: store as pending, start timer for sequence_window
        - For long/single: check if pending exists, if so check for sequence
        - Timer expiry: emit the pending click
        
        Supported sequences:
        - double_then_long: double (pending) + long
        - single_then_long: single (pending) + long
        - double_then_single: double (pending) + single
        """
        # Check if there's a pending click and this could form a sequence
        if self._state.pending_click_type:
            # Check if we can form a sequence with current click
            sequence_key = (self._state.pending_click_type, click_type)
            sequence_type = CLICK_SEQUENCES.get(sequence_key)
            
            # Only detect sequences that are actually enabled
            if sequence_type and sequence_type in self._enabled_sequences:
                # Cancel pending timer
                if self._state.pending_click_timer:
                    self._state.pending_click_timer.cancel()
                    self._state.pending_click_timer = None
                
                _LOGGER.info(
                    "Detected sequence %s on %s (%s) [exclusive mode]",
                    sequence_type.upper(), self._name, self._pin
                )
                
                # Clear pending state
                self._state.pending_click_type = None
                self._state.pending_click_duration = None
                
                # Emit only the sequence, not the base events
                try:
                    self._callback(cast(ClickTypes, sequence_type), duration)
                except Exception as exc:
                    _LOGGER.error("Error in sequence callback for %s: %s", self._name, exc, exc_info=True)
                
                # Clear sequence tracking
                self._state.last_click_type = None
                self._state.last_click_time = None
                return
            else:
                # Sequence not enabled - emit the pending click now and continue
                # Cancel pending timer
                if self._state.pending_click_timer:
                    self._state.pending_click_timer.cancel()
                    self._state.pending_click_timer = None
                
                pending_type = self._state.pending_click_type
                pending_duration = self._state.pending_click_duration
                
                _LOGGER.debug(
                    "Sequence %s not enabled, emitting pending click %s on %s",
                    sequence_type, pending_type, self._name
                )
                
                # Clear pending state
                self._state.pending_click_type = None
                self._state.pending_click_duration = None
                
                # Emit the pending click
                try:
                    self._callback(cast(ClickTypes, pending_type), pending_duration)
                except Exception as exc:
                    _LOGGER.error("Error in click callback for %s: %s", self._name, exc, exc_info=True)
                
                # Continue to process current click below (don't return)
        
        # Only delay click types that can start a configured sequence
        # e.g., if only double_then_long is enabled, only delay 'double', not 'single'
        if click_type in self._delay_click_types:
            # Cancel any existing pending timer
            if self._state.pending_click_timer:
                self._state.pending_click_timer.cancel()
            
            # Store pending click
            self._state.pending_click_type = click_type
            self._state.pending_click_duration = duration
            
            # Start timer to emit after sequence window
            self._state.pending_click_timer = self._loop.call_later(
                self._sequence_window,
                self._emit_pending_click
            )
            _LOGGER.debug(
                "Pending click %s on %s, waiting %.0fms for sequence",
                click_type, self._name, self._sequence_window * 1000
            )
            return
        
        # For long (without pending) or other types: emit immediately
        try:
            self._callback(click_type, duration)
        except Exception as exc:
            _LOGGER.error("Error in click callback for %s: %s", self._name, exc, exc_info=True)
        
        # Remember for sequence detection
        self._state.last_click_type = click_type
        self._state.last_click_time = current_time

    def _emit_pending_click(self) -> None:
        """Emit the pending click after sequence window expired (exclusive mode)."""
        if not self._state.pending_click_type:
            return
        
        click_type = cast(ClickTypes, self._state.pending_click_type)
        duration = self._state.pending_click_duration
        
        _LOGGER.debug(
            "Sequence window expired, emitting pending click %s on %s",
            click_type, self._name
        )
        
        # Clear pending state
        self._state.pending_click_type = None
        self._state.pending_click_duration = None
        self._state.pending_click_timer = None
        
        # Emit the click
        try:
            self._callback(click_type, duration)
        except Exception as exc:
            _LOGGER.error("Error in pending click callback for %s: %s", self._name, exc, exc_info=True)
        
        # Remember for sequence detection (in case of chained sequences)
        self._state.last_click_type = click_type
        self._state.last_click_time = self._loop.time()

    def _check_sequence(self, current_click: ClickTypes, current_time: float) -> ClickTypes | None:
        """Check if current click forms a sequence with previous click.
        
        Args:
            current_click: Current click type
            current_time: Current timestamp
            
        Returns:
            Sequence type if detected, None otherwise
        """
        if not self._state.last_click_type or not self._state.last_click_time:
            return None
        
        elapsed = current_time - self._state.last_click_time
        if elapsed > self._sequence_window:
            # Too much time passed, no sequence - this is normal behavior
            return None
        
        # Look up sequence in mapping
        sequence_key = (self._state.last_click_type, current_click)
        sequence_type = CLICK_SEQUENCES.get(sequence_key)
        
        # Only detect sequences that are actually enabled
        if sequence_type and sequence_type in self._enabled_sequences:
            # Clear sequence state to prevent chaining
            self._state.last_click_type = None
            self._state.last_click_time = None
            return cast(ClickTypes, sequence_type)
        
        return None

    def _detect_long_press(self) -> None:
        """Detect and report a long press and start periodic updates."""
        if not self._state.last_press_loop_ts:
            _LOGGER.debug(
                "_detect_long_press called for %s but no last_press_loop_ts — ignoring",
                self._name,
            )
            return
        
        # Reset executed actions for new long press
        self._state.executed_long_actions = set()
        self._state.last_repeat_times = {}
        self._last_readback_time = self._loop.time()  # Reset readback timer
        
        duration = self._loop.time() - self._state.last_press_loop_ts
        
        _LOGGER.info("Detected LONG press on %s (%s), duration=%.3fs", self._name, self._pin, duration)
        
        self._state.click_count = 0  # Reset click counter
        self._state.long_press_timer = None
        self._state.long_press_scheduled_loop_ts = None
        
        # Emit the long press (may also trigger sequence)
        self._emit_click(LONG, duration)
        
        # Start periodic timer for subsequent long events
        self._state.long_hold_periodic_timer = self._loop.call_later(
            0.2,  # 200ms
            self._send_periodic_long_event
        )
        _LOGGER.debug(
            "Started periodic long timer for %s (interval=200ms, max=%.0fs)",
            self._name, self._max_long_press_seconds,
        )
    
    def _send_periodic_long_event(self) -> None:
        """Send periodic 'long' event with updated duration.
        
        Every _GPIO_READBACK_INTERVAL_S seconds, also reads the physical
        GPIO state to detect missed RELEASE edge events.
        """
        if not self._state.last_press_loop_ts or self._state.last_release_ts:
            # Button released or invalid state. Drop the handle as well: this
            # chain is ending here, and a handle left pointing at a timer that
            # has already fired reads as "a long press is running" to the
            # release path, which then emits a phantom final LONG on the next
            # ordinary click.
            _LOGGER.debug(
                "Periodic long skipped for %s: press_ts=%s, release_ts=%s",
                self._name,
                self._state.last_press_loop_ts is not None,
                self._state.last_release_ts,
            )
            self._state.long_hold_periodic_timer = None
            return
        
        now = self._loop.time()
        duration = now - self._state.last_press_loop_ts
        
        # Safety timeout: stop periodic events if duration exceeds max
        if duration > self._max_long_press_seconds:
            _LOGGER.warning(
                "Safety timeout: long press on %s (%s) exceeded %.0fs (duration=%.1fs). "
                "Possible missed RELEASE event. Forcing stop.",
                self._name,
                self._pin,
                self._max_long_press_seconds,
                duration,
            )
            self._force_stop_long_press()
            return
        
        # GPIO readback check: every _GPIO_READBACK_INTERVAL_S, verify physical
        # pin state to catch missed RELEASE edge events (EMI, kernel bugs, etc.)
        if (
            self._gpio_readback_fn is not None
            and (now - self._last_readback_time) >= self._GPIO_READBACK_INTERVAL_S
        ):
            self._last_readback_time = now
            try:
                pin_is_high = self._gpio_readback_fn()
                if pin_is_high is not None and pin_is_high:
                    # Pin is HIGH = button released (pull-up), but we never got RISING_EDGE
                    _LOGGER.warning(
                        "GPIO readback: %s (%s) pin is HIGH (released) but no RELEASE event received! "
                        "duration=%.1fs. Forcing stop — likely missed RISING_EDGE.",
                        self._name,
                        self._pin,
                        duration,
                    )
                    self._force_stop_long_press()
                    return
                _LOGGER.debug(
                    "GPIO readback: %s (%s) pin is LOW (still pressed), duration=%.1fs",
                    self._name, self._pin, duration,
                )
            except Exception as exc:
                _LOGGER.debug(
                    "GPIO readback failed for %s: %s", self._name, exc,
                )
        
        _LOGGER.debug(
            "Periodic long event on %s (%s), duration=%.3fs",
            self._name,
            self._pin,
            duration
        )
        
        # Emit 'long' event with updated duration
        self._emit_click(LONG, duration)
        
        # Schedule next update
        self._state.long_hold_periodic_timer = self._loop.call_later(
            0.2,
            self._send_periodic_long_event
        )
    
    def _force_stop_long_press(self) -> None:
        """Force stop a long press due to safety timeout (missed RELEASE).
        
        Cleans up all long-press related state as if a RELEASE event occurred.
        """
        if self._state.long_hold_periodic_timer:
            self._state.long_hold_periodic_timer.cancel()
            self._state.long_hold_periodic_timer = None
        
        if self._state.long_press_timer:
            self._state.long_press_timer.cancel()
            self._state.long_press_timer = None
            self._state.long_press_scheduled_loop_ts = None
        
        # Simulate release: use last_press_ts (kernel time) as base to stay
        # consistent with debounce comparisons that use kernel timestamps
        self._state.last_release_ts = self._state.last_press_ts or 0.0
        
        # Reset long press action tracking
        self._state.executed_long_actions = set()
        self._state.last_repeat_times = {}
        
        _LOGGER.info(
            "Forced long press stop on %s (%s) - state cleaned up",
            self._name,
            self._pin,
        )

    def handle_event(self, event: gpiod.EdgeEvent) -> None:
        """Process a GPIO edge event and update click state.
        
        Args:
            event: GPIO edge event from gpiod
        """
        timestamp_s = event.timestamp_ns / 1_000_000_000
        
        _LOGGER.debug(
            "handle_event called for %s with edge type: %s",
            self._name,
            "FALLING" if event.event_type is event.Type.FALLING_EDGE else "RISING",
        )

        if event.event_type is event.Type.FALLING_EDGE:
            # Button pressed (FALLING_EDGE on BeagleBone with pull-up)
            
            # Software debounce (press-vs-press)
            if self._state.last_press_ts and (timestamp_s - self._state.last_press_ts) < self._debounce_seconds:
                delta_ms = (timestamp_s - self._state.last_press_ts) * 1000
                _LOGGER.debug(
                    "Ignoring bounced press on %s (%.3f ms since last press, debounce %.3f ms)",
                    self._name,
                    delta_ms,
                    self._debounce_seconds * 1000,
                )
                return

            # Cross-debounce: ignore press too close to release (bounce on falling edge
            # after a real release). Without this, releasing a long-held button can
            # generate a bounce FALLING that starts a new phantom press cycle.
            if self._state.last_release_ts and (timestamp_s - self._state.last_release_ts) < self._debounce_seconds:
                delta_ms = (timestamp_s - self._state.last_release_ts) * 1000
                _LOGGER.debug(
                    "Ignoring bounced press on %s (%.3f ms since release, debounce %.3f ms)",
                    self._name,
                    delta_ms,
                    self._debounce_seconds * 1000,
                )
                return

            # Boot-press suppression: if GpioManager detected this pin was
            # LOW at startup, the first FALLING_EDGE is a phantom boot event.
            # Record the timestamp (for debounce) but do NOT schedule timers.
            if self._boot_press_suppressed:
                _LOGGER.info(
                    "Suppressing phantom boot press on %s (%s) — recording timestamp only",
                    self._name,
                    self._pin,
                )
                self._state.last_press_ts = timestamp_s
                self._state.last_press_loop_ts = None
                self._state.last_release_ts = None
                self._boot_press_suppressed = False
                return

            _LOGGER.debug("PRESSED: %s (%s)", self._name, self._pin)

            # End any long-hold chain still running from the previous press.
            # It can still be running only because that press never saw its
            # release — the edge was lost while the event loop was blocked, or
            # it was swallowed as a bounce. Left alone, the old chain keeps
            # rescheduling itself and now measures against *this* press, so its
            # safety timeout never trips and nothing can ever cancel it: the
            # handle below is about to be overwritten. Every such press adds
            # another immortal chain emitting LONG five times a second.
            if self._state.long_hold_periodic_timer:
                _LOGGER.warning(
                    "New press on %s (%s) while a long-hold chain was still "
                    "running — the previous release was never seen. Ending it.",
                    self._name,
                    self._pin,
                )
                self._state.long_hold_periodic_timer.cancel()
                self._state.long_hold_periodic_timer = None
                self._state.executed_long_actions = set()
                self._state.last_repeat_times = {}

            self._state.last_press_ts = timestamp_s
            self._state.last_press_loop_ts = self._loop.time()  # Store loop time for duration calc
            self._state.last_release_ts = None  # Reset release timestamp for new press

            # Cancel any pending finalizer for a multi-click sequence
            if self._state.finalizer:
                _LOGGER.debug("Cancelling pending finalize timer for %s", self._name)
                self._state.finalizer.cancel()
                self._state.finalizer = None
                self._state.finalizer_scheduled_loop_ts = None

            # In exclusive mode: if there's a pending click waiting for sequence,
            # cancel its timer - user is continuing the sequence with this press
            if self._sequence_mode == "exclusive" and self._state.pending_click_timer:
                _LOGGER.debug(
                    "Cancelling pending click timer for %s - user continuing sequence",
                    self._name
                )
                self._state.pending_click_timer.cancel()
                self._state.pending_click_timer = None

            # Schedule a check for a long press
            scheduled_at = self._loop.time()
            self._state.long_press_scheduled_loop_ts = scheduled_at
            self._state.long_press_timer = self._loop.call_later(
                self._hold_threshold,
                self._detect_long_press,
            )
            _LOGGER.debug(
                "Scheduled long press timer for %s to fire in %.3fs",
                self._name,
                self._hold_threshold,
            )

        elif event.event_type is event.Type.RISING_EDGE:
            # Button released (RISING_EDGE on BeagleBone with pull-up)

            # A rising edge with no press in progress is noise, not a release.
            # The first sub-millisecond bounce of a press can be reported as
            # RISING; treating it as a release would stamp last_release_ts and
            # the real FALLING right behind it would die in the cross-debounce
            # below, losing the whole click.
            if self._state.last_press_ts is None or self._state.last_release_ts is not None:
                _LOGGER.debug("Rising edge on %s while not pressed, ignoring", self._name)
                return

            # Cross-debounce: ignore release too close to press (bounce on rising edge)
            if self._state.last_press_ts and (timestamp_s - self._state.last_press_ts) < self._debounce_seconds:
                delta_ms = (timestamp_s - self._state.last_press_ts) * 1000
                _LOGGER.debug(
                    "Ignoring bounced release on %s (%.3f ms since press, debounce %.3f ms)",
                    self._name,
                    delta_ms,
                    self._debounce_seconds * 1000,
                )
                return

            press_duration_ms = (timestamp_s - self._state.last_press_ts) * 1000 if self._state.last_press_ts else 0
            _LOGGER.debug("RELEASED: %s (%s) after %.1f ms", self._name, self._pin, press_duration_ms)

            # Guard: stale release. If time since press exceeds
            # max_long_press_seconds, the press was not a real hold: GPIO
            # settling at boot, or a press whose release edge was lost while
            # running. Reset the detector so the next real press is accepted.
            if self._state.last_press_ts and press_duration_ms > self._max_long_press_seconds * 1000:
                _LOGGER.warning(
                    "Stale release on %s (%s): %.1fs since press exceeds max %.0fs. "
                    "The release of that press was missed (input noise, or GPIO "
                    "settling at boot). Resetting detector.",
                    self._name,
                    self._pin,
                    press_duration_ms / 1000,
                    self._max_long_press_seconds,
                )
                self._state.last_press_ts = None
                self._state.last_press_loop_ts = None
                self._state.last_release_ts = timestamp_s
                self._state.click_count = 0
                if self._state.long_press_timer:
                    self._state.long_press_timer.cancel()
                    self._state.long_press_timer = None
                    self._state.long_press_scheduled_loop_ts = None
                if self._state.long_hold_periodic_timer:
                    self._state.long_hold_periodic_timer.cancel()
                    self._state.long_hold_periodic_timer = None
                self._state.executed_long_actions = set()
                self._state.last_repeat_times = {}
                return

            self._state.last_release_ts = timestamp_s
            
            _LOGGER.debug(
                "long_press_timer state for %s: %s",
                self._name,
                "EXISTS" if self._state.long_press_timer else "None",
            )

            # Cancel periodic timer if running
            if self._state.long_hold_periodic_timer:
                self._state.long_hold_periodic_timer.cancel()
                self._state.long_hold_periodic_timer = None
                
                # Send final 'long' event with final duration
                # Note: The callback creates an async task, so we need to delay
                # the reset of executed_actions to allow the async handler to
                # read the current state before it's cleared
                if self._state.last_press_loop_ts:
                    duration = self._loop.time() - self._state.last_press_loop_ts
                    _LOGGER.debug(
                        "Sending final long event on release for %s, duration=%.3fs, executed_actions=%s",
                        self._name,
                        duration,
                        self._state.executed_long_actions
                    )
                    self._emit_click(LONG, duration)
                
                # Reset executed actions with a small delay to allow async handler
                # to read the current state. The handler uses create_task() so we
                # need to give it time to start and read executed_long_actions.
                def reset_executed_actions():
                    self._state.executed_long_actions = set()
                    self._state.last_repeat_times = {}
                    _LOGGER.debug("Reset executed_long_actions for %s", self._name)
                self._loop.call_later(0.05, reset_executed_actions)
            
            # If a long press timer exists, it means it hasn't fired yet.
            # This is a short click.
            if self._state.long_press_timer:
                _LOGGER.debug("Cancelling long press timer for %s", self._name)
                self._state.long_press_timer.cancel()
                self._state.long_press_timer = None
                self._state.long_press_scheduled_loop_ts = None

                # Increment click count
                self._state.click_count += 1
                _LOGGER.debug("Click count for %s: %d", self._name, self._state.click_count)

                # Schedule finalizer to conclude the multi-click sequence
                scheduled_at = self._loop.time()
                self._state.finalizer_scheduled_loop_ts = scheduled_at
                self._state.finalizer = self._loop.call_later(
                    self._multiclick_window,
                    self._finalize_clicks,
                )
            # If long_press_timer is None, it means it already fired and the long press action
            # was handled. We do nothing on release.
            else:
                _LOGGER.debug(
                    "Release on %s ignored for click detection because long press already handled",
                    self._name,
                )


    def handle_raw_state(self, is_pressed: bool) -> None:
        """Process a raw state change for virtual/remote inputs.

        Uses wall-clock time instead of kernel GPIO timestamps.
        Suitable for ESPHome binary sensors and other network-based inputs
        that don't generate gpiod edge events.

        Args:
            is_pressed: True if the input is now active (pressed)
        """
        import time

        timestamp_s = time.time()

        if is_pressed:
            # Debounce (press-vs-press)
            if (
                self._state.last_press_ts
                and (timestamp_s - self._state.last_press_ts) < self._debounce_seconds
            ):
                return

            # Cross-debounce: ignore press too close to release (bounce)
            if (
                self._state.last_release_ts
                and (timestamp_s - self._state.last_release_ts) < self._debounce_seconds
            ):
                return

            _LOGGER.debug("RAW PRESSED: %s (%s)", self._name, self._pin)
            self._state.last_press_ts = timestamp_s
            self._state.last_press_loop_ts = self._loop.time()
            self._state.last_release_ts = None

            if self._state.finalizer:
                self._state.finalizer.cancel()
                self._state.finalizer = None
                self._state.finalizer_scheduled_loop_ts = None

            if self._sequence_mode == "exclusive" and self._state.pending_click_timer:
                self._state.pending_click_timer.cancel()
                self._state.pending_click_timer = None

            self._state.long_press_scheduled_loop_ts = self._loop.time()
            self._state.long_press_timer = self._loop.call_later(
                self._hold_threshold,
                self._detect_long_press,
            )
        else:
            # Debounce
            if (
                self._state.last_release_ts
                and (timestamp_s - self._state.last_release_ts)
                < self._debounce_seconds
            ):
                return
            if (
                self._state.last_press_ts
                and (timestamp_s - self._state.last_press_ts)
                < self._debounce_seconds
            ):
                return

            _LOGGER.debug("RAW RELEASED: %s (%s)", self._name, self._pin)
            self._state.last_release_ts = timestamp_s

            if self._state.long_hold_periodic_timer:
                self._state.long_hold_periodic_timer.cancel()
                self._state.long_hold_periodic_timer = None

                if self._state.last_press_loop_ts:
                    duration = self._loop.time() - self._state.last_press_loop_ts
                    self._emit_click(LONG, duration)

                def _reset():
                    self._state.executed_long_actions = set()
                    self._state.last_repeat_times = {}

                self._loop.call_later(0.05, _reset)

            if self._state.long_press_timer:
                self._state.long_press_timer.cancel()
                self._state.long_press_timer = None
                self._state.long_press_scheduled_loop_ts = None

                self._state.click_count += 1

                self._state.finalizer_scheduled_loop_ts = self._loop.time()
                self._state.finalizer = self._loop.call_later(
                    self._multiclick_window,
                    self._finalize_clicks,
                )


class BinarySensorDetector:
    """Detects binary state changes (PRESSED/RELEASED) with software debounce."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        callback: Callable[[BinaryStateTypes, float], None],
        debounce_ms: float = 50.0,
        inverted: bool = False,
        name: str = "unknown",
        pin: str = "unknown",
    ):
        """Initialize binary sensor detector.
        
        Args:
            loop: Asyncio event loop
            callback: Callback(state, timestamp) - called on state change
            debounce_ms: Debounce time in milliseconds
            inverted: If True, invert the logic (PRESSED when high)
            name: Name of the sensor
            pin: Pin name for logging
        """
        self._loop = loop
        self._callback = callback
        self._debounce_seconds = debounce_ms / 1000.0
        self._inverted = inverted
        self._name = name
        self._pin = pin
        self._state = BinarySensorState()

    def set_debounce(self, debounce_seconds: float) -> None:
        """Change the debounce window on a running detector.

        Only the window is replaced; timestamps already recorded stay valid
        and are simply compared against the new window from now on.
        """
        self._debounce_seconds = debounce_seconds

    def resync(self, inverted: bool, current_state: bool) -> None:
        """Apply a new polarity to a running detector.

        Called when ``inverted`` is changed in the config and reloaded, so the
        user does not have to restart the application for it to take effect.

        Args:
            inverted: New inverted flag.
            current_state: Pressed state as read from the pin right now, already
                interpreted with the *new* polarity. Without re-anchoring it the
                cached state would still describe the old polarity and the next
                edge would be dropped by the "state unchanged" guard.
        """
        self._inverted = bool(inverted)
        self._state.current_state = bool(current_state)
        # Drop the debounce anchor — the pending window belongs to the old
        # polarity and would swallow the first edge after the change.
        self._state.last_press_ts = None

    def handle_event(self, event: gpiod.EdgeEvent) -> None:
        """Process a GPIO edge event for binary sensor.
        
        Args:
            event: GPIO edge event from gpiod
        """
        timestamp_s = event.timestamp_ns / 1_000_000_000

        # Determine new state based on edge type
        # FALLING_EDGE = button pressed (with pull-up)
        # RISING_EDGE = button released (with pull-up)
        is_pressed = event.event_type is event.Type.FALLING_EDGE
        
        if self._inverted:
            is_pressed = not is_pressed

        # Software debounce
        if self._state.last_press_ts and (timestamp_s - self._state.last_press_ts) < self._debounce_seconds:
            delta_ms = (timestamp_s - self._state.last_press_ts) * 1000
            _LOGGER.debug(
                "Ignoring bounced event on %s (%.3f ms since last event, debounce %.3f ms)",
                self._name,
                delta_ms,
                self._debounce_seconds * 1000,
            )
            return

        # Check if state actually changed
        if self._state.current_state == is_pressed:
            _LOGGER.debug("State unchanged for %s, ignoring", self._name)
            return

        self._state.last_press_ts = timestamp_s
        self._state.current_state = is_pressed
        
        state_str = PRESSED if is_pressed else RELEASED
        _LOGGER.info("Binary sensor %s (%s): %s", self._name, self._pin, state_str)

        # Call the callback
        try:
            self._callback(state_str, timestamp_s)
        except Exception as exc:
            _LOGGER.error("Error in binary sensor callback for %s: %s", self._name, exc, exc_info=True)

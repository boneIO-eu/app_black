from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
import time
from typing import TYPE_CHECKING

from boneio.components.cover.cover import BaseCover, BaseVenetianCoverABC
from boneio.const import CLOSE, CLOSING, DEFAULT_TILT_STEP, IDLE, OPEN, OPENING, STOP
from boneio.core.utils import TimePeriod
from boneio.core.utils.timeperiod import ensure_time_period

if TYPE_CHECKING:
    from boneio.models import PositionDict, SavedPositionDict

_LOGGER = logging.getLogger(__name__)
COVER_MOVE_UPDATE_INTERVAL = 50  # ms
TILT_MOVE_UPDATE_INTERVAL = 10  # ms
DEFAULT_RESTORED_STATE = {"position": 100, "tilt": 100}


class VenetianCover(BaseCover, BaseVenetianCoverABC):
    """Time-based cover algorithm similar to ESPHome, with tilt support.
    Uses a dedicated thread for precise timing control of cover movement."""

    def __init__(
        self,
        tilt_duration: TimePeriod,  # ms
        actuator_activation_duration: TimePeriod,  # ms
        restored_state: dict = DEFAULT_RESTORED_STATE,
        tilt_restore_after_close: bool = False,
        **kwargs,
    ) -> None:
        """Initialize venetian cover.

        Args:
            tilt_duration: Duration for full tilt movement.
            actuator_activation_duration: Time from energising the relay until
                the motor moves; added to every movement.
            restored_state: Persisted position/tilt from disk.
            tilt_restore_after_close: If True, restore previous tilt
                position after closing the cover (UI/HA calls).
        """
        self._tilt_duration = tilt_duration.total_milliseconds  # Czas trwania ruchu lameli
        self._initial_tilt_position = float(restored_state.get("tilt", DEFAULT_RESTORED_STATE["tilt"]))

        position = float(restored_state.get("position", DEFAULT_RESTORED_STATE["position"]))
        # --- TILT ---
        self._tilt_position = float(restored_state.get("tilt", DEFAULT_RESTORED_STATE["tilt"]))

        self._tilt_restore_after_close = tilt_restore_after_close
        self._tilt_before_close: float | None = None

        self._last_tilt_update = 0.0

        super().__init__(
            position=position,
            actuator_activation_duration=actuator_activation_duration,
            **kwargs,
        )
        _LOGGER.debug(
            "VenetianCover %s initialized: open_time=%dms, close_time=%dms, tilt_duration=%dms, "
            "actuator_activation=%dms, position=%d%%, tilt=%d%%, tilt_restore=%s",
            self._id,
            self._open_time,
            self._close_time,
            self._tilt_duration,
            self._actuator_activation_ms,
            position,
            self._tilt_position,
            self._tilt_restore_after_close,
        )

    def _move_cover(
        self,
        direction: str,
        duration: float,
        tilt_duration: float,
        target_position: int | None = None,
        target_tilt_position: int | None = None,
    ):
        """Moving cover in separate thread."""
        tilt_delta = abs(self._initial_tilt_position - target_tilt_position) if target_tilt_position is not None else 0
        if direction == OPEN:
            relay = self._open_relay
            total_steps = 100 - self._position
        elif direction == CLOSE:
            relay = self._close_relay
            total_steps = self._position
            if total_steps == 0 and target_position is None:
                # Down at 0% with the slats still open: closing turns them shut.
                total_steps = self._initial_tilt_position
        else:
            return
        if target_tilt_position is not None:
            if tilt_delta < 1:
                total_steps = 0
            else:
                total_steps = 1

        if duration == 0:
            # A zero open_time/close_time makes movement impossible: the guard
            # below returns before relay.turn_on(), so the relay is never
            # energised and the motor never gets voltage — while the cover still
            # reports IDLE and publishes state, so the UI looks like it worked.
            # This is always a misconfiguration, never a normal outcome.
            _LOGGER.error(
                "Cover %s cannot move %s: %s_time is 0. The relay will NOT be "
                "switched. Set a non-zero time in the cover configuration.",
                self._id,
                direction,
                "open" if direction == OPEN else "close",
            )

        if total_steps == 0 or duration == 0:
            self._current_operation = IDLE
            self._loop.call_soon_threadsafe(self.send_state, self.state, self.json_position, context=self._context)
            return

        # Slats turn first, over the tilt range left in this direction; only
        # once they are fully turned does the cover itself travel.
        sign = 1 if direction == OPEN else -1
        tilt_room = 100 - self._initial_tilt_position if direction == OPEN else self._initial_tilt_position
        tilt_room_ms = tilt_duration * tilt_room / 100.0
        if target_tilt_position is not None:
            travel_ms = tilt_duration * tilt_delta / 100.0
        else:
            end_position = target_position if target_position is not None else (100 if direction == OPEN else 0)
            travel_ms = tilt_room_ms + duration * abs(end_position - self._initial_position) / 100.0
            travel_ms += self._endstop_overrun_ms(duration, self._initial_position, end_position)

        def apply_movement(moving_ms: float) -> None:
            tilt_moved = min(tilt_room, moving_ms / tilt_duration * 100.0) if tilt_duration > 0 else tilt_room
            self._tilt_position = self._initial_tilt_position + sign * tilt_moved
            # Movement past the tilt range is cover travel — also when a tilt
            # step overruns, since the motor really did keep going.
            moved = max(0.0, moving_ms - tilt_room_ms) / duration * 100.0
            self._position = min(100.0, max(0.0, self._initial_position + sign * moved))

        self._drive_relay(relay, travel_ms, apply_movement)
        self._current_operation = IDLE
        self._loop.call_soon_threadsafe(self.send_state_and_save, self.json_position, context=self._context)
        self._last_update_time = time.monotonic()  # Upewnij się, że aktualizacja jest wysłana na końcu ruchu

        # Tilt restore: schedule tilt recovery on the event loop.
        # _tilt_before_close is only set by _save_tilt_for_restore() when
        # the appropriate flag (UI or action) was enabled, so its presence
        # is the authoritative signal that restore was requested.
        # Skip when position reached 0% (fully closed) or 100% (fully open)
        # — at extremes, restoring tilt contradicts user intent.
        if self._tilt_before_close is not None:
            restore_tilt = self._tilt_before_close
            self._tilt_before_close = None
            at_extreme = self._position <= 0 or self._position >= 100
            if not at_extreme and restore_tilt > 0 and abs(self._tilt_position - restore_tilt) >= 1:
                _LOGGER.info(
                    "VenetianCover %s: restoring tilt from %d%% to %d%%",
                    self._id,
                    round(self._tilt_position),
                    round(restore_tilt),
                )
                self._loop.call_soon_threadsafe(
                    lambda t=restore_tilt: asyncio.ensure_future(self.set_tilt(int(round(t)))),
                    context=self._context,
                )
            elif at_extreme:
                _LOGGER.debug(
                    "VenetianCover %s: skipping tilt restore at extreme position %d%%",
                    self._id,
                    round(self._position),
                )

    async def set_tilt(self, tilt_position: int) -> None:
        """Setting tilt position."""
        if not 0 <= tilt_position <= 100:
            raise ValueError("Tilt position must be in range from 0 to 100.")

        if abs(self._tilt_position - tilt_position) < 1:
            return

        tilt_diff = abs(self._tilt_position - tilt_position)
        estimated_time_s = tilt_diff / 100 * self._tilt_duration / 1000

        if tilt_position > self._tilt_position:
            _LOGGER.info(
                "Setting tilt %s from %d%% to %d%% (OPENING). Estimated time: %.2fs (tilt_duration=%dms)",
                self._id,
                self._tilt_position,
                tilt_position,
                estimated_time_s,
                self._tilt_duration,
            )
            await self.run_cover(current_operation=OPENING, target_tilt_position=tilt_position)
        elif tilt_position < self._tilt_position:
            _LOGGER.info(
                "Setting tilt %s from %d%% to %d%% (CLOSING). Estimated time: %.2fs (tilt_duration=%dms)",
                self._id,
                self._tilt_position,
                tilt_position,
                estimated_time_s,
                self._tilt_duration,
            )
            await self.run_cover(current_operation=CLOSING, target_tilt_position=tilt_position)

    @property
    def json_position(self) -> PositionDict:
        """Return position dict with int values for API/MQTT/WebUI."""
        return {"position": self.position, "tilt": self.tilt}

    @property
    def tilt(self) -> int:
        return round(self._tilt_position)

    @property
    def tilt_position(self) -> int:
        """Return tilt position (required by BaseVenetianCoverABC)."""
        return self.tilt

    @property
    def tilt_current_operation(self) -> str:
        """Return current tilt operation (required by BaseVenetianCoverABC)."""
        return self._current_operation

    @property
    def last_tilt_timestamp(self) -> float:
        """Return last tilt timestamp (required by BaseVenetianCoverABC)."""
        return self._last_tilt_update

    @property
    def kind(self) -> str:
        return "venetian"

    @property
    def saved_position(self) -> SavedPositionDict:
        """Raw float position for disk persistence (includes tilt)."""
        return {"position": self._position, "tilt": self._tilt_position}

    async def set_cover_tilt_position(self, position: int) -> None:
        """Set cover tilt position (required by BaseVenetianCoverABC)."""
        await self.set_tilt(position)

    async def tilt_open(self) -> None:
        """Opening only tilt cover."""
        estimated_time_s = (100 - self._tilt_position) / 100 * self._tilt_duration / 1000
        _LOGGER.info(
            "Opening tilt cover %s from %d%%. Estimated time: %.2fs (tilt_duration=%dms)",
            self._id,
            self._tilt_position,
            estimated_time_s,
            self._tilt_duration,
        )
        await self.set_tilt(tilt_position=100)

    async def tilt_close(self) -> None:
        """Closing only tilt cover."""
        estimated_time_s = self._tilt_position / 100 * self._tilt_duration / 1000
        _LOGGER.info(
            "Closing tilt cover %s from %d%%. Estimated time: %.2fs (tilt_duration=%dms)",
            self._id,
            self._tilt_position,
            estimated_time_s,
            self._tilt_duration,
        )
        await self.set_tilt(tilt_position=0)

    async def tilt_step_open(self, tilt_step: int | None = None) -> None:
        """Turn the slats tilt_step percent (default 10) further open, stopping at fully open."""
        step = tilt_step or DEFAULT_TILT_STEP
        await self.set_tilt(tilt_position=min(100, round(self._tilt_position) + step))

    async def tilt_step_close(self, tilt_step: int | None = None) -> None:
        """Turn the slats tilt_step percent (default 10) further shut, stopping at fully shut."""
        step = tilt_step or DEFAULT_TILT_STEP
        await self.set_tilt(tilt_position=max(0, round(self._tilt_position) - step))

    def _is_fully_closed(self) -> bool:
        """Closed means down at 0% *and* the slats shut, not just 0%."""
        return self._position <= 0 and self._tilt_position <= 0

    def _save_tilt_for_restore(self) -> None:
        """Save current tilt position for later restoration.

        Called before any movement (open, close, or set_position).
        Determines whether to save based on the call source:
        - UI/HA calls: uses tilt_restore_after_close setting
        - Action calls: uses _action_tilt_restore flag (set by executor)
        """
        if self._from_action:
            should_restore = self._action_tilt_restore
        else:
            should_restore = self._tilt_restore_after_close

        if should_restore and self._tilt_position > 0:
            self._tilt_before_close = self._tilt_position
            _LOGGER.debug(
                "VenetianCover %s: saving tilt=%d%% before movement",
                self._id,
                round(self._tilt_position),
            )
        else:
            self._tilt_before_close = None

    async def close(self) -> None:
        """Close venetian cover.

        If tilt_restore_after_close is enabled, saves the current tilt
        position so it can be restored after the closing movement finishes.
        """
        self._save_tilt_for_restore()
        await super().close()

    async def set_cover_position(self, position: int) -> None:
        """Set cover position with tilt restore support.

        Saves the current tilt so it can be restored after the movement
        finishes, regardless of direction (up or down).

        Args:
            position: Target position (0-100).
        """
        self._save_tilt_for_restore()
        await super().set_cover_position(position)

    async def open(self) -> None:
        """Open venetian cover.

        Saves the current tilt so it can be restored after the
        opening movement finishes (same as close).
        """
        self._save_tilt_for_restore()
        await super().open()

    def update_config_times(self, config: dict) -> None:
        """Update cover timing configuration.

        Args:
            config: Dictionary with timing values as TimePeriod objects.
                   Keys: open_time, close_time, actuator_activation_duration,
                   tilt_duration, tilt_restore_after_close
        """
        super().update_config_times(config)
        if "tilt_duration" in config and config["tilt_duration"]:
            self._tilt_duration = ensure_time_period(config["tilt_duration"]).total_milliseconds
        if "tilt_restore_after_close" in config:
            self._tilt_restore_after_close = bool(config["tilt_restore_after_close"])

    async def run_cover(
        self,
        current_operation: str,
        target_position: int | None = None,
        target_tilt_position: int | None = None,
        **kwargs,
    ) -> None:
        self._context = contextvars.copy_context()
        if self._movement_thread and self._movement_thread.is_alive():
            _LOGGER.warning("Cover movement is already in progress. Stopping first.")
            await self.stop()

        # If STOP was requested, don't start new movement
        if current_operation == STOP:
            await self.stop()
            return

        self._current_operation = current_operation
        self._initial_position = self._position
        self._initial_tilt_position = self._tilt_position
        self._stop_event.clear()
        self._last_update_time = time.monotonic()  # Inicjalizacja czasu ostatniej aktualizacji

        if current_operation == OPENING:
            self._movement_thread = threading.Thread(
                target=self._move_cover,
                args=(
                    "open",
                    self._open_time,
                    self._tilt_duration,
                    target_position,
                    target_tilt_position,
                ),
            )
            self._movement_thread.start()
        elif current_operation == CLOSING:
            self._movement_thread = threading.Thread(
                target=self._move_cover,
                args=(
                    "close",
                    self._close_time,
                    self._tilt_duration,
                    target_position,
                    target_tilt_position,
                ),
            )
            self._movement_thread.start()

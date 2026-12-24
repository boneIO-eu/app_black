"""An input of another boneIO Black, over its native API.

What the neighbour offers decides how it is followed. A button of its own
(an ``event`` entity) sends finished presses, sequences included, which are
taken as they are: ``inverted`` and the click settings of the entry do not
apply. A binary sensor sends its state; in ``event`` mode presses are detected
here from it, with the entry's settings.

Invariants:

- an action runs for a press or a change told while it happens, never for a
  state learnt from a snapshot, nor for what is told late;
- the alarm and the gate covers, which follow the input, hear of a late press
  or change all the same. From late states no click can be told any more: in
  ``event`` mode they hear ``pressed`` for it;
- a hold lasts as long as the neighbour reports it. It has to report it
  periodically (``long_press_mqtt_mode: periodic`` there) for an action that
  repeats, or that waits for a longer hold, to work here;
- a hold detected here ends without a press once the link is lost, for the
  release can no longer be heard, and as well when the release is told late. So
  does a delayed action that a release would have cancelled.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import time

from boneio.components.input.remote.base import RemoteInputBase
from boneio.const import CLICK_SEQUENCES, DOUBLE, LONG, PRESSED, RELEASED, SINGLE, TRIPLE, ClickTypes
from boneio.models.control import InputEvent

_LOGGER = logging.getLogger(__name__)

_PRESSES = frozenset({SINGLE, DOUBLE, TRIPLE, LONG, *CLICK_SEQUENCES.values()})
#: Numbers of the presses detected here. One count for all, so an input made by a reload repeats none.
_numbers = itertools.count(1)


class BoneioApiInput(RemoteInputBase):
    """A remote input fed by a ``BoneioApiDevice``.

    Args:
        device_id: ID of the neighbour in ``remote_devices``.
        sensor_id: The input's id in the neighbour's configuration.
        **kwargs: Forwarded to :class:`RemoteInputBase`.
    """

    def __init__(self, *, device_id: str, sensor_id: str, **kwargs) -> None:
        self._device_id = device_id
        self._sensor_id = sensor_id
        self._mode_warned = False
        self._press = 0
        super().__init__(pin=f"boneio_api:{device_id}:{sensor_id}", **kwargs)
        if self._detector is not None:
            # Only changes are told, and two may be read at once: a release taken for a bounce would leave a hold.
            self._detector.set_debounce(0.0)

    def on_event(self, event_type: str, duration: float | None, seq: int | None = None, late: bool = False) -> None:
        """A press the neighbour detected; ``seq`` is the same in every report of one hold.

        ``late``: too late to act on.
        """
        if self._mode != "event":
            if not self._mode_warned:
                self._mode_warned = True
                _LOGGER.warning(
                    "Remote input '%s': '%s' of '%s' is a button that sends presses; set `mode: event` to use it",
                    self._name, self._sensor_id, self._device_id,
                )
            return
        if event_type not in _PRESSES:
            _LOGGER.debug("Unknown press %r on %s", event_type, self._name)
            return
        if late:
            asyncio.create_task(self._tell_late(event_type))
            return
        self.press_callback(click_type=event_type, duration=duration, press=seq or 0)

    def on_state(self, on: bool, learnt: bool, late: bool = False) -> None:
        """The state of a binary sensor.

        ``learnt`` when it was read, not seen changing, ``late`` when too late to act on.
        """
        if self._inverted:
            on = not on
        if self._mode != "event":
            if late:
                self._state = on
                asyncio.create_task(self._tell_late(PRESSED if on else RELEASED))
            else:
                self._handle_binary_state_change(on, publish_only=learnt)
        elif learnt:
            self.abort()
        elif late:
            untold = self.abort()
            if on or untold:
                asyncio.create_task(self._tell_late(PRESSED))
        else:
            if on:
                self._press = next(_numbers)
            self._feed_detector(is_pressed=on)

    def _on_click_detected(self, click_type: ClickTypes, duration: float | None) -> None:
        # With its number, a report still on its way when the detector is cleared belongs to its hold.
        self.press_callback(click_type=click_type, duration=duration, press=self._press)

    def on_link(self, up: bool) -> None:
        """Whether the neighbour's input can be heard."""
        if up:
            return
        self.abort()
        if self._state:
            asyncio.create_task(self._tell_hold_lost())

    def abort(self) -> bool:
        """Forget a press being detected here, without telling it; whether there was one."""
        return self._detector is not None and self._detector.abort()

    async def _tell_late(self, click_type: ClickTypes) -> None:
        async with self._event_lock:
            if self._mode != "event":
                self._last_state, self._last_timestamp = click_type, time.time()
            self._event_bus.trigger_event(
                InputEvent(entity_id=self.id, state=self._input_state(), late=click_type)
            )

    async def _tell_hold_lost(self) -> None:
        # Behind the lock and in the bus's queue, so after a press just told.
        async with self._event_lock:
            self._event_bus.trigger_event(
                InputEvent(entity_id=self.id, state=self._input_state(), hold_lost=True)
            )

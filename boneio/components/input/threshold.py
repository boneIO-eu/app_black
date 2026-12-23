"""Threshold — a numeric sensor read as a binary sensor.

Invariants:

- on while the value is above ``above``, below ``below``, or strictly
  between them when both are set; once on, it turns off only at
  ``above - hysteresis`` or ``below + hysteresis``, so a value hovering at a
  bound crosses it once;
- off -> on runs ``pressed``, on -> off runs ``released``;
- the first value after registration sets the state without running actions:
  a threshold does not act just because boneIO Black started;
- a value that is not a number (``unavailable``, None, NaN) changes nothing;
- the threshold never subscribes itself: whoever registers it adds
  :meth:`ThresholdInput.on_sensor_event` as an EventBus ``sensor`` listener
  on ``sensor_id`` and removes it again.
"""

from __future__ import annotations

import math
from typing import Any

from boneio.components.input.remote.base import RemoteInputBase
from boneio.models.control import SensorEvent


class ThresholdInput(RemoteInputBase):
    """A binary input fed by the value of any sensor on the EventBus."""

    def __init__(
        self,
        *,
        sensor_id: str,
        above: float | None = None,
        below: float | None = None,
        hysteresis: float = 0.0,
        **kwargs: Any,
    ) -> None:
        self.sensor_id = sensor_id
        self._above = above
        self._below = below
        self._hysteresis = hysteresis
        self._has_value = False
        super().__init__(pin=f"threshold:{sensor_id}", **kwargs)

    def on_sensor_event(self, event: SensorEvent) -> None:
        self.on_value(event.state.state)

    def on_value(self, value: Any) -> None:
        try:
            value = float(value)
        except (TypeError, ValueError):
            return
        if math.isnan(value):
            return
        above, below, hysteresis = self._above, self._below, self._hysteresis
        if self._state:
            on = not ((above is not None and value <= above - hysteresis)
                      or (below is not None and value >= below + hysteresis))
        else:
            on = (above is None or value > above) and (below is None or value < below)
        if not self._has_value:
            self._has_value = True
            self._handle_binary_state_change(on, publish_only=True)
        elif on != self._state:
            self._handle_binary_state_change(on)

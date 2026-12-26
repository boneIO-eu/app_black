"""Warn when the controller has been too hot for an hour.

The board's own temperature sensor, and no other a person added, feeds
:meth:`OverheatMonitor.observe` with what it measured, in °C, before any
filter of its entry. The rule:

- A reading above :data:`HOT_CELSIUS` starts the hour. From then on it runs
  at every reading above :data:`RECOVER_CELSIUS`, also between the two. A
  reading between them starts nothing.
- The alarm rises at the first reading at or after :data:`HOT_SECONDS`.
- One reading at or below :data:`RECOVER_CELSIUS` ends the alarm, and the
  hour starts from nothing.
- A failed reading is no reading: it does not reach the monitor. The time
  between two readings counts only when they are at most
  :data:`MAX_GAP_SECONDS` apart, or one and a half times the interval the
  sensor is read at, whichever is longer. A longer gap is left out of the
  hour, for nobody measured it; what was counted before it stays.

Time is monotonic, so a clock set right after the start changes nothing. A
restart of the application starts the hour again.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from boneio.core.manager.controller_alarm import ControllerAlarm

if TYPE_CHECKING:
    from boneio.core.manager import Manager
    from boneio.integration.homeassistant import HomeAssistantDiscoveryMessage

_LOGGER = logging.getLogger(__name__)

#: The board's own temperature sensor, by section and I2C address; which of the two depends on its version.
BOARD_SENSORS = frozenset({("lm75", 0x48), ("mcp9808", 0x18)})
#: The controller is too hot above this.
HOT_CELSIUS = 74.0
#: The alarm ends at this or below.
RECOVER_CELSIUS = 72.0
#: How long it is too hot before the alarm rises.
HOT_SECONDS = 3600.0
#: The longest time between two readings that counts as measured.
MAX_GAP_SECONDS = 600.0


class OverheatMonitor(ControllerAlarm):
    """Overheating alarm for the controller, fed by the board's temperature sensor."""

    entity_id = "overheat_alert"
    error_type = "temperature"
    topic = "overheat"
    threshold = HOT_CELSIUS

    def __init__(self, manager: Manager) -> None:
        super().__init__(manager)
        #: The sensor that feeds the monitor, as the panel lists it.
        self.sensor_id: str | None = None
        self._max_gap = MAX_GAP_SECONDS
        #: How much of the hour has passed; None when it has not started.
        self._hot_for: float | None = None
        self._read_at = 0.0
        self._since: str | None = None

    def attach(self, interval: float, sensor_id: str | None = None) -> None:
        """Called once the board's temperature sensor is configured.

        Args:
            interval: Seconds between two readings of the sensor.
            sensor_id: Its id.
        """
        self.attached = True
        self.sensor_id = sensor_id
        self._max_gap = max(MAX_GAP_SECONDS, 1.5 * interval)

    def observe(self, celsius: float) -> None:
        """Take one reading.

        Args:
            celsius: What the sensor measured, in °C.
        """
        now = time.monotonic()
        gap, self._read_at = now - self._read_at, now
        self.value = celsius
        if celsius <= RECOVER_CELSIUS:
            self._hot_for = None
            if self.raised:
                _LOGGER.info("Controller temperature back to %.1f °C", celsius)
                self._since = None
                self._set(False)
            return
        if self._hot_for is None:
            if celsius > HOT_CELSIUS:
                self._hot_for = 0.0
            return
        if gap <= self._max_gap:
            self._hot_for += gap
        if self.raised:
            self._refresh()
        elif self._hot_for >= HOT_SECONDS:
            _LOGGER.warning(
                "The controller has been too hot for an hour: %.1f °C, the limit is %.0f °C. "
                "Give the cabinet air and check what heats it.",
                celsius,
                HOT_CELSIUS,
            )
            self._since = datetime.now().astimezone().isoformat(timespec="seconds")
            self._set(True)

    def describe(self) -> str:
        """One line for the diagnostic bundle."""
        if not self.attached:
            return "not measured (no board temperature sensor)"
        if self.value is None:
            return "no reading yet"
        if self.raised:
            return f"{self.value:.1f} °C — OVERHEATING (limit {HOT_CELSIUS:.0f} °C for an hour)"
        return f"{self.value:.1f} °C"

    def display_lines(self) -> list[str]:
        limit = f"above {HOT_CELSIUS:.0f} °C" if self.value > HOT_CELSIUS else f"ends at {RECOVER_CELSIUS:.0f} °C"
        return ["Overheating", f"{self.value:.1f} °C, {limit}"]

    def panel_entry(self) -> dict[str, Any]:
        """Also names the sensor, whose value the panel shows red."""
        return super().panel_entry() | {"sensor_id": self.sensor_id}

    def _error(self) -> dict[str, Any]:
        return {
            "temperature": self._shown,
            "error": f"{self._shown} °C, the limit is {HOT_CELSIUS:.0f} °C",
            "message": f"The controller is overheating: {self._shown} °C, the limit is {HOT_CELSIUS:.0f} °C.",
        }

    def _attributes(self) -> dict[str, Any]:
        return {"temperature": self._shown, "threshold": HOT_CELSIUS, "since": self._since}

    def _discovery(self) -> HomeAssistantDiscoveryMessage:
        from boneio.integration.homeassistant import ha_overheat_alert_availability_message

        return ha_overheat_alert_availability_message(config_helper=self._manager._config_helper)

"""Warn when the controller's supply voltage is too low for its relays.

boneIO Black runs on 24 V and its relay coils are 24 V. The BeagleBone and the
logic keep working from about 9 V, so a controller fed from a 12 V supply looks
healthy everywhere except at the relays: the state says ON, the coil gets half
its voltage, the armature clicks faintly and the contacts do not close. Nothing
reported it, and the supply voltage the board's INA measures was logged only
at debug, so the cause was invisible in the logs a support case gets.

The board's own INA (0x40) feeds :meth:`SupplyMonitor.observe` once per
reading. Two readings in a row below :data:`LOW_VOLTS` raise the alarm, one
reading at or above :data:`RECOVER_VOLTS` clears it: one low sample from a
relay's inrush does not, and a supply hovering at the threshold does not flap.
The alarm is a WARNING in the log and what every
:class:`~boneio.core.manager.controller_alarm.ControllerAlarm` is.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from boneio.core.manager.controller_alarm import ControllerAlarm

if TYPE_CHECKING:
    from boneio.core.manager import Manager
    from boneio.integration.homeassistant import HomeAssistantDiscoveryMessage

_LOGGER = logging.getLogger(__name__)

#: The board's INA, the one that measures the controller's supply.
SUPPLY_INA_ADDRESS = 0x40
#: Below this, 24 V relay coils no longer pull in reliably.
LOW_VOLTS = 20.0
#: The alarm clears only at or above this.
RECOVER_VOLTS = 21.5
#: Consecutive readings below LOW_VOLTS that raise the alarm.
LOW_READINGS = 2


class SupplyMonitor(ControllerAlarm):
    """Supply-voltage alarm for the controller, fed by the board's INA."""

    entity_id = "supply_alert"
    error_type = "power"
    topic = "supply"
    threshold = LOW_VOLTS

    def __init__(self, manager: Manager) -> None:
        super().__init__(manager)
        self._below = 0

    def attach(self) -> None:
        """Called once the board's INA is configured."""
        self.attached = True

    def observe(self, voltage: float) -> None:
        """Take one supply reading.

        Args:
            voltage: Bus voltage in volts.
        """
        self.value = voltage
        if self.raised:
            if voltage >= RECOVER_VOLTS:
                self._below = 0
                _LOGGER.info("Supply voltage back to %.2f V", voltage)
                self._set(False)
            else:
                self._refresh()
            return
        self._below = self._below + 1 if voltage < LOW_VOLTS else 0
        if self._below >= LOW_READINGS:
            _LOGGER.warning(
                "Supply voltage %.2f V is below %.0f V: 24 V relays may click "
                "without closing their contacts. Check the power supply.",
                voltage,
                LOW_VOLTS,
            )
            self._set(True)

    def describe(self) -> str:
        """One line for the diagnostic bundle."""
        if not self.attached:
            return "not measured (no supply INA)"
        if self.value is None:
            return "no reading yet"
        if self.raised:
            return f"{self.value:.2f} V — LOW (below {LOW_VOLTS:.0f} V)"
        return f"{self.value:.2f} V"

    def display_lines(self) -> list[str]:
        return ["Low supply", f"{self.value:.1f} V, needs 24 V"]

    def _error(self) -> dict[str, Any]:
        return {
            "voltage": self.value,
            "error": f"supply {self.value:.2f} V, the controller needs 24 V",
            "message": f"Supply voltage {self.value:.2f} V is too low: 24 V relays may click without switching.",
        }

    def _attributes(self) -> dict[str, Any]:
        return {"voltage": self.value, "threshold": LOW_VOLTS}

    def _discovery(self) -> HomeAssistantDiscoveryMessage:
        from boneio.integration.homeassistant import ha_supply_alert_availability_message

        return ha_supply_alert_availability_message(config_helper=self._manager._config_helper)

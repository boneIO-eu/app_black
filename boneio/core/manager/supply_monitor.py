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
The alarm is a WARNING in the log, an entry in the panel's hardware errors and
a ``problem`` binary_sensor in Home Assistant (and, through its discovery, in
the native API).
"""

from __future__ import annotations

import json
import logging
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from boneio.core.manager import Manager

_LOGGER = logging.getLogger(__name__)

#: The board's INA, the one that measures the controller's supply.
SUPPLY_INA_ADDRESS = 0x40
#: Below this, 24 V relay coils no longer pull in reliably.
LOW_VOLTS = 20.0
#: The alarm clears only at or above this.
RECOVER_VOLTS = 21.5
#: Consecutive readings below LOW_VOLTS that raise the alarm.
LOW_READINGS = 2

ENTITY_ID = "supply_alert"


class SupplyMonitor:
    """Supply-voltage alarm for the controller, fed by the board's INA."""

    def __init__(self, manager: Manager) -> None:
        self._manager = manager
        #: Whether a supply INA exists on this controller at all.
        self.attached = False
        self.voltage: float | None = None
        self.low = False
        #: When the alarm rose, by ``time.monotonic()``.
        self.low_since: float | None = None
        self._below = 0

    def attach(self) -> None:
        """Called once the board's INA is configured."""
        self.attached = True

    def observe(self, voltage: float) -> None:
        """Take one supply reading.

        Args:
            voltage: Bus voltage in volts.
        """
        self.voltage = voltage
        if self.low:
            if voltage >= RECOVER_VOLTS:
                self.low = False
                self.low_since = None
                self._below = 0
                _LOGGER.info("Supply voltage back to %.2f V", voltage)
                self._sync()
            return
        self._below = self._below + 1 if voltage < LOW_VOLTS else 0
        if self._below >= LOW_READINGS:
            self.low = True
            self.low_since = time.monotonic()
            _LOGGER.warning(
                "Supply voltage %.2f V is below %.0f V: 24 V relays may click "
                "without closing their contacts. Check the power supply.",
                voltage,
                LOW_VOLTS,
            )
            self._sync()

    def describe(self) -> str:
        """One line for the diagnostic bundle."""
        if not self.attached:
            return "not measured (no supply INA)"
        if self.voltage is None:
            return "no reading yet"
        if self.low:
            return f"{self.voltage:.2f} V — LOW (below {LOW_VOLTS:.0f} V)"
        return f"{self.voltage:.2f} V"

    def _error_entry(self) -> dict[str, Any]:
        return {
            "type": "power",
            "id": ENTITY_ID,
            "voltage": self.voltage,
            "threshold": LOW_VOLTS,
            "error": f"supply {self.voltage:.2f} V, below {LOW_VOLTS:.0f} V",
            "message": (
                f"Supply voltage {self.voltage:.2f} V is below {LOW_VOLTS:.0f} V. "
                "24 V relays may click without switching."
            ),
        }

    def _sync(self) -> None:
        """Bring the panel's hardware errors and Home Assistant into line."""
        errors = self._manager._hardware_errors
        errors[:] = [e for e in errors if e.get("type") != "power"]
        if self.low:
            errors.append(self._error_entry())
        self.publish_state()

    async def send_ha_autodiscovery(self) -> None:
        """Register the binary_sensor; only on a controller that measures its supply."""
        if not self.attached:
            return
        from boneio.integration.homeassistant import ha_supply_alert_availability_message

        try:
            self._manager.publish_ha_discovery(
                id=ENTITY_ID,
                ha_type="binary_sensor",
                payload=ha_supply_alert_availability_message(
                    config_helper=self._manager._config_helper
                ),
            )
        except Exception as err:  # noqa: BLE001 - discovery must not stop startup
            _LOGGER.warning("Could not register the supply entity: %s", err)
        self.publish_state()

    def publish_state(self) -> None:
        """Retained, like the other diagnostic alerts."""
        if not self.attached:
            return
        topic = self._manager._topic_prefix
        self._manager.send_message(
            topic=f"{topic}/supply/state",
            payload=json.dumps({"state": "ON" if self.low else "OFF"}),
            retain=True,
        )
        self._manager.send_message(
            topic=f"{topic}/supply/attributes",
            payload=json.dumps({"voltage": self.voltage, "threshold": LOW_VOLTS}),
            retain=True,
        )

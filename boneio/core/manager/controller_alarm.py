"""What the alarms about the controller itself share: where they are told.

An alarm that stands is an entry in the panel's hardware errors, a banner in
the panel, a notice on the display and a ``problem`` binary_sensor in Home Assistant (and, through its
discovery, in the native API). When it rises and when it ends is up to each
alarm; it is kept in memory only, so a restart of the application ends it.
"""

from __future__ import annotations

import json
import logging
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from boneio.core.manager import Manager
    from boneio.integration.homeassistant import HomeAssistantDiscoveryMessage

_LOGGER = logging.getLogger(__name__)


class ControllerAlarm:
    """An alarm fed by one sensor of the controller."""

    #: The id of the binary_sensor and of the hardware error.
    entity_id: str
    #: The hardware error's type, this alarm's alone.
    error_type: str
    #: Its topics are ``<prefix>/<topic>/state`` and ``<prefix>/<topic>/attributes``.
    topic: str
    threshold: float

    def __init__(self, manager: Manager) -> None:
        self._manager = manager
        #: Whether the sensor exists on this controller at all.
        self.attached = False
        #: The last reading.
        self.value: float | None = None
        self.raised = False
        #: When the alarm rose, by ``time.monotonic()``.
        self.raised_since: float | None = None
        self._told: float | None = None

    # What each alarm says of itself.

    def _error(self) -> dict[str, Any]:
        """The hardware error's own fields."""
        raise NotImplementedError

    def _attributes(self) -> dict[str, Any]:
        """The binary_sensor's attributes."""
        raise NotImplementedError

    def _discovery(self) -> HomeAssistantDiscoveryMessage:
        """The binary_sensor's discovery message."""
        raise NotImplementedError

    def display_lines(self) -> list[str]:
        """What is wrong and how much, in two lines the display is wide enough for."""
        raise NotImplementedError

    def panel_entry(self) -> dict[str, Any]:
        """The alarm as the panel's banner takes it; ``raised_at`` tells a new alarm from the one before."""
        return {
            "id": self.entity_id,
            "value": self._shown,
            "threshold": self.threshold,
            "raised_at": self.raised_since,
        }

    @property
    def _shown(self) -> float | None:
        return None if self.value is None else round(self.value, 1)

    def _set(self, raised: bool) -> None:
        """Raise or end the alarm, and say so everywhere."""
        self.raised = raised
        self.raised_since = time.monotonic() if raised else None
        self._tell()
        self.publish_state()

    def _refresh(self) -> None:
        """While the alarm stands: say the new value, when it shows as another one."""
        if self._shown != self._told:
            self._tell()
            self._publish_attributes()

    def _tell(self) -> None:
        self._told = self._shown
        errors = self._manager._hardware_errors
        errors[:] = [e for e in errors if e.get("type") != self.error_type]
        if self.raised:
            errors.append({"type": self.error_type, "id": self.entity_id, "threshold": self.threshold, **self._error()})
        self._manager.alarms_changed()

    async def send_ha_autodiscovery(self) -> None:
        """Register the binary_sensor; only on a controller that has the sensor.

        Without it, what an alarm that stood before the sensor was taken out
        left retained is cleared: nothing would ever end it.
        """
        if not self.attached:
            for name in ("state", "attributes"):
                self._manager.send_message(
                    topic=f"{self._manager._topic_prefix}/{self.topic}/{name}", payload=None, retain=True
                )
            return
        try:
            self._manager.publish_ha_discovery(id=self.entity_id, ha_type="binary_sensor", payload=self._discovery())
        except Exception as err:  # noqa: BLE001 - discovery must not stop startup
            _LOGGER.warning("Could not register the %s entity: %s", self.entity_id, err)
        self.publish_state()

    def publish_state(self) -> None:
        """Retained, like the other diagnostic alerts."""
        if not self.attached:
            return
        self._publish("state", {"state": "ON" if self.raised else "OFF"})
        self._publish_attributes()

    def _publish_attributes(self) -> None:
        self._publish("attributes", self._attributes())

    def _publish(self, name: str, payload: dict[str, Any]) -> None:
        self._manager.send_message(
            topic=f"{self._manager._topic_prefix}/{self.topic}/{name}", payload=json.dumps(payload), retain=True
        )

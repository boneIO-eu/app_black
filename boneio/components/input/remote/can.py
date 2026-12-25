"""Edge Input 4 input over CAN - a remote input like Black's own inputs.

The module counts clicks itself, with the same timings as Black's
``MultiClickDetector`` (220 ms between clicks, 400 ms for a long press), and
sends the result in TPDO2; its input states come in TPDO1. So in ``event``
mode there is no detector here: the module's event codes map straight to
click types. Sequences (``double_then_long`` ...) and periodic long-press
events do not exist on the module. A slave Black sends a long press for as
long as it is held, without its duration: a repeating action runs at every
report, and ``min_duration`` and ``max_duration`` do not apply.
"""

from __future__ import annotations

import logging

from boneio.components.input.remote.base import RemoteInputBase
from boneio.const import DOUBLE, LONG, SINGLE, TRIPLE
from boneio.core.events import EventBus

_LOGGER = logging.getLogger(__name__)

# TPDO2 event codes (boneio-edge-input4 README)
EVENT_SINGLE = 3
EVENT_DOUBLE = 4
EVENT_TRIPLE = 5
EVENT_LONG = 6


class CANInput(RemoteInputBase):
    """One input (1-4) of an Edge Input 4 module.

    Args:
        device_id: ID of the module in ``remote_devices``.
        sensor_id: Input number on the module, "1"-"4".
        id: Local input id.
        name: Display name.
        event_bus: EventBus.
        actions: Parsed actions, keyed by click type.
        availability_topic: The module's ``<prefix>/can/<serial>/state``.
        ha_device: The Home Assistant device the input belongs to, when it
            is not the master's (a slave Black's inputs are on the slave).
        **kwargs: Forwarded to :class:`RemoteInputBase`.
    """

    def __init__(
        self,
        *,
        device_id: str,
        sensor_id: str,
        id: str,
        name: str,
        event_bus: EventBus,
        actions: dict,
        availability_topic: str | None = None,
        ha_device: dict | None = None,
        **kwargs,
    ) -> None:
        self._device_id = device_id
        self._sensor_id = sensor_id
        #: The module's online/offline topic, a second availability in HA.
        self.availability_topic = availability_topic
        self.ha_device = ha_device
        super().__init__(
            id=id,
            name=name,
            pin=f"can:{device_id}:{sensor_id}",
            event_bus=event_bus,
            actions=actions,
            use_detector=False,
            **kwargs,
        )

    def on_state(self, value: bool, publish_only: bool) -> None:
        """Input state from the module (binary_sensor mode only).

        Args:
            value: True while the input is active.
            publish_only: A state read rather than seen changing - published,
                no actions run.
        """
        if self._mode != "binary_sensor":
            return
        if self._inverted:
            value = not value
        # TPDO1 carries all four inputs: one that did not change runs nothing.
        if not publish_only and value == self._state:
            return
        self._handle_binary_state_change(value, publish_only=publish_only)

    def on_event(self, code: int, press: int | None = None) -> None:
        """A click the module detected (event mode only).

        Args:
            code: The event code.
            press: Number of the press, the same in each report of a hold. An
                Edge Input 4 reports a hold once and has none.
        """
        if self._mode != "event":
            return
        if code == EVENT_SINGLE:
            clicks = [SINGLE]
        elif code == EVENT_DOUBLE:
            clicks = [DOUBLE]
        elif code == EVENT_TRIPLE:
            # As MultiClickDetector does with triple click off.
            clicks = [TRIPLE] if self._enable_triple_click else [DOUBLE, SINGLE]
        elif code == EVENT_LONG:
            clicks = [LONG]
        else:
            _LOGGER.debug("Unknown event code %d on %s", code, self._name)
            return
        for click in clicks:
            _LOGGER.debug("Click on CAN input %s: %s", self._name, click)
            self.press_callback(click_type=click, duration=None, press=press)

    @property
    def device_id(self) -> str:
        return self._device_id

    @property
    def sensor_id(self) -> str:
        return self._sensor_id

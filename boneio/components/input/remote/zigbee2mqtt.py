"""Zigbee2MQTT input — a sensor or a button of a Zigbee device.

``<ieee>/<property>`` follows a binary property of the device, already read
as on/off by its ``value_on``; ``<ieee>/action/<value>`` is one button value
of the device's ``action``.

Invariants:

- the input never subscribes itself: its ``Zigbee2MQTTDevice`` reads the
  device's one state topic and calls :meth:`Zigbee2MQTTInput.on_zigbee_state`;
- an action value runs ``single``, with no click detection - Zigbee2MQTT
  reports finished clicks;
- a retained state is taken without running actions in ``binary_sensor``
  mode and ignored in ``event`` mode; a retained action never gets here.
"""

from __future__ import annotations

from boneio.components.input.remote.base import RemoteInputBase
from boneio.const import SINGLE


class Zigbee2MQTTInput(RemoteInputBase):
    """A remote input fed by a Zigbee2MQTT bridge device."""

    def __init__(self, *, device_id: str, sensor_id: str, **kwargs) -> None:
        self._device_id = device_id
        self._sensor_id = sensor_id
        super().__init__(
            pin=f"zigbee2mqtt:{device_id}:{sensor_id}",
            use_detector="/action/" not in sensor_id,
            **kwargs,
        )

    def on_zigbee_state(self, state: bool | None, event: str | None, retained: bool) -> None:
        if event is not None:
            self.press_callback(click_type=SINGLE)
            return
        if state is None:
            return
        if self._inverted:
            state = not state
        if self._mode != "event":
            self._handle_binary_state_change(state, publish_only=retained)
        elif not retained:
            self._feed_detector(is_pressed=state)

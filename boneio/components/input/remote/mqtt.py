"""MQTT binary sensor input — a remote input carried over MQTT.

The obvious use is mirroring another boneIO: a peer publishes its inputs at
``<its topic prefix>/input/<input id>``, and this subscribes to exactly that,
so a button on one controller can drive a relay on another with nothing in
between but the broker.

It is not limited to boneIO. Anything that publishes an on/off payload on a
topic works — an ESPHome device in MQTT mode, a Zigbee bridge, a script — by
giving the entry an explicit ``topic``. A device that wraps its state in JSON
or uses its own words for it (an alarm panel's ``{"val":1}``, ``disarmed``) is
read with ``value_key``, ``payload_on`` and ``payload_off``.

What it is *not* for: a flag you flip by hand from Home Assistant. That is a
`virtual_switch`, which boneIO owns and persists. This is for mirroring
something that already exists somewhere else.
"""

from __future__ import annotations

import json
import logging
import re

from boneio.components.input.remote.base import RemoteInputBase
from boneio.const import LONG
from boneio.core.events import EventBus

_LOGGER = logging.getLogger(__name__)

#: Payloads that mean "on". Three vocabularies at once, because the three
#: things people point this at do not agree: boneIO publishes pressed/released,
#: ESPHome publishes ON/OFF, and everything else publishes true/1.
_TRUTHY = frozenset({"on", "true", "1", "pressed", "open", "opening", "active"})
_FALSY = frozenset({"off", "false", "0", "released", "closed", "closing", "inactive"})

#: Where a boneIO publishes an input: boneio/<its id>/input/<input id>.
_BONEIO_INPUT_TOPIC = re.compile(r"boneio/[^/]+/input/[^/]+")


def _word(value: object) -> str:
    """A payload or a JSON value as the word compared: true/false, 1 for 1.0, any case."""
    if isinstance(value, bool):
        value = "true" if value else "false"
    elif isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip().strip('"').lower()


class MqttBinarySensorInput(RemoteInputBase):
    """A remote input whose state arrives on an MQTT topic.

    Args:
        device_id: ID of the remote device, from ``remote_devices``.
        sensor_id: The input's id on that device.
        topic: Topic to subscribe to.
        value_key: Field of a JSON payload holding the state; dots go deeper,
            a number indexes a list. None reads the whole payload.
        payload_on: The device's word for on. Alone, anything else is off.
        payload_off: The device's word for off. Alone, anything else is on.
        id: Local input id.
        name: Display name.
        event_bus: EventBus.
        actions: Parsed actions, keyed by click type.
        **kwargs: Forwarded to :class:`RemoteInputBase`.
    """

    def __init__(
        self,
        *,
        device_id: str,
        sensor_id: str,
        topic: str,
        id: str,
        name: str,
        event_bus: EventBus,
        actions: dict,
        value_key: str | None = None,
        payload_on: str | None = None,
        payload_off: str | None = None,
        **kwargs,
    ) -> None:
        self._device_id = device_id
        self._sensor_id = sensor_id
        self._topic = topic
        self._value_key = str(value_key) if value_key not in (None, "") else None
        self._payload_on = _word(payload_on) if payload_on not in (None, "") else None
        self._payload_off = _word(payload_off) if payload_off not in (None, "") else None
        # A controller empties its input topics when it stops publishing. Anywhere
        # else, or with "" given as a word, an empty message is the device's own.
        self._empty_is_no_state = (
            _BONEIO_INPUT_TOPIC.fullmatch(topic) is not None and "" not in (payload_on, payload_off)
        )
        # The last state taken, after inversion; None until the first message.
        self._level: bool | None = None

        super().__init__(
            id=id,
            name=name,
            pin=f"mqtt:{device_id}:{sensor_id}",
            event_bus=event_bus,
            actions=actions,
            **kwargs,
        )

        _LOGGER.debug(
            "Created MQTT binary sensor input %s (mode=%s, topic=%s)",
            id,
            self._mode,
            topic,
        )

    @property
    def topic(self) -> str:
        """The topic this input listens on."""
        return self._topic

    @staticmethod
    def parse_state(payload: str) -> bool | None:
        """Read an on/off payload, or None if it is not one.

        Returns:
            True or False, or None when the payload means nothing here — in
            which case the caller leaves the state alone rather than guessing,
            because a wrong guess silently drives a relay.
        """
        text = (payload or "").strip().strip('"').lower()
        if text in _TRUTHY:
            return True
        if text in _FALSY:
            return False
        return None

    def _reading(self) -> tuple:
        """Everything that decides which state a message on the topic means."""
        return (self._topic, self._value_key, self._payload_on, self._payload_off, self._inverted, self._mode)

    def take_over(self, previous: MqttBinarySensorInput) -> None:
        """Start from the state the entry's previous object had, if it read the topic the same way.

        A reload rebuilds every input; without this, the next unchanged frame
        of a device that publishes on a timer would run the actions again.
        Publishes and runs nothing: the state is learnt, not seen changing.
        """
        if previous._level is None or previous._reading() != self._reading():
            return
        self._level = previous._level
        self._state = previous._state
        self._last_state = previous._last_state
        self._last_timestamp = previous._last_timestamp

    def read_state(self, payload: str) -> bool | None:
        """The state a message carries under this entry's settings, or None.

        With ``value_key`` the payload must be JSON holding that field. With
        neither ``payload_on`` nor ``payload_off`` the word is read as
        :meth:`parse_state` reads it; with one, that word or anything else;
        with both, one of the two or None.
        """
        value: object = payload or ""
        if self._value_key:
            try:
                value = json.loads(value)
            except ValueError:
                return None
            for part in self._value_key.split("."):
                if isinstance(value, dict) and part in value:
                    value = value[part]
                elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
                    value = value[int(part)]
                else:
                    return None
        word = _word(value)
        if self._payload_on is None and self._payload_off is None:
            return self.parse_state(word)
        if word == self._payload_on:
            return True
        if word == self._payload_off:
            return False
        if self._payload_on is None:
            return True
        if self._payload_off is None:
            return False
        return None

    async def on_mqtt_message(self, _topic: str, payload: str, retained: bool = False) -> None:
        """Handle a message on the subscribed topic.

        Without ``value_key`` two payload shapes are understood. A plain
        on/off state is the usual one. A JSON object with ``event_type`` is
        what a boneIO *event* input publishes — a click that has already been
        classified — and in event mode it is passed through as-is rather than
        re-derived from a state this side never saw.

        A retained message is the broker replaying what it stored, on every
        subscribe — so on every reconnect. It says what the state *is*, not
        that it just changed: binary_sensor mode takes it without running
        actions, and event mode ignores it, because a lone ``pressed`` with no
        release would turn into a long press.

        A live state equal to the last one taken is dropped: many devices
        publish their state on a timer, and only a change is an event.

        On a boneIO's input topic an empty message is a retained state taken
        back, as a controller does that no longer publishes its inputs: it is
        dropped. From another device it is a payload like any other.

        Args:
            _topic: The topic it arrived on; unused, one subscription per input.
            payload: The message.
            retained: The broker is replaying its stored copy, not forwarding
                a live message.
        """
        text = (payload or "").strip()
        if not text and self._empty_is_no_state:
            return

        if retained and self._mode == "event":
            _LOGGER.debug("Input %s: ignoring retained message in event mode", self.id)
            return

        if not self._value_key and text.startswith("{"):
            try:
                event = json.loads(text)
            except ValueError:
                event = {}
            event_type = event.get("event_type")
            if event_type:
                if self._mode == "event" and event_type == LONG:
                    # The reports of one hold are told by the duration: the topic gives them no number.
                    duration = event.get("duration")
                    self.press_callback(
                        click_type=LONG, duration=duration if isinstance(duration, int | float) else None, press=0
                    )
                elif self._mode == "event":
                    self.press_callback(click_type=event_type, duration=None)
                else:
                    _LOGGER.debug(
                        "Input %s got a click event but is in binary_sensor mode; "
                        "set `mode: event` to use it.",
                        self.id,
                    )
                return

        state = self.read_state(text)
        if state is None and (self._value_key or self._payload_on is not None or self._payload_off is not None):
            # Devices read this way often publish on a timer: one warning per frame floods the log.
            _LOGGER.debug("Input %s: no state in %r, keeping the last one", self.id, payload)
            return
        if state is None:
            _LOGGER.warning(
                "Input %s: cannot read %r as a state. Expected on/off, "
                "true/false, 1/0 or pressed/released.",
                self.id,
                payload,
            )
            return

        if self._inverted:
            state = not state

        if state == self._level and not retained:
            return
        self._level = state

        if self._mode == "event":
            self._feed_detector(is_pressed=state)
        else:
            self._handle_binary_state_change(state, publish_only=retained)

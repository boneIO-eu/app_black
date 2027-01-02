"""The MQTT topics an output of another device is switched and read on.

A ``remote_outputs`` entry that names its ``command_topic`` drives a device
with topics and words of its own, such as an output of an alarm panel. Each
such output has one :class:`MqttOutputTopics`, which stands where a remote
device stands for the others.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from boneio.components.input.remote.mqtt import MqttBinarySensorInput, _word
from boneio.const import OFF, OFFLINE, ON, ONLINE

if TYPE_CHECKING:
    from boneio.core.messaging import MessageBus

_LOGGER = logging.getLogger(__name__)

#: How long the device gets to report what a command did.
CONFIRM_SECONDS = 5.0


class MqttOutputTopics:
    """Commands to one output, and what its device tells of it.

    Args:
        command_topic: Where the output takes commands.
        topic: Where the device tells its state. Without one the state is what was sent last.
        payload_on: The device's word for on, sent and read.
        payload_off: The device's word for off, sent and read.
        availability_topic: Where the device says ``online`` and ``offline``. Until it does, it is there.
    """

    def __init__(
        self,
        command_topic: str,
        topic: str | None = None,
        payload_on: Any = None,
        payload_off: Any = None,
        availability_topic: str | None = None,
    ) -> None:
        self.command_topic = command_topic
        self._payload_on = ON if payload_on in (None, "") else str(payload_on)
        self._payload_off = OFF if payload_off in (None, "") else str(payload_off)
        self._topic = topic or None
        self._availability_topic = availability_topic or None
        self._on: bool | None = None
        self._online = True
        self._tell_state: Callable[[bool], None] | None = None
        self._tell_available: Callable[[bool], None] | None = None
        self._confirming: asyncio.TimerHandle | None = None

    @classmethod
    def of(cls, entry: dict[str, Any], previous: Any = None) -> MqttOutputTopics | None:
        """Those of a ``remote_outputs`` entry, None when it names no command topic.

        ``previous``, what the entry had before a reload, goes on when nothing
        of it changed: it knows the state, which nobody would tell again.
        """
        if not entry.get("command_topic"):
            return None
        new = cls(**{key: entry.get(key) for key in (
            "command_topic", "topic", "payload_on", "payload_off", "availability_topic")})
        return previous if isinstance(previous, cls) and previous._key == new._key else new

    @property
    def _key(self) -> tuple:
        return (self.command_topic, self._topic, self._payload_on, self._payload_off, self._availability_topic)

    # ------------------------------------------------------------ listening

    def _listened(self) -> list[tuple[str, Callable]]:
        return [(topic, heard) for topic, heard in (
            (self._topic, self._on_state), (self._availability_topic, self._on_availability)) if topic]

    async def follow(self, message_bus: MessageBus) -> None:
        """Listen; without a connection the bus subscribes on the next one, as on every reconnect."""
        for topic, heard in self._listened():
            try:
                await message_bus.subscribe_and_listen(topic, heard)
            except Exception as err:  # noqa: BLE001 - one topic, not all of them
                _LOGGER.error("Could not subscribe %s: %s", topic, err)

    async def leave(self, message_bus: MessageBus) -> None:
        """Listen no more."""
        for topic, heard in self._listened():
            try:
                await message_bus.unsubscribe_and_stop_listen(topic, heard)
            except Exception as err:  # noqa: BLE001 - the listener is off already
                _LOGGER.debug("Could not unsubscribe %s: %s", topic, err)

    async def _on_state(self, topic: str, payload: str) -> None:
        word = _word(payload or "")
        if word == _word(self._payload_on):
            self._on = True
        elif word == _word(self._payload_off):
            self._on = False
        elif (told := MqttBinarySensorInput.parse_state(word)) is not None:
            self._on = told
        else:
            _LOGGER.debug("No state in %r on %s, keeping the last one", payload, topic)
            return
        if self._tell_state:
            self._tell_state(self._on)
        if not self._availability_topic:
            # The broker tells it again after a reconnect: a command it missed can go out now.
            self._tell_online(True)

    async def _on_availability(self, _topic: str, payload: str) -> None:
        word = _word(payload or "")
        if word in (ONLINE, OFFLINE):
            self._tell_online(word == ONLINE)

    def _tell_online(self, online: bool) -> None:
        self._online = online
        if self._tell_available:
            self._tell_available(online)

    # ------------------------------------- what a remote output asks a device

    def get_output_is_on(self, _output_id: str) -> bool | None:
        """What the device told last; None before it did."""
        return self._on

    def register_output_callback(self, _output_id: str, callback: Callable[[bool], None]) -> None:
        """``callback(on)`` on every report."""
        self._tell_state = callback

    def register_availability_callback(self, _output_id: str, callback: Callable[[bool], None]) -> None:
        """``callback(available)`` now and whenever the device says so."""
        self._tell_available = callback
        callback(self._online)

    def unregister_output_callback(self, _output_id: str) -> None:
        """Tell the output nothing more."""
        self._tell_state = self._tell_available = None

    async def control_output(
        self, output_id: str, action: str, message_bus: MessageBus | None = None, brightness: int | None = None
    ) -> bool:
        """Send the device's word for ON or OFF, now or not at all.

        Returns:
            False when the device is away, there is no connection to the
            broker, or the output cannot do what is asked.
        """
        if message_bus is None or brightness is not None or action not in (ON, OFF) or not self._online:
            return False
        on = action == ON
        if not message_bus.send_command(self.command_topic, self._payload_on if on else self._payload_off):
            return False
        if self._confirming:
            self._confirming.cancel()
        if self._topic:
            self._confirming = asyncio.get_running_loop().call_later(CONFIRM_SECONDS, self._confirm, output_id, on)
        return True

    def _confirm(self, output_id: str, on: bool) -> None:
        """Go back to what the device told last, when that is not what it was asked for."""
        self._confirming = None
        if self._on is None or self._on == on or self._tell_state is None:
            return
        _LOGGER.warning(
            "Output '%s' did not turn %s: nothing came on %s after %s was sent to %s",
            output_id, ON if on else OFF, self._topic, self._payload_on if on else self._payload_off, self.command_topic,
        )
        self._tell_state(self._on)

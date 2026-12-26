"""MQTT-based remote device implementation.

Supports controlling outputs and covers on remote devices via MQTT.
Works with boneIO Black, ESPHome, and other MQTT-enabled devices.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Callable
from time import monotonic
from typing import TYPE_CHECKING, Any

from boneio.const import CLOSED, CLOSING, IDLE, OFFLINE, ONLINE, OPEN, OPENING, STATE, UNKNOWN
from boneio.core.remote.base import (
    RemoteDevice,
    RemoteDeviceProtocol,
    RemoteDeviceType,
)

if TYPE_CHECKING:
    from boneio.core.messaging import MessageBus

_LOGGER = logging.getLogger(__name__)

#: A state this long after "offline" is not one that was still on its way.
BACK_AFTER_SECONDS = 10.0
#: An "offline" this soon after "online" may be the last will of the session
#: before, which the broker sends once it misses its keepalive.
WILL_SECONDS = 120.0
#: How long the broker gets to answer with what it holds retained.
ANSWER_SECONDS = 5.0
#: A movement not heard of for this long has ended. A boneIO Black tells of it
#: every second, unless it has no position (a gate); ESPHome as often as the
#: cover's platform does.
SILENT_SECONDS = {RemoteDeviceType.BONEIO_BLACK.value: 10.0}
SILENT_SECONDS_OTHERWISE = 120.0
#: "none" is what a cover group publishes for a position it does not know.
_OPERATIONS = {OPENING: 1, CLOSING: 2, OPEN: 0, CLOSED: 0, IDLE: 0, UNKNOWN: 0, "none": 0}


class MQTTRemoteDevice(RemoteDevice):
    """MQTT-based remote device.
    
    Controls outputs and covers on remote devices via MQTT messages.
    Topic prefix is automatically derived from device_id (e.g., "boneio/blk_abc123").
    
    Args:
        id: Device identifier (e.g., "blk_abc123" for boneIO Black)
        name: Human-readable name
        device_type: Type of remote device (affects command format)
        outputs: Optional list of known outputs
        covers: Optional list of known covers
    """
    
    def __init__(
        self,
        id: str,
        name: str,
        device_type: RemoteDeviceType = RemoteDeviceType.BONEIO_BLACK,
        outputs: list[dict[str, Any]] | None = None,
        covers: list[dict[str, Any]] | None = None,
    ) -> None:
        """Initialize MQTT remote device.
        
        Args:
            id: Device identifier (e.g., "blk_abc123")
            name: Human-readable name
            device_type: Type of remote device
            outputs: Optional list of known outputs
            covers: Optional list of known covers
        """
        super().__init__(
            id=id,
            name=name,
            protocol=RemoteDeviceProtocol.MQTT,
            device_type=device_type,
            config={},
        )
        
        # Build topic prefix from device_id
        # For boneIO Black: id="blk_abc123" -> topic="boneio/blk_abc123"
        if device_type == RemoteDeviceType.BONEIO_BLACK:
            self._topic_prefix = f"boneio/{id}"
        else:
            # For other devices, use id as-is
            self._topic_prefix = id
        
        # Lists given in the config are the user's; discovery only fills the
        # ones left empty, and keeps refilling them as the peer changes.
        self.outputs_from_config = bool(outputs)
        self.covers_from_config = bool(covers)
        if outputs:
            self.set_outputs(outputs)
        if covers:
            self.set_covers(covers)
        
        # Of each cover that has a remote output entry: who follows it and what it last told.
        self._cover_callbacks: dict[str, list[Callable[[dict[str, Any]], None]]] = {}
        self._cover_availability: dict[str, list[Callable[[bool], None]]] = {}
        self._cover_states: dict[str, dict[str, Any]] = {}
        # Covers that told a position in numbers, not only by being open or closed.
        self._with_position: set[str] = set()
        # Whether what a cover sends has a tilt: only one with slats sends it.
        self._tilts: dict[str, bool] = {}
        # Topic -> (cover, or None for the device itself; what a plain payload on it is).
        self._listening: dict[str, tuple[str | None, str]] = {}
        self._listen_lock = asyncio.Lock()
        self._bus: MessageBus | None = None
        self._online: bool | None = None
        self._online_at = -math.inf
        self._offline_at = 0.0
        # Asks the broker again whether the device is offline, until it answers.
        self._asking: asyncio.Task[None] | None = None
        # Cover -> the end of a movement nobody tells the end of.
        self._movement_ends: dict[str, asyncio.TimerHandle] = {}
        #: Whether this controller uses a broker at all; without one the device cannot be reached.
        self.has_broker = True
        self._refusal_told = False

        _LOGGER.info(
            "Configured MQTT remote device '%s' (id=%s, topic=%s)",
            name, id, self._topic_prefix
        )
    
    @property
    def topic_prefix(self) -> str:
        """Get MQTT topic prefix."""
        return self._topic_prefix
    
    def _get_output_command_topic(self, output_id: str) -> str:
        """Get MQTT command topic for output.
        
        Args:
            output_id: ID of the output
            
        Returns:
            MQTT topic for sending commands
        """
        if self._device_type == RemoteDeviceType.BONEIO_BLACK:
            return f"{self._topic_prefix}/cmd/output/{output_id}/set"
        elif self._device_type == RemoteDeviceType.ESPHOME:
            return f"{self._topic_prefix}/switch/{output_id}/command"
        else:
            # Generic format
            return f"{self._topic_prefix}/cmd/output/{output_id}/set"
    
    def _get_cover_command_topic(self, cover_id: str) -> str:
        """Get MQTT command topic for cover.
        
        Args:
            cover_id: ID of the cover
            
        Returns:
            MQTT topic for sending commands
        """
        if self._device_type == RemoteDeviceType.BONEIO_BLACK:
            return f"{self._topic_prefix}/cmd/cover/{cover_id}/set"
        elif self._device_type == RemoteDeviceType.ESPHOME:
            return f"{self._topic_prefix}/cover/{cover_id}/command"
        else:
            # Generic format
            return f"{self._topic_prefix}/cmd/cover/{cover_id}/set"
    
    def _get_cover_position_topic(self, cover_id: str) -> str:
        """Get MQTT topic for setting cover position.
        
        Args:
            cover_id: ID of the cover
            
        Returns:
            MQTT topic for setting position
        """
        if self._device_type == RemoteDeviceType.BONEIO_BLACK:
            return f"{self._topic_prefix}/cmd/cover/{cover_id}/pos"
        elif self._device_type == RemoteDeviceType.ESPHOME:
            return f"{self._topic_prefix}/cover/{cover_id}/position/command"
        else:
            return f"{self._topic_prefix}/cmd/cover/{cover_id}/pos"
    
    # -- what the covers tell ------------------------------------------------
    # Only of the covers: the device does not say so of its outputs, which are
    # taken as always there and in the state they were last asked for.

    def _state_topics(self) -> dict[str, tuple[str | None, str]]:
        """The topics that tell of the covers followed now, as ``_listening`` holds them.

        Exact ones: a wildcard would have the broker deliver twice to
        whoever listens on one of them too. The device's own first and a
        position before the state, as the broker replays them in this order.
        """
        prefix = self._topic_prefix
        if not self._cover_callbacks or self._device_type not in (RemoteDeviceType.BONEIO_BLACK, RemoteDeviceType.ESPHOME):
            return {}
        if self._device_type == RemoteDeviceType.BONEIO_BLACK:
            device, topics = f"{prefix}/{STATE}", {"pos": "position", "state": "state"}
        else:
            device = f"{prefix}/status"
            topics = {"position/state": "position", "tilt/state": "tilt", "state": "state"}
        return {device: (None, "state")} | {
            f"{prefix}/cover/{cover_id}/{topic}": (cover_id, field)
            for cover_id in self._cover_callbacks for topic, field in topics.items()
        }

    async def follow_covers(self, message_bus: MessageBus) -> None:
        """Listen on what the registered covers need now, and on nothing else.

        Without a connection the bus subscribes on the next one, as it does
        again on every reconnect.
        """
        self._bus = message_bus
        async with self._listen_lock:
            wanted = self._state_topics()
            # What is not followed any more is not known any more.
            for cover_id in (self._cover_states.keys() | self._tilts.keys()) - self._cover_callbacks.keys():
                self._cover_states.pop(cover_id, None)
                self._with_position.discard(cover_id)
                self._tilts.pop(cover_id, None)
                self._movement_goes_on(cover_id, False)
            if not wanted:
                self._stop_asking()
                self._online = None
            await self._stop_listening([topic for topic in self._listening if topic not in wanted])
            for topic, meaning in wanted.items():
                if topic in self._listening:
                    continue
                self._listening[topic] = meaning
                try:
                    await message_bus.subscribe_and_listen(topic, self._on_message, retain_aware=True)
                except Exception as err:  # noqa: BLE001 - one topic, not all of them
                    _LOGGER.error("Could not subscribe %s of '%s': %s", topic, self._name, err)

    async def _stop_listening(self, topics: list[str]) -> None:
        for topic in topics:
            del self._listening[topic]
            try:
                await self._bus.unsubscribe_and_stop_listen(topic, self._on_message)
            except Exception as err:  # noqa: BLE001 - the listener is off already
                _LOGGER.debug("Could not unsubscribe %s: %s", topic, err)

    async def stop(self) -> None:
        """Stop following every cover; what they told stays, for the device that takes over."""
        self._cover_callbacks.clear()
        self._cover_availability.clear()
        async with self._listen_lock:
            self._stop_asking()
            for cover_id in list(self._movement_ends):
                self._movement_goes_on(cover_id, False)
            await self._stop_listening(list(self._listening))

    def take_over(self, previous: MQTTRemoteDevice) -> None:
        """Start from what the device this one replaces after a reload knew: a peer may never tell it again."""
        self._tilts = dict(previous._tilts)
        for own, theirs, given in (
            (self._outputs, previous._outputs, self.outputs_from_config),
            (self._covers, previous._covers, self.covers_from_config),
        ):
            if not given and not own:
                own.extend(theirs)
        known = {entry["id"]: entry for entry in previous._covers}
        for entry in self._covers:
            for key in ("kind", "supports_tilt"):
                if key not in entry and key in known.get(entry["id"], {}):
                    entry[key] = known[entry["id"]][key]

    @property
    def _covers_available(self) -> bool:
        return self.has_broker and self._online is not False

    def register_cover_callback(self, cover_id: str, callback: Callable[[dict[str, Any]], None]) -> None:
        """``callback(state)`` on every change of the cover; ``follow_covers`` then listens for them.

        ``state`` has ``position`` and ``tilt`` (0.0-1.0, None while not
        known), ``current_operation`` (0 idle, 1 opening, 2 closing) and ``available``.
        """
        self._cover_callbacks.setdefault(cover_id, []).append(callback)

    def register_cover_availability_callback(self, cover_id: str, callback: Callable[[bool], None]) -> None:
        """``callback(available)`` now and on every change. A device not heard to be offline is available."""
        self._cover_availability.setdefault(cover_id, []).append(callback)
        callback(self._covers_available)

    def cover_tilts(self, cover_id: str) -> bool | None:
        """Whether the cover has slats, by what it sends; None while that does not tell."""
        return self._tilts.get(cover_id)

    def covers_described(self) -> None:
        """Have the followers look again at whether their cover can be reached and what it can do."""
        for callbacks in list(self._cover_availability.values()):
            for callback in list(callbacks):
                callback(self._covers_available)

    def unregister_cover_callbacks(self, cover_id: str, state: Callable, availability: Callable) -> None:
        """Drop one follower of the cover."""
        for callbacks, callback in ((self._cover_callbacks, state), (self._cover_availability, availability)):
            callbacks[cover_id] = [other for other in callbacks.get(cover_id, ()) if other != callback]
            if not callbacks[cover_id]:
                del callbacks[cover_id]

    async def _on_message(self, topic: str, payload: str, retained: bool = False) -> None:
        if topic not in self._listening:
            return  # one still on its way as it was let go
        cover_id, field = self._listening[topic]
        try:
            told = json.loads(payload)
        except ValueError:
            told = payload.strip()
        if not isinstance(told, dict):
            told = {field: told}
        word = told.get("state")
        word = word.lower() if isinstance(word, str) else None
        if cover_id is not None:
            self._read_cover(cover_id, told, word, retained)
        elif word == ONLINE:
            # A kept one does not say when the device came: after a power cut of
            # both controllers it may be just before this one heard of it, with
            # the last will of its old session still to come.
            self._online_at = monotonic()
            self._set_online(True)
        elif word == OFFLINE:
            if retained:
                self._set_online(False)
            elif self._asking is None:
                if self._online and monotonic() - self._online_at < WILL_SECONDS:
                    self._asking = asyncio.create_task(self._ask_again(topic))
                else:
                    self._set_online(False)

    async def _ask_again(self, topic: str) -> None:
        """Have the broker tell again what it holds: a device that stopped left "offline" there, a last will did not."""
        async with self._listen_lock:
            if topic not in self._listening or self._bus is None:
                self._stop_asking()
                return
            try:
                await self._bus.unsubscribe_and_stop_listen(topic, self._on_message)
            except Exception as err:  # noqa: BLE001 - the listener is off already
                _LOGGER.debug("Could not unsubscribe %s: %s", topic, err)
            try:
                await self._bus.subscribe_and_listen(topic, self._on_message, retain_aware=True)
            except Exception as err:  # noqa: BLE001 - no answer comes, then
                _LOGGER.debug("Could not subscribe %s: %s", topic, err)
        await asyncio.sleep(ANSWER_SECONDS)
        if self._asking is asyncio.current_task():  # nothing came meanwhile
            self._set_online(False)

    def _stop_asking(self) -> None:
        """No answer is waited for any more; a subscription under way is finished."""
        self._asking = None

    def _movement_goes_on(self, cover_id: str, moving: bool) -> None:
        """Wait for the next word of the movement, or for none."""
        if (timer := self._movement_ends.pop(cover_id, None)) is not None:
            timer.cancel()
        if moving:
            silent = SILENT_SECONDS.get(self._device_type.value) if cover_id in self._with_position else None
            self._movement_ends[cover_id] = asyncio.get_running_loop().call_later(
                SILENT_SECONDS_OTHERWISE if silent is None else silent, self._end_movement, cover_id)

    def _end_movement(self, cover_id: str) -> None:
        self._movement_ends.pop(cover_id, None)
        state = self._cover_states.get(cover_id)
        if state is not None and state["current_operation"]:
            _LOGGER.info("Cover '%s' of '%s' is not heard to move any more", cover_id, self._name)
            state["current_operation"] = 0
            self._tell_cover(cover_id)

    def _set_online(self, online: bool) -> None:
        self._stop_asking()
        if not online:
            self._offline_at = monotonic()
        if online == self._online:
            return
        self._online = online
        for cover_id, state in self._cover_states.items():
            state["available"] = self._covers_available
            if not online and state["current_operation"]:
                # Nobody tells any more when the movement ends.
                self._movement_goes_on(cover_id, False)
                state["current_operation"] = 0
                self._tell_cover(cover_id)
        self.covers_described()

    def _read_cover(self, cover_id: str, told: dict[str, Any], word: str | None, retained: bool) -> None:
        """Take what a message tells of a cover; what cannot be read tells nothing.

        A cover without a position is at one end when it says open or closed.
        A movement the broker kept may have been cut short: only a live
        message says that it goes on.
        """
        before = self._cover_states.get(cover_id)
        state = dict(before or {"position": None, "tilt": None, "current_operation": 0})
        heard = False
        for name in ("position", "tilt"):
            value = told.get(name)
            if isinstance(value, bool) or not isinstance(value, int | float) or not -math.inf < value < math.inf:
                continue
            heard = True
            state[name] = min(100, max(0, value)) / 100
            if name == "position":
                self._with_position.add(cover_id)
        if word in _OPERATIONS:
            heard = True
            state["current_operation"] = 0 if retained else _OPERATIONS[word]
            if cover_id not in self._with_position and word not in (OPENING, CLOSING, IDLE):
                state["position"] = {OPEN: 1.0, CLOSED: 0.0}.get(word)
        if not heard:
            return
        if self._online is False and not retained and monotonic() - self._offline_at > BACK_AFTER_SECONDS:
            self._set_online(True)
        state["available"] = self._covers_available
        if not state["available"]:
            state["current_operation"] = 0
        self._movement_goes_on(cover_id, bool(state["current_operation"]))
        tilted = self._tilts.get(cover_id)
        if state["tilt"] is not None and "tilt" in told:
            self._tilts[cover_id] = True
        elif "position" in told and self._device_type == RemoteDeviceType.BONEIO_BLACK:
            self._tilts[cover_id] = False  # it sends both in one message
        if state != before:
            self._cover_states[cover_id] = state
            self._tell_cover(cover_id)
        elif self._tilts.get(cover_id) != tilted:
            self.covers_described()

    def _tell_cover(self, cover_id: str) -> None:
        for callback in list(self._cover_callbacks.get(cover_id, ())):
            callback(dict(self._cover_states[cover_id]))

    async def control_output(
        self,
        output_id: str,
        action: str,
        message_bus: MessageBus | None = None,
    ) -> bool:
        """Control an output on the remote device via MQTT.
        
        Args:
            output_id: ID of the output to control
            action: Action to perform (ON, OFF, TOGGLE)
            message_bus: Message bus for sending MQTT messages
            
        Returns:
            True if command was sent successfully
        """
        if message_bus is None:
            _LOGGER.error("Cannot control remote output without message_bus")
            return False
        
        topic = self._get_output_command_topic(output_id)
        payload = action.upper()
        
        _LOGGER.debug(
            "Sending remote output command: device='%s', output='%s', action='%s', topic='%s'",
            self._name, output_id, action, topic
        )
        
        try:
            message_bus.send_message(topic=topic, payload=payload, retain=False)
            return True
        except Exception as e:
            _LOGGER.error(
                "Failed to send remote output command to '%s': %s",
                self._name, e
            )
            return False
    
    async def control_cover(
        self,
        cover_id: str,
        action: str,
        message_bus: MessageBus | None = None,
        **kwargs,
    ) -> bool:
        """Control a cover on the remote device via MQTT.
        
        Args:
            cover_id: ID of the cover to control
            action: Action to perform (OPEN, CLOSE, STOP, TOGGLE, etc.)
            message_bus: Message bus for sending MQTT messages
            **kwargs: Additional parameters (position, tilt_position)
            
        Returns:
            True if command was sent successfully. False without a connection
            to the broker: a motor must not start once that is back.
        """
        if message_bus is None:
            _LOGGER.error("Cannot control remote cover without message_bus")
            return False
        
        position = kwargs.get("position")
        tilt = kwargs.get("tilt_position")
        step = kwargs.get("tilt_step")
        if position is not None:
            topic = self._get_cover_position_topic(cover_id)
            payload = str(position)
        elif tilt is not None:
            if self._device_type == RemoteDeviceType.ESPHOME:
                topic = f"{self._topic_prefix}/cover/{cover_id}/tilt/command"
            else:
                topic = f"{self._topic_prefix}/cmd/cover/{cover_id}/tilt"
            payload = str(tilt)
        else:
            topic = self._get_cover_command_topic(cover_id)
            payload = action.upper()
            # Another Black reads the step after the action name: "TILT_STEP_OPEN 25"
            if step and payload in ("TILT_STEP_OPEN", "TILT_STEP_CLOSE"):
                payload = f"{payload} {int(step)}"
        
        _LOGGER.debug(
            "Sending remote cover command: device='%s', cover='%s', action='%s', topic='%s'",
            self._name, cover_id, action, topic
        )
        
        if message_bus.send_command(topic, payload):
            self._refusal_told = False
            return True
        # Once until one goes out again: a group sends one to each of its covers.
        _LOGGER.log(
            logging.DEBUG if self._refusal_told else logging.WARNING,
            "Covers of '%s' get no command: no connection to the MQTT broker. Not sent: %s to '%s'",
            self._name, payload, cover_id,
        )
        self._refusal_told = True
        return False
    
    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary representation.
        
        Nests outputs/covers under 'mqtt' key to match frontend
        RemoteDeviceEntity type (mqtt.outputs, mqtt.covers).
        
        Returns:
            Dictionary with device information
        """
        data = {
            "id": self._id,
            "name": self._name,
            "protocol": self._protocol.value,
            "device_type": self._device_type.value,
            "topic_prefix": self._topic_prefix,
            "mqtt": {
                "outputs": self._outputs,
                "covers": self._covers,
            },
        }
        return data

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
_OPERATIONS = {OPENING: 1, CLOSING: 2, OPEN: 0, CLOSED: 0, IDLE: 0, UNKNOWN: 0}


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
        self._online: bool | None = None
        self._offline_at = 0.0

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
        async with self._listen_lock:
            wanted = self._state_topics()
            for topic in [t for t in self._listening if t not in wanted]:
                cover_id, _ = self._listening.pop(topic)
                if cover_id is None:
                    self._online = None
                else:
                    self._cover_states.pop(cover_id, None)
                    self._with_position.discard(cover_id)
                    self._tilts.pop(cover_id, None)
                try:
                    await message_bus.unsubscribe_and_stop_listen(topic, self._on_message)
                except Exception as err:  # noqa: BLE001 - the listener is off already
                    _LOGGER.debug("Could not unsubscribe %s: %s", topic, err)
            for topic, meaning in wanted.items():
                if topic in self._listening:
                    continue
                self._listening[topic] = meaning
                try:
                    await message_bus.subscribe_and_listen(topic, self._on_message, retain_aware=True)
                except Exception as err:  # noqa: BLE001 - one topic, not all of them
                    _LOGGER.error("Could not subscribe %s of '%s': %s", topic, self._name, err)

    async def stop(self, message_bus: MessageBus) -> None:
        """Stop following every cover."""
        self._cover_callbacks.clear()
        self._cover_availability.clear()
        await self.follow_covers(message_bus)

    def register_cover_callback(self, cover_id: str, callback: Callable[[dict[str, Any]], None]) -> None:
        """``callback(state)`` on every change of the cover; ``follow_covers`` then listens for them.

        ``state`` has ``position`` and ``tilt`` (0.0-1.0, None while not
        known), ``current_operation`` (0 idle, 1 opening, 2 closing) and ``available``.
        """
        self._cover_callbacks.setdefault(cover_id, []).append(callback)

    def register_cover_availability_callback(self, cover_id: str, callback: Callable[[bool], None]) -> None:
        """``callback(available)`` now and on every change. A device not heard to be offline is available."""
        self._cover_availability.setdefault(cover_id, []).append(callback)
        callback(self._online is not False)

    def cover_tilts(self, cover_id: str) -> bool | None:
        """Whether the cover has slats, by what it sends; None while that does not tell."""
        return self._tilts.get(cover_id)

    def covers_described(self) -> None:
        """Have the followers look again at what their cover can do."""
        for callbacks in list(self._cover_availability.values()):
            for callback in list(callbacks):
                callback(self._online is not False)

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
        elif word in (ONLINE, OFFLINE):
            self._set_online(word == ONLINE)

    def _set_online(self, online: bool) -> None:
        if not online:
            self._offline_at = monotonic()
        if online == self._online:
            return
        self._online = online
        for cover_id, state in self._cover_states.items():
            state["available"] = online
            if not online and state["current_operation"]:
                # Nobody tells any more when the movement ends.
                state["current_operation"] = 0
                self._tell_cover(cover_id)
        for callbacks in list(self._cover_availability.values()):
            for callback in list(callbacks):
                callback(online)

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
            if cover_id not in self._with_position and word in (OPEN, CLOSED, UNKNOWN):
                state["position"] = {OPEN: 1.0, CLOSED: 0.0}.get(word)
        if not heard:
            return
        if self._online is False and not retained and monotonic() - self._offline_at > BACK_AFTER_SECONDS:
            self._set_online(True)
        state["available"] = self._online is not False
        if not state["available"]:
            state["current_operation"] = 0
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
            True if command was sent successfully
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
        
        try:
            message_bus.send_message(topic=topic, payload=payload, retain=False)
            return True
        except Exception as e:
            _LOGGER.error(
                "Failed to send remote cover command to '%s': %s",
                self._name, e
            )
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

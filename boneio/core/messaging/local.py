from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from boneio.core.manager import Manager

from boneio.core.messaging.basic import MessageBus
from boneio.core.messaging.dispatch import dispatch_inbound, encode_payload, topic_matches

_LOGGER = logging.getLogger(__name__)


class LocalMessageBus(MessageBus):
    """The broker's rules without a broker, where there is no MQTT.

    A published message reaches every listener whose filter matches, as text,
    as MQTT would deliver it. Only a command topic nobody listens to reaches
    the manager: this bus carries the controller's own states, which a broker
    would never send back unasked.
    """

    def __init__(self):
        """Initialize local message bus."""
        self._state = True
        self._listeners: dict[str, Callable[..., Awaitable[None]]] = {}
        self._retain_aware: set[str] = set()
        self._retain_values: dict[str, str] = {}
        self._manager: Manager | None = None
        self._running = True
        self._tasks: set[asyncio.Task] = set()

    def send_message(
        self,
        topic: str,
        payload: str | int | bytes | dict[str, Any] | None,
        retain: bool = False,
        qos: int = 0,
    ) -> None:
        """Route a message locally.

        A retained message is kept for later listeners; an empty one clears
        it, as on a broker. Delivery runs as a task, and only when something
        matches, so the stream of state updates nobody listens to schedules
        nothing.

        Args:
            topic: Message topic
            payload: Message payload, encoded as for the broker
            retain: Whether to retain the message (for future subscribers)
            qos: Quality of Service (ignored for local bus)
        """
        text = encode_payload(payload)
        if isinstance(text, bytes):
            text = text.decode()
        if retain:
            if text:
                self._retain_values[topic] = text
            else:
                self._retain_values.pop(topic, None)
        if not self._wanted(topic):
            return
        try:
            self._schedule(self.deliver(topic, text))
        except RuntimeError as e:  # no running loop
            _LOGGER.error("Cannot deliver %s on the local bus: %s", topic, e)

    def _command_topic(self, topic: str) -> bool:
        return self._manager is not None and topic_matches(topic, self._manager.config_helper.subscribe_topic)

    def _wanted(self, topic: str) -> bool:
        return any(topic_matches(topic, f) for f in self._listeners) or self._command_topic(topic)

    def _schedule(self, coro: Awaitable[Any]) -> None:
        try:
            task = asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            coro.close()  # type: ignore[attr-defined]
            raise
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def deliver(self, topic: str, payload: str, *, retained: bool = False) -> None:
        """Hand ``topic`` to the listeners; unclaimed, a command goes to the manager."""
        manager = self._manager
        await dispatch_inbound(
            topic,
            payload,
            listeners=self._listeners,
            retain_aware=self._retain_aware,
            fallback=manager.receive_message if manager is not None and self._command_topic(topic) else None,
            retained=retained,
        )

    @property
    def state(self) -> bool:
        """Get bus state."""
        return self._state

    async def start_client(self) -> None:
        """Connect once, as MQTT does when the broker answers, then stay up.

        A local bus never drops, so it never reconnects: every state is sent
        once, and a CAN slave forwards those to its master.
        """
        if self._manager and hasattr(self._manager, 'reconnect_callback'):
            await self._manager.resend_states()
            await self._manager.reconnect_callback()
        while self._running:
            await asyncio.sleep(60)

    def set_manager(self, manager: Manager) -> None:
        """Set manager."""
        self._manager = manager

    async def announce_offline(self) -> None:
        """Announce that the device is offline."""
        pass

    async def subscribe_and_listen(
        self,
        topic: str,
        callback: Callable[..., Awaitable[None]],
        *,
        retain_aware: bool = False,
    ) -> None:
        """Listen on a topic filter, replacing any callback it had.

        Like a broker, the retained values the filter matches are replayed to
        this callback alone, with ``retained=True`` if it is retain-aware.
        """
        self._listeners[topic] = callback
        if retain_aware:
            self._retain_aware.add(topic)
        else:
            self._retain_aware.discard(topic)
        for stored, text in list(self._retain_values.items()):
            if topic_matches(stored, topic):
                self._schedule(self._replay(topic, callback, stored, text))

    async def _replay(self, topic_filter: str, callback: Callable[..., Awaitable[None]], topic: str,
                      text: str) -> None:
        await dispatch_inbound(
            topic, text, listeners={topic_filter: callback}, retain_aware=self._retain_aware,
            fallback=None, retained=True,
        )

    async def unsubscribe_and_stop_listen(self, topic: str) -> None:
        """Stop listening on a topic filter and forget the value retained on it."""
        self._listeners.pop(topic, None)
        self._retain_aware.discard(topic)
        self._retain_values.pop(topic, None)

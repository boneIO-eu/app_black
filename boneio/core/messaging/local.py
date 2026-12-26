from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Hashable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from boneio.core.manager import Manager

from boneio.core.messaging.basic import MessageBus
from boneio.core.messaging.dispatch import (
    Listener,
    Listeners,
    add_listener,
    dispatch_inbound,
    encode_payload,
    remove_listener,
    topic_matches,
)

_LOGGER = logging.getLogger(__name__)


#: Pauses between attempts to start the automations, doubled each time, as the
#: MQTT client tries again when it does not succeed.
FIRST_RETRY_S = 2
LAST_RETRY_S = 60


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
        self._listeners: Listeners = {}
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
        pause = FIRST_RETRY_S
        while self._running and self._manager and hasattr(self._manager, 'reconnect_callback'):
            try:
                await self._manager.resend_states()
                await self._manager.reconnect_callback()
                break
            except Exception:
                # One of a few tasks the application ends with; the outputs are not to.
                _LOGGER.exception("Starting automations on the local bus failed, trying again in %s s", pause)
            await asyncio.sleep(pause)
            pause = min(pause * 2, LAST_RETRY_S)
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
        owner: Hashable | None = None,
    ) -> None:
        """Listen on a topic filter beside any listeners it has.

        Like a broker, the retained values the filter matches are replayed to
        a listener new on it, and to it alone, with ``retained=True`` if it is
        retain-aware. One registering again gets no replay.
        """
        if not add_listener(self._listeners, topic, callback, owner, retain_aware):
            return
        listener = Listener(callback, retain_aware)
        for stored, text in list(self._retain_values.items()):
            if topic_matches(stored, topic):
                self._schedule(self._replay(topic, listener, stored, text))

    async def _replay(self, topic_filter: str, listener: Listener, topic: str, text: str) -> None:
        await dispatch_inbound(
            topic, text, listeners={topic_filter: {None: listener}}, fallback=None, retained=True,
        )

    async def unsubscribe_and_stop_listen(self, topic: str, owner: Hashable) -> None:
        """Stop ``owner``'s listener; with the filter's last, forget the value retained on it."""
        if remove_listener(self._listeners, topic, owner):
            self._retain_values.pop(topic, None)

"""Composite Message Bus for handling multiple protocols simultaneously."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Hashable
from typing import TYPE_CHECKING, Any

from boneio.core.messaging.basic import MessageBus

if TYPE_CHECKING:
    from boneio.core.manager import Manager
    from boneio.core.messaging.mqtt import MQTTClient
    from boneio.integration.homeassistant import HomeAssistantDiscoveryMessage

_LOGGER = logging.getLogger(__name__)


class CompositeMessageBus(MessageBus):
    """Message bus that delegates to multiple underlying message buses."""

    def __init__(self) -> None:
        """Initialize composite bus with an empty list of message buses."""
        self._buses: list[MessageBus] = []

    def add_bus(self, bus: MessageBus) -> None:
        """Add a new bus to the composite."""
        self._buses.append(bus)

    @property
    def buses(self) -> list[MessageBus]:
        """The buses this one delegates to.

        A copy: adding one goes through :meth:`add_bus`.
        """
        return list(self._buses)

    @property
    def mqtt(self) -> MQTTClient | None:
        """The MQTT bus, if one is part of this composite."""
        try:
            from boneio.core.messaging.mqtt import MQTTClient
        except ImportError:  # no MQTT client library, so no MQTT bus either
            return None
        return next((bus for bus in self._buses if isinstance(bus, MQTTClient)), None)

    def send_message(
        self,
        topic: str,
        payload: str | int | bytes | dict[str, Any] | HomeAssistantDiscoveryMessage | None,
        retain: bool = False,
        qos: int = 0,
    ) -> None:
        """Send a message to all buses."""
        for bus in self._buses:
            try:
                bus.send_message(topic, payload, retain, qos)
            except Exception as e:
                _LOGGER.error("Error sending message on bus %s: %s", type(bus).__name__, e)

    @property
    def state(self) -> bool:
        """Get bus state. Returns True if at least one bus is connected."""
        if not self._buses:
            return False
        return any(bus.state for bus in self._buses)

    @property
    def broker_connected(self) -> bool | None:
        """Of the MQTT bus: another bus being up says nothing about it."""
        known = [connected for bus in self._buses if (connected := bus.broker_connected) is not None]
        return any(known) if known else None

    def send_command(self, topic: str, payload: str) -> bool:
        """Through the buses that take it."""
        return any([bus.send_command(topic, payload) for bus in self._buses])

    async def start_client(self) -> None:
        """Start all message bus clients."""
        if not self._buses:
            return

        tasks = []
        for bus in self._buses:
            tasks.append(asyncio.create_task(bus.start_client()))

        if tasks:
            await asyncio.gather(*tasks)

    def set_manager(self, manager: Manager) -> None:
        """Set manager on all buses."""
        for bus in self._buses:
            bus.set_manager(manager)

    async def announce_offline(self) -> None:
        """Announce offline on all buses."""
        tasks = []
        for bus in self._buses:
            tasks.append(asyncio.create_task(bus.announce_offline()))

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def subscribe_and_listen(
        self,
        topic: str,
        callback: Callable[..., Awaitable[None]],
        *,
        retain_aware: bool = False,
        owner: Hashable | None = None,
    ) -> None:
        """Subscribe to a topic and listen for messages on all buses."""
        for bus in self._buses:
            await bus.subscribe_and_listen(topic, callback, retain_aware=retain_aware, owner=owner)

    async def unsubscribe_and_stop_listen(self, topic: str, owner: Hashable) -> None:
        """Stop ``owner``'s listener on all buses."""
        for bus in self._buses:
            await bus.unsubscribe_and_stop_listen(topic, owner)

    async def deliver(self, topic: str, payload: str, *, retained: bool = False) -> None:
        """Deliver on every bus.

        Each listener gets the message once: the MQTT bus and the local bus
        are never in one composite (the local bus stands in where there is no
        MQTT), and the other buses deliver nothing.
        """
        for bus in self._buses:
            await bus.deliver(topic, payload, retained=retained)

    async def wait_until_subscribed(self) -> None:
        """Wait for every bus: one being up says nothing about another."""
        await asyncio.gather(*(bus.wait_until_subscribed() for bus in self._buses))

    async def wait_until_caught_up(self) -> None:
        """Wait for every bus."""
        await asyncio.gather(*(bus.wait_until_caught_up() for bus in self._buses))

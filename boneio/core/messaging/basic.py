"""Message bus abstraction for BoneIO."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Hashable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from boneio.core.manager import Manager
    from boneio.integration.homeassistant import HomeAssistantDiscoveryMessage

_LOGGER = logging.getLogger(__name__)

class MessageBus(ABC):
    """Base class for message handling."""
    
    @abstractmethod
    def send_message(
        self,
        topic: str,
        payload: str | int | dict[str, Any] | HomeAssistantDiscoveryMessage | None,
        retain: bool = False,
        qos: int = 0,
    ) -> None:
        """Send a message.
        
        Args:
            topic: MQTT topic
            payload: Message payload
            retain: Whether to retain the message
            qos: Quality of Service level (0, 1, or 2)
        """
        pass

    @property
    @abstractmethod
    def state(self) -> bool:
        """Get bus state."""
        pass
        
    @property
    def broker_connected(self) -> bool | None:
        """Whether the MQTT broker is reached now; None on a bus that has none."""
        return None

    def send_command(self, topic: str, payload: str) -> bool:
        """Send something that starts a motor: now, or not at all.

        Returns:
            False when it was not taken, as without a connection to a broker.
        """
        return False

    @abstractmethod
    async def start_client(self) -> None:
        """Start the message bus client."""
        pass

    @abstractmethod
    def set_manager(self, manager: Manager) -> None:
        """Set manager."""
        pass

    @abstractmethod
    async def announce_offline(self) -> None:
        """Announce that the device is offline."""
        pass

    @abstractmethod
    async def subscribe_and_listen(
        self,
        topic: str,
        callback: Callable[..., Awaitable[None]],
        *,
        retain_aware: bool = False,
        owner: Hashable | None = None,
    ) -> None:
        """Subscribe to a topic and listen for messages.

        A filter holds any number of listeners, each known by its owner; each
        gets every message the filter matches. The same owner registering
        again on the same filter replaces its listener, so it never gets a
        message twice.

        Args:
            topic: Topic to subscribe to.
            callback: Called as ``callback(topic, payload)``.
            retain_aware: Also pass ``retained=`` — True when the broker is
                replaying a stored message on subscribe rather than forwarding
                a live one. Buses without retained messages always pass False.
            owner: Who the listener is; the callback itself when omitted. Name
                one when the callback is built anew for each registration.
        """
        pass

    @abstractmethod
    async def unsubscribe_and_stop_listen(self, topic: str, owner: Hashable) -> None:
        """Stop ``owner``'s listener on a topic; the broker is unsubscribed
        only when it was the topic's last.

        Args:
            topic: The filter it registered on.
            owner: What it registered as: its ``owner``, else its callback.
        """
        pass

    async def wait_until_subscribed(self) -> None:
        """Return once the broker holds this bus's subscriptions.

        Until then a retained message cannot have arrived yet, so its absence
        means nothing. Buses without a broker return at once.
        """

    async def wait_until_caught_up(self) -> None:
        """Return once everything the broker had sent by now was handled.

        Raises when the broker cannot be asked, or was lost meanwhile. Buses
        without a broker return at once.
        """

    async def deliver(self, topic: str, payload: str, *, retained: bool = False) -> None:
        """Hand an incoming message to this bus's listeners by the broker's rules.

        Buses that route nothing inbound through listeners do nothing.
        """

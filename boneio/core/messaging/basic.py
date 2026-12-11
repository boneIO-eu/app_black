"""Message bus abstraction for BoneIO."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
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
    ) -> None:
        """Subscribe to a topic and listen for messages.

        Args:
            topic: Topic to subscribe to.
            callback: Called as ``callback(topic, payload)``.
            retain_aware: Also pass ``retained=`` — True when the broker is
                replaying a stored message on subscribe rather than forwarding
                a live one. Buses without retained messages always pass False.
        """
        pass

    @abstractmethod
    async def unsubscribe_and_stop_listen(self, topic: str) -> None:
        """Unsubscribe from a topic and stop listening."""
        pass

    async def wait_until_subscribed(self) -> None:
        """Return once the broker holds this bus's subscriptions.

        Until then a retained message cannot have arrived yet, so its absence
        means nothing. Buses without a broker return at once.
        """

    async def deliver(self, topic: str, payload: str, *, retained: bool = False) -> None:
        """Hand an incoming message to this bus's listeners by the broker's rules.

        Buses that route nothing inbound through listeners do nothing.
        """

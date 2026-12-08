from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from boneio.core.manager import Manager
    
from boneio.core.messaging.basic import MessageBus

_LOGGER = logging.getLogger(__name__)

class LocalMessageBus(MessageBus):
    """Local message bus that doesn't use MQTT."""
    
    def __init__(self):
        """Initialize local message bus."""
        self._state = True
        self._subscribers: dict[str, set[Callable]] = {}
        self._retain_values: dict[str, str | int | dict[str, str | float | int]] = {}
        self._manager: Manager | None = None
        self._running = True
    
    def send_message(
        self,
        topic: str,
        payload: str | int | dict[str, Any] | None,
        retain: bool = False,
        qos: int = 0,
    ) -> None:
        """Route message locally.
        
        Args:
            topic: Message topic
            payload: Message payload
            retain: Whether to retain the message (for future subscribers)
            qos: Quality of Service (ignored for local bus)
        """
        if retain and payload is not None:
            self._retain_values[topic] = payload
            
        if topic in self._subscribers:
            for callback in self._subscribers[topic]:
                try:
                    # Schedule callback asynchronously
                    asyncio.create_task(callback(topic, payload))
                except Exception as e:
                    _LOGGER.error("Error in local message callback: %s", e)
    
    async def subscribe(self, topic: str, callback: Callable) -> None:
        """Subscribe to a topic."""
        if topic not in self._subscribers:
            self._subscribers[topic] = set()
        self._subscribers[topic].add(callback)
        
        # Send retained value if exists
        if topic in self._retain_values:
            asyncio.create_task(callback(topic, self._retain_values[topic]))
    
    @property
    def state(self) -> bool:
        """Get bus state."""
        return self._state
        
    async def start_client(self) -> None:
        """Connect once, as MQTT does when the broker answers, then stay up.

        A local bus never drops, so it never reconnects: the callback resends
        every state, and a CAN slave forwards those to its master.
        """
        if self._manager and hasattr(self._manager, 'reconnect_callback'):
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
        callback: Callable[..., Any],
        *,
        retain_aware: bool = False,
    ) -> None:
        """Subscribe to a topic and listen for messages.

        ``retain_aware`` is accepted for the interface and ignored: the callback
        is called with two arguments, so ``retained`` keeps its default.
        """
        await self.subscribe(topic, callback)

    async def unsubscribe_and_stop_listen(self, topic: str) -> None:
        """Unsubscribe from a topic and stop listening."""
        if topic in self._subscribers:
            del self._subscribers[topic]
        if topic in self._retain_values:
            del self._retain_values[topic]

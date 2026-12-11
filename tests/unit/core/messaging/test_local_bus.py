"""The local message bus, used where there is no MQTT (a CAN slave without its own network)."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

from boneio.core.messaging import local
from boneio.core.messaging.local import LocalMessageBus


async def test_the_local_bus_connects_once_and_does_not_resend_every_minute(monkeypatch):
    real_sleep = asyncio.sleep
    monkeypatch.setattr(local.asyncio, "sleep", lambda _seconds: real_sleep(0))
    manager = MagicMock()
    manager.reconnect_callback = AsyncMock()
    manager.resend_states = AsyncMock()
    bus = LocalMessageBus()
    bus.set_manager(manager)

    task = asyncio.create_task(bus.start_client())
    for _ in range(20):  # twenty "minutes"
        await real_sleep(0)
    bus._running = False
    await asyncio.wait_for(task, 1)

    manager.resend_states.assert_awaited_once()
    manager.reconnect_callback.assert_awaited_once()

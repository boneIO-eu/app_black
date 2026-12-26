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


async def test_automations_that_fail_to_start_are_tried_again(monkeypatch):
    """Without a broker nothing reconnects, so nobody else would start them."""
    real_sleep, pauses = asyncio.sleep, []

    async def sleep(seconds):
        pauses.append(seconds)
        await real_sleep(0)

    monkeypatch.setattr(local.asyncio, "sleep", sleep)
    manager = MagicMock()
    manager.resend_states = AsyncMock()
    manager.reconnect_callback = AsyncMock(side_effect=[OSError("no bus"), OSError("no bus"), None])
    bus = LocalMessageBus()
    bus.set_manager(manager)
    task = asyncio.create_task(bus.start_client())
    for _ in range(20):
        await real_sleep(0)
    bus._running = False
    await asyncio.wait_for(task, 1)

    assert manager.reconnect_callback.await_count == 3
    assert pauses[:3] == [2, 4, 60]  # the last one is the bus staying up

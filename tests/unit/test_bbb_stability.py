"""Regression cases for degraded operation on the controller."""

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from boneio.core.manager.usage_history import UsageHistory
from boneio.core.messaging.queue import UniqueQueue
from boneio.hardware.can.client import CANopenClient
from boneio.models.events import InputEvent, OutputEvent
from boneio.models.mqtt import MQTTMessageSend
from boneio.webui.websocket_manager import WebSocketManager


async def test_backlog_keeps_latest_state_and_each_click():
    queue = UniqueQueue()
    queue.set_connected(True)
    for i in range(10000):
        queue.put_nowait(MQTTMessageSend("out", str(i), retain=True))
    for payload in ("press", "release"):
        queue.put_nowait(MQTTMessageSend("input", payload))
    queue.set_connected(False)
    queue.put_nowait(MQTTMessageSend("out", "now", retain=True))
    assert queue.qsize() == 3
    for expected in ("press", "release", "now"):
        assert queue.get_nowait().payload == expected
        queue.task_done()
    await asyncio.wait_for(queue.join(), 0.1)


def test_backlog_hard_limit(caplog):
    queue = UniqueQueue(maxsize=3)
    for i in range(10):
        queue.put_nowait(MQTTMessageSend(str(i), "press"))
    assert queue.qsize() == 3
    assert queue.dropped == 7
    assert caplog.text.count("MQTT backlog full") == 1


@pytest.mark.parametrize("data", ["[]", '{"days":null}', '{"days":{"2026-01-01":{"output:a":{"on":{"x":2}}}}}'])
def test_invalid_history_is_preserved_and_does_not_prevent_start(tmp_path, data):
    path = tmp_path / "usage_history.json"
    path.write_text(data)
    history = UsageHistory(MagicMock(), path)
    history.configure(None)
    assert history.summary()["entities"] == []
    assert path.with_suffix(".invalid").read_text() == data
    history.configure({"enabled": False})
    assert not path.with_suffix(".invalid").exists()


async def test_heartbeat_does_not_throttle_sends(caplog):
    client = CANopenClient()
    client._running = True
    client._network = MagicMock()
    client._network.send_message.side_effect = OSError("down")
    caplog.set_level(logging.INFO)
    for _ in range(60):
        assert not await client.send_heartbeat()
    client._heartbeat_report_at = 0
    assert not await client.send_heartbeat()
    assert client._network.send_message.call_count == 61
    assert caplog.text.count("Failed to send heartbeat") == 2
    client._network.send_message.side_effect = None
    assert await client.send_heartbeat()
    assert "resumed after 61" in caplog.text


async def test_failed_initial_state_cleans_up(monkeypatch):
    from boneio.webui import app as module

    manager = WebSocketManager()
    monkeypatch.setattr(module.app.state, "websocket_manager", manager, raising=False)
    monkeypatch.setattr(module, "send_initial_states", AsyncMock(return_value=False))
    await module.websocket_endpoint(AsyncMock(), MagicMock())
    assert not manager.active_connections


async def test_slow_websocket_cannot_hold_up_state_dispatch():
    manager = WebSocketManager()
    slow, fast = AsyncMock(), AsyncMock()
    gate = asyncio.Event()

    async def blocked(payload):
        await gate.wait()

    slow.send_json.side_effect = blocked
    manager.active_connections = [slow, fast]
    async with asyncio.timeout(0.5):
        for _ in range(2):
            await manager.broadcast_state(InputEvent.model_construct(entity_id="in1"))
            await manager.broadcast_state(OutputEvent.model_construct(entity_id="out1"))
        await asyncio.sleep(0)
        assert fast.send_json.await_count == 3
        assert slow.send_json.await_count == 1
        gate.set()
        await asyncio.gather(*manager._senders.values())
    assert not manager._pending and not manager._senders


async def test_overflow_closes_only_the_behind_client(monkeypatch):
    monkeypatch.setattr("boneio.webui.websocket_manager.MAX_PENDING_STATES", 2)
    manager = WebSocketManager()
    slow, fast = AsyncMock(), AsyncMock()
    gate = asyncio.Event()

    async def blocked(payload):
        await gate.wait()

    slow.send_json.side_effect = blocked
    manager.active_connections = [slow, fast]
    for _ in range(4):
        await manager.broadcast_state(InputEvent.model_construct(entity_id="in1"))
        await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(*manager._senders.values())
    assert manager.active_connections == [fast]
    assert fast.send_json.await_count == 4


async def test_offline_commands_do_not_build_up():
    queue = UniqueQueue()
    for payload in ("ON", "OFF", "ON"):
        queue.put_nowait(MQTTMessageSend("cmd/relay", payload))
    queue.set_connected(True)
    assert queue.qsize() == 1
    assert queue.get_nowait().payload == "ON"
    queue.task_done()
    await asyncio.wait_for(queue.join(), 0.1)


def test_online_backlog_compacts_on_disconnect_before_threshold():
    queue = UniqueQueue()
    queue.set_connected(True)
    for payload in ("ON", "OFF"):
        queue.put_nowait(MQTTMessageSend("out", payload, retain=True))
    assert queue.qsize() == 2
    queue.set_connected(False)
    assert queue.qsize() == 1
    assert queue.get_nowait().payload == "OFF"

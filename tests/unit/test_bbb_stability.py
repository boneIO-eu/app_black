"""Regression cases for degraded operation on the controller."""

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from boneio.core.manager.remote import RemoteDeviceManager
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


async def test_mixed_devices_before_web(monkeypatch):
    devices = RemoteDeviceManager(MagicMock(), [
        {"id": "main", "protocol": "can", "can": {"serial": "aabb0001"}},
        {"id": "peer", "protocol": "mqtt"},
        {"id": "led", "protocol": "wled"},
    ])
    monkeypatch.setattr(devices, "_listen_for_zigbee2mqtt_bridges", AsyncMock())
    assert await devices.start_light_devices() == {"main", "peer"}
    assert devices.get_device("main") and devices.get_device("peer")
    assert not devices.get_device("led")
    configure = AsyncMock()
    monkeypatch.setattr(devices, "_configure_devices", configure)
    monkeypatch.setattr(devices, "_warm_backends", AsyncMock())
    await devices.initialize(light_started=True)
    configure.assert_awaited_once_with([{"id": "led", "protocol": "wled"}])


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


async def test_mixed_registration_subscribes_once():
    from boneio.core.manager.manager import Manager

    manager = MagicMock()
    manager.inputs.register_startup_inputs = AsyncMock()
    manager.inputs._remote_registrar.start = AsyncMock()
    manager.canopen.sync_module_modes = AsyncMock()
    manager.remote_devices.follow_covers = manager._follow_output_topics = AsyncMock()
    early = {"device_id": "peer", "remote_source": "mqtt"}
    late = {"device_id": "esp", "remote_source": "esphome_api"}
    manager._config_helper.get_config.return_value = {"remote_inputs": [early, late]}
    await Manager.register_remote_inputs(manager, early_ids={"peer"})
    await Manager.register_remote_inputs(manager, early_ids={"peer"}, remaining=True)
    manager.inputs.register_startup_inputs.assert_awaited_once_with(manager.remote_devices, [early], [])
    manager.inputs.register_remote_inputs.assert_called_once_with(manager.remote_devices, [late], [])
    manager.inputs._remote_registrar.start.assert_awaited_once()
    manager.canopen.sync_module_modes.assert_awaited_once()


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


async def test_remote_input_startup_yields_between_whole_registrations(monkeypatch):
    from types import SimpleNamespace
    from boneio.core.manager import inputs
    from boneio.core.manager.remote_input_registrar import RemoteInputRegistrar

    registrar = RemoteInputRegistrar(MagicMock())
    manager = SimpleNamespace(_remote_registrar=registrar, _inputs={})
    registrar._previous["old"] = MagicMock()
    ticks = iter([0.0, 0.016, 0.017, 0.018])
    monkeypatch.setattr(inputs, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    seen = []

    def register(registry, devices, entry):
        assert "old" in registrar._previous
        registry[entry["id"]] = entry
        return True

    monkeypatch.setattr(registrar, "_register_single", register)
    asyncio.get_running_loop().call_soon(lambda: seen.extend(manager._inputs))
    await inputs.InputManager.register_startup_inputs(manager, object(), [{"id": "a"}, {"id": "b"}])
    assert seen == ["a"]
    assert list(manager._inputs) == ["a", "b"]
    assert registrar._previous == {}


async def test_discovery_skips_entities_replaced_between_batches(monkeypatch):
    from types import SimpleNamespace
    from boneio.core.manager import inputs, outputs

    for module, manager, announce, registry in (
        (inputs, inputs.InputManager, "_announce_input", "_inputs"),
        (outputs, outputs.OutputManager, "_announce_output", "_outputs"),
    ):
        ticks = iter([0.0, 0.001, 0.020, 0.025])
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
        seen = []
        entities = {"one": object(), "two": object()}
        obj = SimpleNamespace(_configured_output_groups={})
        setattr(obj, registry, entities)
        if module is inputs:
            obj._announce_input = lambda key, entity: seen.append(key)
        else:
            monkeypatch.setattr(module, announce, lambda owner, key, entity: seen.append(key))
        asyncio.get_running_loop().call_soon(entities.pop, "two")
        await manager.send_ha_autodiscovery(obj)
        assert seen == ["one"]

"""Regression cases for degraded operation on the controller."""

import asyncio
from unittest.mock import MagicMock

import pytest

from boneio.core.manager.usage_history import UsageHistory
from boneio.core.messaging.queue import UniqueQueue
from boneio.models.mqtt import MQTTMessageSend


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

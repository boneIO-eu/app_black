"""A remote Black's cover over MQTT gets the tilt step and the tilt position, not only the action name."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

mock_gpiod = MagicMock()
sys.modules.setdefault("gpiod", mock_gpiod)
sys.modules.setdefault("gpiod.line", mock_gpiod.line)

from boneio.core.manager.manager import Manager  # noqa: E402
from boneio.core.remote.mqtt import MQTTRemoteDevice  # noqa: E402


@pytest.mark.parametrize(("action", "kwargs", "topic", "payload"), [
    ("TILT_STEP_OPEN", {"tilt_step": 25}, "set", "TILT_STEP_OPEN 25"),
    ("TILT_STEP_CLOSE", {}, "set", "TILT_STEP_CLOSE"),
    ("TILT", {"tilt_position": 40}, "tilt", "40"),
    ("SET_POSITION", {"position": 70}, "pos", "70"),
])
async def test_sender(action, kwargs, topic, payload):
    bus = MagicMock()
    device = MQTTRemoteDevice(id="blk1", name="Dev")
    assert await device.control_cover("blind", action, message_bus=bus, **kwargs)
    bus.send_message.assert_called_once_with(topic=f"boneio/blk1/cmd/cover/blind/{topic}", payload=payload, retain=False)


@pytest.mark.parametrize(("message", "method", "args"), [
    ("TILT_STEP_OPEN 25", "tilt_step_open", (25,)),
    ("TILT_STEP_CLOSE 500", "tilt_step_close", (100,)),
    ("TILT_STEP_CLOSE", "tilt_step_close", ()),
    ("OPEN", "open", ()),
])
async def test_receiver(message, method, args):
    cover = MagicMock()
    setattr(cover, method, AsyncMock())
    manager = Manager.__new__(Manager)
    manager.covers = MagicMock()
    manager.covers.get_controllable.return_value = cover
    manager._config_helper = SimpleNamespace(
        ha_discovery_prefix="ha", receive_boneio_autodiscovery=False, cmd_topic_prefix="boneio/cmd/"
    )
    await manager.receive_message("boneio/cmd/cover/blind/set", message)
    getattr(cover, method).assert_awaited_once_with(*args)

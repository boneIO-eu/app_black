"""A cover's relay is moved only by its cover, never by a direct output command.

Switching the open and the close relay of one cover on at once powers both
motor windings; the cover's own timing and interlock are what prevent that.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

sys.modules.setdefault("gpiod", MagicMock())
sys.modules.setdefault("gpiod.line", MagicMock())

import pytest

from boneio.core.config.config_helper import ConfigHelper
from boneio.core.manager.manager import Manager
from boneio.webui.routes import outputs as output_routes


def _output(output_type: str) -> SimpleNamespace:
    return SimpleNamespace(
        output_type=output_type,
        is_remote=True,
        check_interlock=lambda: True,
        async_turn_on=AsyncMock(),
        async_turn_off=AsyncMock(),
        async_toggle=AsyncMock(),
        async_set_brightness=AsyncMock(),
    )


async def _send(output: SimpleNamespace, command: str, message: str) -> None:
    config_helper = ConfigHelper(name="black", serial_override="blk0001")
    fake = SimpleNamespace(
        _config_helper=config_helper,
        remote_devices=SimpleNamespace(is_discovery_topic=lambda _topic: False),
        outputs=SimpleNamespace(get_output=lambda _id: output),
    )
    await Manager.receive_message(fake, f"{config_helper.cmd_topic_prefix}output/out1/{command}", message)


@pytest.mark.parametrize("output_type", ["cover", "none"])
async def test_mqtt_set_does_not_switch_a_cover_relay(output_type):
    output = _output(output_type)
    await _send(output, "set", "ON")
    await _send(output, "set", "TOGGLE")
    output.async_turn_on.assert_not_awaited()
    output.async_toggle.assert_not_awaited()


@pytest.mark.parametrize("output_type", ["cover", "none"])
async def test_mqtt_brightness_does_not_switch_a_cover_relay(output_type):
    output = _output(output_type)
    await _send(output, "set_brightness", "128")
    output.async_set_brightness.assert_not_awaited()


async def test_mqtt_set_still_switches_a_plain_output():
    output = _output("switch")
    await _send(output, "set", "ON")
    output.async_turn_on.assert_awaited_once()


async def test_mqtt_brightness_still_reaches_a_light():
    output = _output("light")
    await _send(output, "set_brightness", "128")
    output.async_set_brightness.assert_awaited_once_with(128)


@pytest.mark.parametrize("output_type", ["cover", "none"])
async def test_http_turn_on_does_not_switch_a_cover_relay(output_type):
    output = _output(output_type)
    manager = SimpleNamespace(outputs=SimpleNamespace(get_output=lambda _id: output))
    assert await output_routes.turn_on_output("out1", manager) == {"status": "not_allowed"}
    output.async_turn_on.assert_not_awaited()


async def test_http_turn_on_still_switches_a_plain_output():
    output = _output("switch")
    manager = SimpleNamespace(outputs=SimpleNamespace(get_output=lambda _id: output))
    assert await output_routes.turn_on_output("out1", manager) == {"status": "ok"}
    output.async_turn_on.assert_awaited_once()


async def test_a_message_for_a_listener_just_gone_is_no_error(caplog):
    """A reload lets go of a topic; what the broker had already sent on it still arrives."""
    fake = SimpleNamespace(
        _config_helper=ConfigHelper(name="black", serial_override="blk0001"),
        remote_devices=SimpleNamespace(is_discovery_topic=lambda _topic: False),
    )
    with caplog.at_level("INFO"):
        await Manager.receive_message(fake, "n64/c4/in2", "1")
    assert not [r for r in caplog.records if r.name == "boneio.core.manager.manager"]

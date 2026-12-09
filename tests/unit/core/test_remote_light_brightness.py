"""A dimmable light on a remote device reaches Home Assistant with a slider.

It was announced as a plain on/off light, and a brightness command from HA
called a setter remote outputs do not have.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

sys.modules.setdefault("gpiod", MagicMock())
sys.modules.setdefault("gpiod.line", MagicMock())

import pytest

from boneio.components.output.remote import RemoteOutputBase
from boneio.core.config.config_helper import ConfigHelper
from boneio.core.manager.manager import Manager, _remote_light_dims
from boneio.core.manager.outputs import OutputManager

CONFIG = {
    "remote_devices": [
        {"id": "led_strip", "protocol": "wled", "wled": {"host": "10.0.0.5"}},
        {
            "id": "dimmer",
            "protocol": "esphome_api",
            "esphome_api": {
                "host": "10.0.0.6",
                "lights": [
                    {"id": "kuchnia", "supports_brightness": True},
                    {"id": "przekaznik", "supports_brightness": False},
                ],
            },
        },
    ]
}


@pytest.mark.parametrize(
    ("device_id", "output_id", "dims"),
    [
        ("led_strip", "main", True),
        ("dimmer", "kuchnia", True),
        ("dimmer", "przekaznik", False),
        ("dimmer", "nieznane", False),
        ("brak", "kuchnia", False),
    ],
)
def test_dimmability_comes_from_the_config(device_id, output_id, dims):
    # The config, because the devices themselves are only set up later.
    assert _remote_light_dims(CONFIG, device_id, output_id) is dims


def _light(supports_brightness: bool) -> RemoteOutputBase:
    return RemoteOutputBase(
        id="dimmer_kuchnia",
        name="Kuchnia",
        device_id="dimmer",
        output_id="kuchnia",
        remote_source="esphome_api",
        event_bus=MagicMock(),
        output_type="light",
        show_in_ha=True,
        supports_brightness=supports_brightness,
    )


async def _announced(output: RemoteOutputBase) -> dict:
    fake = SimpleNamespace(
        _outputs={output.id: output},
        _configured_output_groups={},
        _manager=SimpleNamespace(_config_helper=ConfigHelper(name="black", serial_override="blk0001")),
        _publish_discovery=MagicMock(),
    )
    await OutputManager.send_ha_autodiscovery(fake)
    return fake._publish_discovery.call_args.kwargs["payload"]


async def test_a_dimmable_remote_light_gets_a_brightness_slider():
    payload = await _announced(_light(supports_brightness=True))

    assert payload["brightness_command_topic"].endswith("/cmd/output/dimmer_kuchnia/set_brightness")
    assert payload["brightness_scale"] == 255


async def test_an_on_off_remote_light_stays_on_off():
    payload = await _announced(_light(supports_brightness=False))

    assert "brightness_command_topic" not in payload


async def test_brightness_from_home_assistant_goes_to_the_device():
    config_helper = ConfigHelper(name="black", serial_override="blk0001")
    light = SimpleNamespace(
        output_type="light",
        is_remote=True,
        check_interlock=lambda: True,
        async_set_brightness=AsyncMock(),
    )
    fake = SimpleNamespace(
        _config_helper=config_helper,
        remote_devices=SimpleNamespace(is_discovery_topic=lambda _topic: False),
        outputs=SimpleNamespace(get_output=lambda _id: light),
    )

    await Manager.receive_message(
        fake, f"{config_helper.cmd_topic_prefix}output/dimmer_kuchnia/set_brightness", "128"
    )

    light.async_set_brightness.assert_awaited_once_with(128)

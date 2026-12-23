"""With ``mqtt.send_boneio_autodiscovery`` off, other controllers are told nothing: at start or on a reload."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from boneio.core.config.config_helper import ConfigHelper
from boneio.core.discovery import BlackDiscoveryPublisher
from boneio.core.manager.manager import Manager

SECTIONS = ["output", "cover", "event", "virtual_energy_sensor", "modbus_devices", "irrigation"]


@pytest.mark.parametrize("announce", [True, False])
async def test_what_a_reload_and_a_start_announce(announce):
    helper = ConfigHelper(name="black", serial_override="blk0001", send_boneio_autodiscovery=announce)
    manager = SimpleNamespace(_config_helper=helper)
    bus = MagicMock()
    publisher = manager._discovery_publisher = BlackDiscoveryPublisher(manager, bus)

    def announced() -> list[str]:
        topics = [c.kwargs["topic"].rsplit("/", 1)[1] for c in bus.send_message.call_args_list]
        bus.reset_mock()
        return topics

    await Manager._publish_discovery_for_sections(manager, SECTIONS)
    assert announced() == (["outputs", "covers", "inputs", "sensors", "modbus", "irrigation"] if announce else [])

    await publisher.publish_discovery()
    assert announced() == (
        ["device", "outputs", "covers", "inputs", "sensors", "modbus", "irrigation"] if announce else []
    )

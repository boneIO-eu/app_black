"""A Zigbee2MQTT bridge's base topic: not one the controller publishes under, not taken twice."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from boneio.webui.routes import config_core


def _bridge(device_id, base):
    return {"id": device_id, "name": device_id, "protocol": "zigbee2mqtt", "device_type": "zigbee2mqtt",
            "zigbee2mqtt": {"base_topic": base}}


@pytest.fixture
def controller(monkeypatch):
    helper = SimpleNamespace(topic_prefix="boneio/blk000001", ha_discovery_prefix="ha")
    monkeypatch.setattr(config_core, "_get_app_state", lambda: SimpleNamespace(manager=SimpleNamespace(config_helper=helper)))
    return helper


async def test_a_bridge_under_the_configured_discovery_prefix_is_refused(controller):
    errors = await config_core._section_errors("remote_devices", [_bridge("zb", "ha/zigbee")])
    assert any("ha" in e and "zb" in e for e in errors)


async def test_two_bridges_on_one_base_topic_are_refused(controller):
    errors = await config_core._section_errors("remote_devices", [_bridge("a", "zigbee2mqtt"), _bridge("b", "zigbee2mqtt")])
    assert any("'b'" in e and "zigbee2mqtt" in e for e in errors)


async def test_bridges_on_their_own_topics_save(controller):
    assert await config_core._section_errors("remote_devices", [_bridge("a", "zigbee2mqtt"), _bridge("b", "garage")]) == []

"""Removing or resending discovery is broker maintenance: it reaches the MQTT bus only."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from boneio.core.config import ConfigHelper
from boneio.core.messaging import CompositeMessageBus, MessageBus
from boneio.core.messaging.mqtt import MQTTClient
from boneio.webui.routes import config_discovery

TOPIC = "homeassistant/switch/blk0001/out1/config"


def _manager(*buses: MessageBus, publish_own: bool = True) -> SimpleNamespace:
    composite = CompositeMessageBus()
    for bus in buses:
        composite.add_bus(bus)
    config_helper = ConfigHelper(name="black", serial_override="blk0001", publish_own=publish_own)
    config_helper.add_autodiscovery_msg("switch", TOPIC, {"name": "Out 1"})
    return SimpleNamespace(
        config_helper=config_helper,
        message_bus=composite,
        send_message=composite.send_message,
        republish_all_entity_states=AsyncMock(),
    )


async def test_remove_and_resend_reach_the_mqtt_bus_only(monkeypatch):
    mqtt = MagicMock(spec=MQTTClient)
    other = MagicMock(spec=MessageBus)
    manager = _manager(mqtt, other)
    monkeypatch.setattr(config_discovery, "_get_app_state", lambda: SimpleNamespace(manager=manager))

    await config_discovery.resend_ha_discovery()
    await config_discovery.remove_ha_discovery()

    mqtt.send_message.assert_any_call(topic=TOPIC, payload=None, retain=True)
    other.send_message.assert_not_called()


@pytest.mark.parametrize("route", ["resend_ha_discovery", "remove_ha_discovery"])
async def test_without_mqtt_the_routes_refuse(monkeypatch, route):
    other = MagicMock(spec=MessageBus)
    manager = _manager(other)
    monkeypatch.setattr(config_discovery, "_get_app_state", lambda: SimpleNamespace(manager=manager))

    with pytest.raises(HTTPException) as err:
        await getattr(config_discovery, route)()

    assert err.value.status_code == 400
    other.send_message.assert_not_called()


async def test_with_publishing_off_a_resend_says_why_it_does_nothing(monkeypatch):
    mqtt = MagicMock(spec=MQTTClient)
    manager = _manager(mqtt, publish_own=False)
    monkeypatch.setattr(config_discovery, "_get_app_state", lambda: SimpleNamespace(manager=manager))

    with pytest.raises(HTTPException) as err:
        await config_discovery.resend_ha_discovery()

    assert err.value.status_code == 400 and "publish_own" in err.value.detail
    mqtt.send_message.assert_not_called()
    manager.republish_all_entity_states.assert_not_called()

    await config_discovery.remove_ha_discovery()  # a removal may go out
    mqtt.send_message.assert_any_call(topic=TOPIC, payload=None, retain=True)

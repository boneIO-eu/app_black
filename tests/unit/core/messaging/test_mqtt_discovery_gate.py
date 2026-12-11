"""The discovery switch keeps discovery off the broker, and nothing else.

Every publication to the broker goes through MQTTClient.send_message, so the
gate there covers the managers that publish discovery directly too. Other
buses in the composite still get every payload.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

pytest.importorskip("aiomqtt", reason="aiomqtt not installed in test environment")

from boneio.core.messaging.basic import MessageBus  # noqa: E402
from boneio.core.messaging.composite import CompositeMessageBus  # noqa: E402
from boneio.core.messaging.mqtt import MQTTClient  # noqa: E402

DISCOVERY = "homeassistant/switch/blk0001/out1/config"


@pytest.fixture
def config_helper():
    helper = MagicMock()
    helper.ha_discovery = False
    helper.ha_discovery_prefix = "homeassistant"
    helper.ha_types = []
    helper.serial_number = "blk0001"
    helper.subscribe_topic = "boneio/blk0001/cmd/#"
    helper.topic_prefix = "boneio/blk0001"
    helper.receive_boneio_autodiscovery = False
    return helper


def _queued(client: MQTTClient) -> list[str]:
    return [m.topic for m in client.publish_queue._queue]


async def test_discovery_reaches_the_broker_only_when_enabled(config_helper):
    config_helper.ha_discovery = False
    client = MQTTClient(host="localhost", config_helper=config_helper)
    client.send_message(DISCOVERY, {"name": "x"}, retain=True)
    client.send_message("homeassistant/light/blk0001/out2/config", None, retain=True)  # a removal
    client.send_message("boneio/blk0001/output/out1", {"state": "ON"}, retain=True)
    assert _queued(client) == ["boneio/blk0001/output/out1"]
    config_helper.ha_discovery = True
    client.send_message(DISCOVERY, {"name": "x"}, retain=True)
    assert client.publish_queue._queue[-1].topic == DISCOVERY


async def test_a_topic_ending_in_config_elsewhere_is_not_discovery(config_helper):
    client = MQTTClient(host="localhost", config_helper=config_helper)
    client.send_message("boneio/blk0001/sensor/config", "42", retain=True)
    client.send_message("homeassistantx/switch/blk0001/out1/config", "{}", retain=True)
    assert _queued(client) == ["boneio/blk0001/sensor/config", "homeassistantx/switch/blk0001/out1/config"]


async def test_the_gate_follows_the_configured_prefix(config_helper):
    config_helper.ha_discovery_prefix = "ha"
    client = MQTTClient(host="localhost", config_helper=config_helper)
    client.send_message("ha/switch/blk0001/out1/config", {"name": "x"}, retain=True)
    client.send_message(DISCOVERY, {"name": "x"}, retain=True)
    assert _queued(client) == [DISCOVERY]


async def test_other_buses_still_see_discovery_when_mqtt_drops_it(config_helper):
    client = MQTTClient(host="localhost", config_helper=config_helper)
    other = MagicMock(spec=MessageBus)
    composite = CompositeMessageBus()
    composite.add_bus(client)
    composite.add_bus(other)
    composite.send_message(DISCOVERY, {"name": "x"}, retain=True)
    other.send_message.assert_called_once_with(DISCOVERY, {"name": "x"}, True, 0)
    assert _queued(client) == []

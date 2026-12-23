"""Which of its messages a controller lets out to the broker.

The discovery switch keeps discovery in, and nothing else; ``publish_own``
off keeps in everything of this controller's own. Both gates are in
MQTTClient.send_message, which every publication of the managers goes
through; the last will and the goodbye at shutdown do not, and are checked
apart. Other buses in the composite still get every payload.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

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
    helper.cmd_topic_prefix = "boneio/blk0001/cmd/"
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


# ── publish_own ─────────────────────────────────────────────────────────────


@pytest.fixture
async def silent(config_helper):
    """A client that publishes nothing of its own, past the clearing at the start of its session."""
    config_helper.publish_own = False
    config_helper.ha_types = ["switch"]
    client = MQTTClient(host="localhost", config_helper=config_helper)
    client._entities_dropped = True
    return client


@pytest.mark.parametrize("ha_discovery", [True, False])
async def test_only_what_is_own_is_kept_in(silent, config_helper, ha_discovery):
    config_helper.ha_discovery = ha_discovery
    for topic in ("output/out1", "state", "discovery/outputs", "input/in1", "cmdx", "sensor/config"):
        silent.send_message(f"boneio/blk0001/{topic}", "x")
    silent.send_message(DISCOVERY[: -len("/config")], "x")
    assert _queued(silent) == []
    others = [
        "boneio/blk0001/cmd/output/out1/set", "boneio/blk00012/output/out1", "boneio/blk0001",
        "boneio/blk0002/discovery/managed_by/blk0001", "homeassistant/switch/blk00012/out1/state",
        "zigbee2mqtt/lamp/set", "shellies/x/command",
    ]
    for topic in others:
        silent.send_message(topic, "x", retain=True)
    assert [(m.topic, m.payload, m.retain) for m in silent.publish_queue._queue] == [(t, "x", True) for t in others]


async def test_a_retained_own_message_empties_its_topic_once(silent):
    state = "boneio/blk0001/output/out1"
    for payload in ("ON", "OFF", None):
        silent.send_message(state, payload, retain=True)
        silent.send_message(DISCOVERY, {"name": "x"}, retain=True)
    assert [(m.topic, m.payload, m.retain) for m in silent.publish_queue._queue] == [
        (state, b"", True), (DISCOVERY, b"", True)]


async def test_a_clearing_that_did_not_go_out_is_tried_again(silent):
    state = "boneio/blk0001/output/out1"
    silent.publish = AsyncMock(side_effect=[OSError("gone"), None])
    silent.publish_queue.set_connected(True)
    silent.send_message(state, "ON", retain=True)
    publishing = asyncio.create_task(silent._handle_publish())
    await silent.publish_queue.join()
    silent.send_message(state, "ON", retain=True)
    silent.send_message(state, "ON", retain=True)
    await silent.publish_queue.join()
    publishing.cancel()
    assert silent.publish.await_count == 2


async def test_what_another_controller_wrote_below_the_prefix_is_never_cleared(silent):
    silent.send_message("boneio/blk0001/discovery/managed_by/blk0002", None, retain=True)
    assert _queued(silent) == []


@pytest.mark.parametrize("publish_own", [True, False])
async def test_the_will_and_the_goodbye(config_helper, publish_own):
    config_helper.publish_own = publish_own
    client = MQTTClient(host="localhost", config_helper=config_helper)
    client.publish = AsyncMock()
    await client.announce_offline()
    will = client.asyncio_client._client._will_topic
    if publish_own:
        assert will == b"boneio/blk0001/state"
        client.publish.assert_awaited_once_with(topic="boneio/blk0001/state", payload="offline", retain=True)
    else:
        assert not will
        client.publish.assert_not_awaited()


async def test_published_as_before_with_the_switch_on(config_helper):
    config_helper.publish_own = True
    config_helper.ha_discovery = True
    client = MQTTClient(host="localhost", config_helper=config_helper)
    sent = [
        ("boneio/blk0001/state", "online", True, 0), ("boneio/blk0001/output/out1", {"state": "ON"}, True, 1),
        ("boneio/blk0001/input/in1", '{"event_type": "single"}', False, 0), (DISCOVERY, {"name": "x", "_boneio": 1}, True, 0),
        (DISCOVERY, None, True, 0), ("boneio/blk0001/output/out1", {"state": "OFF"}, True, 0),
    ]
    client.publish_queue.set_connected(True)
    for topic, payload, retain, qos in sent:
        client.send_message(topic, payload, retain, qos)
    assert [(m.topic, m.payload, m.retain, m.qos) for m in client.publish_queue._queue] == [
        ("boneio/blk0001/state", "online", True, 0), ("boneio/blk0001/output/out1", '{"state": "ON"}', True, 1),
        ("boneio/blk0001/input/in1", '{"event_type": "single"}', False, 0), (DISCOVERY, '{"name": "x"}', True, 0),
        (DISCOVERY, b"", True, 0), ("boneio/blk0001/output/out1", '{"state": "OFF"}', True, 0),
    ]


async def test_a_session_lost_while_clearing_leaves_the_clearing_to_the_next(silent):
    """Cut off in the middle of a message, the queue still drains and the topic is asked for again."""
    state = "boneio/blk0001/output/out1"

    async def never_done(**_message):
        await asyncio.sleep(60)

    silent.publish = never_done
    silent.publish_queue.set_connected(True)
    silent.send_message(state, "ON", retain=True)
    publishing = asyncio.create_task(silent._handle_publish())
    await asyncio.sleep(0.01)
    publishing.cancel()
    await asyncio.gather(publishing, return_exceptions=True)
    await asyncio.wait_for(silent.publish_queue.join(), 1)
    silent.send_message(state, "ON", retain=True)
    assert _queued(silent) == [state]

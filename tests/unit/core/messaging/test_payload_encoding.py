"""One place turns a payload into what the broker gets, without the private key."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from boneio.core.messaging.dispatch import PRIVATE_META_KEY, encode_payload


def test_the_private_key_never_reaches_the_broker():
    payload = {"name": "Out 1", PRIVATE_META_KEY: {"source": "output"}}
    assert json.loads(encode_payload(payload)) == {"name": "Out 1"}
    assert PRIVATE_META_KEY in payload


def test_encoding_is_what_mqtt_always_sent():
    assert encode_payload(None) == b""
    assert encode_payload(5) == "5"
    assert encode_payload("x") == "x"
    assert encode_payload(b"x") == b"x"
    assert encode_payload({"a": 1}) == '{"a": 1}'


def test_key_order_is_kept():
    payload = {"z": 1, PRIVATE_META_KEY: {}, "a": 2}
    assert encode_payload(payload) == '{"z": 1, "a": 2}'


@pytest.fixture
def config_helper():
    helper = MagicMock()
    helper.ha_discovery = True
    helper.ha_discovery_prefix = "homeassistant"
    helper.ha_types = []
    helper.serial_number = "blk0001"
    helper.subscribe_topic = "boneio/blk0001/cmd/#"
    helper.topic_prefix = "boneio/blk0001"
    helper.receive_boneio_autodiscovery = False
    return helper


async def test_mqtt_send_message_queues_the_payload_without_the_private_key(config_helper):
    pytest.importorskip("aiomqtt", reason="aiomqtt not installed in test environment")
    from boneio.core.messaging.mqtt import MQTTClient

    client = MQTTClient(host="localhost", config_helper=config_helper)
    payload = {"state": "ON", PRIVATE_META_KEY: {}}
    client.send_message("boneio/blk0001/output/out1", payload)
    assert client.publish_queue._queue[-1].payload == '{"state": "ON"}'
    assert PRIVATE_META_KEY in payload

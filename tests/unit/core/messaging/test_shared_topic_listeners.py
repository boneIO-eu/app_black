"""Several components listening on one topic filter all get its messages.

A bus used to keep one callback per filter: a second listener replaced the
first without a word, and either one unsubscribing silenced both. Now each
listener is its own entry, known by its owner (the callback unless given),
and the broker hears about a filter only for its first and last listener.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest.importorskip("aiomqtt", reason="aiomqtt not installed in test environment")

from aiomqtt import Topic  # noqa: E402

from boneio.core.messaging.local import LocalMessageBus  # noqa: E402
from boneio.core.messaging.lox import LoxUDPClient  # noqa: E402
from boneio.core.messaging.mqtt import MQTTClient  # noqa: E402

TOPIC = "boneio/cmd/cover/gate/set"


@pytest.fixture
async def client():
    helper = MagicMock()
    helper.ha_discovery = False
    helper.ha_discovery_prefix = "homeassistant"
    helper.ha_types = []
    helper.serial_number = "0123456789"
    helper.subscribe_topic = "boneio/cmd/#"
    helper.cmd_topic_prefix = "boneio/cmd/"
    helper.topic_prefix = "boneio"
    helper.receive_boneio_autodiscovery = False
    client = MQTTClient(host="localhost", config_helper=helper, port=1883)
    client.subscribe = AsyncMock()
    client.unsubscribe = AsyncMock()
    return client


async def _messages(*items):
    for topic, payload, retain in items:
        yield SimpleNamespace(topic=Topic(topic), payload=payload, retain=retain)


async def _receive(client, *items):
    async def unclaimed(topic, payload):
        raise AssertionError(f"{topic} went to the manager")

    await client.handle_messages(_messages(*items), unclaimed)


def _recorder(name, received, *, fail=False):
    async def listener(topic, payload, retained=None):
        received.append((name, payload) if retained is None else (name, payload, retained))
        if fail:
            raise RuntimeError("boom")

    return listener


async def test_two_listeners_on_one_topic_both_get_it_in_order(client):
    received = []
    await client.subscribe_and_listen(TOPIC, _recorder("gate", received))
    await client.subscribe_and_listen(TOPIC, _recorder("input", received))
    await _receive(client, (TOPIC, b"OPEN", False))
    assert received == [("gate", "OPEN"), ("input", "OPEN")]


async def test_unsubscribing_one_leaves_the_other_and_the_broker_subscription(client):
    received = []
    gate, remote_input = _recorder("gate", received), _recorder("input", received)
    await client.subscribe_and_listen(TOPIC, gate)
    await client.subscribe_and_listen(TOPIC, remote_input)

    await client.unsubscribe_and_stop_listen(TOPIC, remote_input)
    client.unsubscribe.assert_not_awaited()
    await _receive(client, (TOPIC, b"OPEN", False))
    assert received == [("gate", "OPEN")]

    await client.unsubscribe_and_stop_listen(TOPIC, gate)
    client.unsubscribe.assert_awaited_once_with([TOPIC])
    assert TOPIC not in client._mqtt_energy_listeners


async def test_unsubscribing_someone_else_s_listener_changes_nothing(client):
    received = []
    await client.subscribe_and_listen(TOPIC, _recorder("gate", received))
    await client.unsubscribe_and_stop_listen(TOPIC, object())
    client.unsubscribe.assert_not_awaited()
    await _receive(client, (TOPIC, b"OPEN", False))
    assert received == [("gate", "OPEN")]


async def test_registering_the_same_listener_again_delivers_once(client):
    received = []
    listener = _recorder("gate", received)
    owner = object()
    await client.subscribe_and_listen(TOPIC, listener)
    await client.subscribe_and_listen(TOPIC, listener)
    # A fresh closure each time is the same listener when it names its owner.
    await client.subscribe_and_listen(TOPIC, _recorder("restore", received), owner=owner)
    await client.subscribe_and_listen(TOPIC, _recorder("restore", received), owner=owner)
    await _receive(client, (TOPIC, b"OPEN", False))
    assert received == [("gate", "OPEN"), ("restore", "OPEN")]
    await client.unsubscribe_and_stop_listen(TOPIC, owner)
    await client.unsubscribe_and_stop_listen(TOPIC, listener)
    client.unsubscribe.assert_awaited_once_with([TOPIC])


async def test_retain_aware_belongs_to_the_listener_not_the_topic(client):
    received = []

    async def plain(topic, payload):
        received.append(("plain", payload))

    await client.subscribe_and_listen(TOPIC, _recorder("aware", received), retain_aware=True)
    await client.subscribe_and_listen(TOPIC, plain)
    await _receive(client, (TOPIC, b"OPEN", True))
    assert received == [("aware", "OPEN", True), ("plain", "OPEN")]


async def test_a_failing_listener_does_not_starve_the_next_on_its_topic(client):
    received = []
    await client.subscribe_and_listen(TOPIC, _recorder("bad", received, fail=True))
    await client.subscribe_and_listen(TOPIC, _recorder("good", received))
    await _receive(client, (TOPIC, b"OPEN", False))
    assert received == [("bad", "OPEN"), ("good", "OPEN")]


async def test_while_connected_a_new_listener_subscribes_and_a_repeat_does_not(client):
    """A listener joining a filter others hold still gets its retained copy."""
    client._connection_established = True
    first, second = AsyncMock(), AsyncMock()
    await client.subscribe_and_listen(TOPIC, first)
    await client.subscribe_and_listen(TOPIC, second)
    await client.subscribe_and_listen(TOPIC, first)
    await client.subscribe_and_listen(TOPIC, second)
    assert client.subscribe.await_args_list == [((), {"topics": [TOPIC]})] * 2


class _Connected:
    """An aiomqtt client that connects at once and receives nothing."""

    messages = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False


async def test_a_reconnect_subscribes_each_filter_once(client):
    """Components register again on every connect: the same listeners, no
    second subscription of a filter."""
    gate, remote_input, bridge = AsyncMock(), AsyncMock(), AsyncMock()

    async def register():
        await client.subscribe_and_listen(TOPIC, gate)
        await client.subscribe_and_listen(TOPIC, remote_input, retain_aware=True)
        await client.subscribe_and_listen("zigbee2mqtt/#", bridge, retain_aware=True)

    await register()  # before the broker answered
    manager = MagicMock()
    manager.resend_states = AsyncMock()
    manager.reconnect_callback = AsyncMock(side_effect=register)
    client.asyncio_client = _Connected()
    client.handle_messages = AsyncMock()
    client.publish = AsyncMock()

    session = asyncio.create_task(client._subscribe_manager(manager))
    for _ in range(50):
        await asyncio.sleep(0)
    session.cancel()
    with pytest.raises(asyncio.CancelledError):
        await session

    manager.reconnect_callback.assert_awaited_once()
    subscribed = [t for c in client.subscribe.await_args_list for t in c.kwargs["topics"]]
    assert subscribed.count(TOPIC) == 1
    assert subscribed.count("zigbee2mqtt/#") == 1


# ── the local bus ────────────────────────────────────────────────────────


async def _settle():
    for _ in range(3):
        await asyncio.sleep(0)


async def test_local_bus_two_listeners_both_get_it_and_one_leaving_keeps_the_other():
    bus = LocalMessageBus()
    received = []
    gate, remote_input = _recorder("gate", received), _recorder("input", received)
    await bus.subscribe_and_listen(TOPIC, gate)
    await bus.subscribe_and_listen(TOPIC, remote_input)
    await bus.subscribe_and_listen(TOPIC, remote_input)
    bus.send_message(TOPIC, "OPEN", retain=True)
    await _settle()
    assert received == [("gate", "OPEN"), ("input", "OPEN")]

    await bus.unsubscribe_and_stop_listen(TOPIC, remote_input)
    assert bus._retain_values[TOPIC] == "OPEN"  # someone still listens
    bus.send_message(TOPIC, "CLOSE")
    await _settle()
    assert received[2:] == [("gate", "CLOSE")]

    await bus.unsubscribe_and_stop_listen(TOPIC, gate)
    assert TOPIC not in bus._retain_values


async def test_local_bus_replays_retained_to_the_joining_listener_only():
    bus = LocalMessageBus()
    received = []
    bus.send_message(TOPIC, "OPEN", retain=True)
    await bus.subscribe_and_listen(TOPIC, _recorder("first", received), retain_aware=True)
    await _settle()
    await bus.subscribe_and_listen(TOPIC, _recorder("second", received))
    await _settle()
    assert received == [("first", "OPEN", True), ("second", "OPEN")]


async def test_local_bus_failing_listener_does_not_starve_the_next():
    bus = LocalMessageBus()
    received = []
    await bus.subscribe_and_listen(TOPIC, _recorder("bad", received, fail=True))
    await bus.subscribe_and_listen(TOPIC, _recorder("good", received))
    await bus.deliver(TOPIC, "OPEN")
    assert received == [("bad", "OPEN"), ("good", "OPEN")]


# ── the Loxone bus ───────────────────────────────────────────────────────


async def test_lox_bus_every_listener_on_a_command_topic_gets_it():
    helper = MagicMock(cmd_topic_prefix="boneio/cmd/")
    lox = LoxUDPClient(helper, "127.0.0.1", 4444, 4445)
    output = AsyncMock(output_type="switch")
    manager = MagicMock()
    manager.outputs.get_output.return_value = output
    lox.set_manager(manager)
    received = []
    topic = "boneio/cmd/output/relay1/set"
    bad, good = _recorder("bad", received, fail=True), _recorder("good", received)
    await lox.subscribe_and_listen(topic, bad)
    await lox.subscribe_and_listen(topic, good)
    await lox._handle_incoming("relay1", "ON")
    assert received == [("bad", "ON"), ("good", "ON")]
    output.async_turn_on.assert_awaited_once()

    await lox.unsubscribe_and_stop_listen(topic, bad)
    await lox._handle_incoming("relay1", "ON")
    assert received[2:] == [("good", "ON")]

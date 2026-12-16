"""A message is delivered by the broker's rules, with a broker or without one.

MQTTClient and LocalMessageBus hand an incoming message to one function: every
listener whose filter matches gets it, one failing does not stop the rest, and
only a message nobody claimed goes to the manager. The local bus carries the
controller's own states, so only command topics may reach receive_message.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from boneio.core.config.config_helper import ConfigHelper
from boneio.core.messaging.basic import MessageBus
from boneio.core.messaging.composite import CompositeMessageBus
from boneio.core.messaging.dispatch import Listener, dispatch_inbound, topic_matches
from boneio.core.messaging.local import LocalMessageBus

STATE = "boneio/blk0001/output/out1"
COMMAND = "boneio/blk0001/cmd/output/out1/set"


def _on(*callbacks, aware=()):
    """One filter's listeners, each its own owner."""
    return {cb: Listener(cb, cb in aware) for cb in callbacks}


def test_topic_matching_follows_mqtt():
    assert topic_matches("zigbee2mqtt/lamp", "zigbee2mqtt/#")
    assert topic_matches("z/bridge/state", "+/bridge/state")
    assert topic_matches("a/b", "a/b")
    assert not topic_matches("a/b/c", "a/+")
    assert not topic_matches("a/#", "a/#")  # not a topic


async def test_every_matching_listener_gets_it_and_the_manager_does_not():
    a, b, c = AsyncMock(), AsyncMock(), AsyncMock()
    listeners = {"zigbee2mqtt/#": _on(a), "zigbee2mqtt/lamp": _on(b)}
    assert await dispatch_inbound("zigbee2mqtt/lamp", "ON", listeners=listeners, fallback=c) is True
    a.assert_awaited_once_with("zigbee2mqtt/lamp", "ON")
    b.assert_awaited_once_with("zigbee2mqtt/lamp", "ON")
    c.assert_not_awaited()


async def test_an_unclaimed_message_goes_to_the_fallback():
    a, c = AsyncMock(), AsyncMock()
    assert await dispatch_inbound("x/y", "1", listeners={"z/#": _on(a)}, fallback=c) is False
    a.assert_not_awaited()
    c.assert_awaited_once_with("x/y", "1")


async def test_a_failing_listener_does_not_stop_the_others():
    bad = AsyncMock(side_effect=RuntimeError("boom"))
    good, fallback = AsyncMock(), AsyncMock(side_effect=RuntimeError("nobody"))
    listeners = {"a/#": _on(bad), "a/b": _on(good)}
    assert await dispatch_inbound("a/b", "1", listeners=listeners, fallback=None) is True
    good.assert_awaited_once_with("a/b", "1")
    # A failing fallback is logged, not raised.
    assert await dispatch_inbound("c/d", "1", listeners={}, fallback=fallback) is False


async def test_only_retain_aware_listeners_are_told_retained():
    a, b = AsyncMock(), AsyncMock()
    await dispatch_inbound("t/1", "p", listeners={"t/#": _on(a, aware={a}), "t/1": _on(b)}, fallback=None,
                           retained=True)
    a.assert_awaited_once_with("t/1", "p", retained=True)
    b.assert_awaited_once_with("t/1", "p")


async def test_a_listener_may_unsubscribe_while_it_runs():
    listeners: dict = {}

    async def once(topic, payload):
        listeners.pop("a/b")

    later = AsyncMock()
    listeners["a/b"] = _on(once)
    listeners["a/#"] = _on(later)
    assert await dispatch_inbound("a/b", "1", listeners=listeners, fallback=None)
    later.assert_awaited_once()


def _local_bus():
    manager = SimpleNamespace(
        config_helper=ConfigHelper(name="b", serial_override="blk0001"),
        receive_message=AsyncMock(),
        reconnect_callback=AsyncMock(),
    )
    bus = LocalMessageBus()
    bus.set_manager(manager)
    return bus, manager


async def _settle():
    for _ in range(3):
        await asyncio.sleep(0)


async def test_a_state_published_on_the_local_bus_never_reaches_receive_message():
    bus, manager = _local_bus()
    bus.send_message(STATE, {"state": "ON"})
    await _settle()
    manager.receive_message.assert_not_awaited()


def test_an_unmatched_publish_on_the_local_bus_schedules_nothing():
    bus, _ = _local_bus()
    # No running loop: scheduling anything would raise.
    bus.send_message(STATE, {"state": "ON"}, retain=True)
    assert bus._retain_values[STATE] == '{"state": "ON"}'
    bus.send_message(STATE, None, retain=True)
    assert STATE not in bus._retain_values


async def test_a_command_delivered_on_the_local_bus_reaches_receive_message():
    bus, manager = _local_bus()
    await bus.deliver(COMMAND, "ON")
    manager.receive_message.assert_awaited_once_with(COMMAND, "ON")
    await bus.deliver(STATE, "ON")
    manager.receive_message.assert_awaited_once()


async def test_a_command_published_on_the_local_bus_reaches_receive_message():
    bus, manager = _local_bus()
    bus.send_message(COMMAND, "ON")
    await _settle()
    manager.receive_message.assert_awaited_once_with(COMMAND, "ON")


async def test_an_exact_listener_on_the_local_bus_still_gets_its_topic():
    bus, manager = _local_bus()
    listener = AsyncMock()
    await bus.subscribe_and_listen("boneio/blk0001/energy/pump", listener)
    bus.send_message("boneio/blk0001/energy/pump", {"energy": 1.5}, retain=True)
    await _settle()
    listener.assert_awaited_once_with("boneio/blk0001/energy/pump", '{"energy": 1.5}')
    manager.receive_message.assert_not_awaited()


async def test_the_local_bus_matches_wildcards():
    bus, _ = _local_bus()
    listener = AsyncMock()
    await bus.subscribe_and_listen("boneio/blk0001/energy/#", listener)
    bus.send_message("boneio/blk0001/energy/pump", "1")
    bus.send_message("boneio/blk0001/output/out1", "1")
    await _settle()
    listener.assert_awaited_once_with("boneio/blk0001/energy/pump", "1")


async def test_a_new_listener_gets_the_retained_values_it_matches():
    bus, _ = _local_bus()
    bus.send_message("boneio/blk0001/energy/pump", {"energy": 2}, retain=True)
    bus.send_message("boneio/blk0001/energy/heater", "3", retain=False)
    aware, plain = AsyncMock(), AsyncMock()
    await bus.subscribe_and_listen("boneio/blk0001/energy/#", aware, retain_aware=True)
    await bus.subscribe_and_listen("boneio/blk0001/energy/pump", plain)
    await _settle()
    aware.assert_awaited_once_with("boneio/blk0001/energy/pump", '{"energy": 2}', retained=True)
    plain.assert_awaited_once_with("boneio/blk0001/energy/pump", '{"energy": 2}')


async def test_unsubscribing_the_last_listener_stops_it_and_forgets_the_retained_value():
    bus, _ = _local_bus()
    listener = AsyncMock()
    await bus.subscribe_and_listen("a/b", listener)
    bus.send_message("a/b", "1", retain=True)
    await _settle()
    listener.assert_awaited_once_with("a/b", "1")
    await bus.unsubscribe_and_stop_listen("a/b", listener)
    assert "a/b" not in bus._retain_values
    bus.send_message("a/b", "2")
    await _settle()
    listener.assert_awaited_once()


async def test_a_listener_publishing_on_its_own_topic_does_not_recurse():
    bus, _ = _local_bus()
    calls = []

    async def echo(topic, payload):
        calls.append(payload)
        if len(calls) < 50:
            bus.send_message(topic, str(int(payload) + 1))

    await bus.subscribe_and_listen("a/b", echo)
    bus.send_message("a/b", "0")
    for _ in range(60):
        await asyncio.sleep(0)
    assert calls == [str(i) for i in range(50)]


async def test_the_composite_delivers_once():
    pytest.importorskip("aiomqtt", reason="aiomqtt not installed in test environment")
    from boneio.core.messaging.mqtt import MQTTClient

    helper = MagicMock()
    helper.ha_discovery = False
    helper.ha_discovery_prefix = "homeassistant"
    helper.ha_types = []
    helper.serial_number = "blk0001"
    helper.subscribe_topic = "boneio/blk0001/cmd/+/+/#"
    helper.topic_prefix = "boneio/blk0001"
    helper.receive_boneio_autodiscovery = False
    client = MQTTClient(host="localhost", config_helper=helper)
    manager = SimpleNamespace(receive_message=AsyncMock())
    client.set_manager(manager)
    listener = AsyncMock()
    await client.subscribe_and_listen("zigbee2mqtt/#", listener)
    other = MagicMock(spec=MessageBus)
    other.deliver = AsyncMock()
    composite = CompositeMessageBus()
    composite.add_bus(client)
    composite.add_bus(other)

    await composite.deliver("zigbee2mqtt/lamp", "ON")
    listener.assert_awaited_once_with("zigbee2mqtt/lamp", "ON")
    other.deliver.assert_awaited_once_with("zigbee2mqtt/lamp", "ON", retained=False)

    await composite.deliver(COMMAND, "ON")
    manager.receive_message.assert_awaited_once_with(COMMAND, "ON")
    await composite.deliver("elsewhere/x", "ON")
    manager.receive_message.assert_awaited_once()



def test_a_filter_without_wildcards_matches_its_own_topic_only():
    assert topic_matches("boneio/blk0001/cmd/output/out1/set", "boneio/blk0001/cmd/output/out1/set") is True
    assert topic_matches("boneio/blk0001/cmd/output/out1/set", "boneio/blk0001/cmd/output/out1") is False
    assert topic_matches("zigbee2mqtt/lamp", "zigbee2mqtt/#") is True
    assert topic_matches("a/b/state", "+/bridge/state") is False

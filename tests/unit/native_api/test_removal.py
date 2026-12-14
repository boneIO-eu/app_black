"""An entity is removed only after it stayed gone for the quiet period; start-up ends with ``ready``.

QUIET_SECONDS is cut to 0.05 s and each test waits 0.2 s: asyncio runs timers
by deadline, so a removal due by then has always run, and one that was
cancelled can never run.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from boneio.const import BINARY_SENSOR
from boneio.core.manager.inputs import InputManager
from boneio.core.native_api import bus as bus_module
from boneio.core.native_api.bus import Client

from .conftest import A_KEY, load_test_server, received

OUT1 = "boneio/blk_test01/output/out1"


@pytest.fixture(autouse=True)
def short_quiet(monkeypatch):
    monkeypatch.setattr(bus_module, "QUIET_SECONDS", 0.05)


async def _past_the_quiet_period() -> None:
    await asyncio.sleep(0.2)


def _gone(bus, *names: str, payload=None) -> None:
    for name in names:
        bus.publish(bus.discovery_topic(name), payload, retain=True)


def _snapshot(bus) -> dict:
    (snapshot,) = received(bus.connect())
    return snapshot


async def test_a_reload_inside_the_quiet_period_sends_no_removal(bus):
    bus.announce("switch_output")
    bus.announce("duration")
    client = bus.connect()
    received(client)

    _gone(bus, "switch_output", "duration")
    bus.announce("switch_output")
    bus.announce("duration")
    await _past_the_quiet_period()

    assert received(client) == []
    assert bus.native._pending == {}


async def test_a_reload_that_changes_an_entity_updates_it_instead(bus):
    bus.announce("switch_output")
    client = bus.connect()
    received(client)

    _gone(bus, "switch_output")
    bus.announce("switch_output", dict(bus.profile["switch_output"][2], name="Hall light"))
    await _past_the_quiet_period()

    assert [m["type"] for m in received(client)] == ["device_updated", "entity_updated"]


async def test_an_entity_gone_for_the_quiet_period_is_removed(bus, doc_examples):
    for name in ("switch_output", "duration", "adc"):
        bus.announce(name)
    bus.publish(OUT1, {"state": "ON"})                             # kept only while the output reads it
    bus.publish(f"{OUT1}/duration", "5", retain=True)              # kept as a broker keeps it
    client = bus.connect()
    received(client)

    _gone(bus, "switch_output", "duration")
    _gone(bus, "switch_output")                                    # said twice, removed once
    await _past_the_quiet_period()

    # While one of the two is left, the device it keeps may change (its name) and says so.
    messages = [m for m in received(client) if m["type"] != "device_updated"]
    assert sorted(m["entity"] for m in messages) == sorted(
        [bus.entity_id("switch_output"), bus.entity_id("duration")]
    )
    assert all(set(m) == set(doc_examples["entity_removed"]) for m in messages)
    snapshot = _snapshot(bus)
    assert [e["id"] for e in snapshot["entities"]] == [bus.entity_id("adc")]
    assert [d["id"] for d in snapshot["devices"]] == ["blk_test01"]    # the output's device went silently
    assert OUT1 not in bus.native._last and f"{OUT1}/duration" in bus.native._last
    assert bus.native._pending == {}
    with pytest.raises(KeyError):
        await bus.native.command(A_KEY, bus.entity_id("switch_output"), "toggle", {})


async def test_a_removed_entity_drops_its_pending_state(bus):
    bus.announce("switch_output")
    client = bus.connect()
    received(client)
    bus.publish(OUT1, {"state": "ON"})                             # not drained yet

    _gone(bus, "switch_output")
    await _past_the_quiet_period()
    assert received(client) == [{"type": "entity_removed", "entity": bus.entity_id("switch_output")}]


async def test_a_modbus_removal_with_an_empty_string_counts(bus):
    bus.announce("modbus_sensor")
    client = bus.connect()
    received(client)

    _gone(bus, "modbus_sensor", payload="")
    await _past_the_quiet_period()
    assert received(client) == [{"type": "entity_removed", "entity": bus.entity_id("modbus_sensor")}]
    assert _snapshot(bus)["devices"] == [_snapshot(bus)["devices"][0]]   # the Modbus device went too


async def test_a_device_keeps_what_its_other_entities_still_name(bus):
    bus.announce("can_output_led")
    bus.announce("can_cover_tilt")
    _gone(bus, "can_output_led")
    await _past_the_quiet_period()
    assert [d["id"] for d in _snapshot(bus)["devices"]] == [
        "blk_test01", "blk_test01_can_s1", "blk_test01_can_s1_blind",
    ]


async def test_an_input_switching_kind_is_updated_not_removed(bus):
    bus.announce("event_input")
    client = bus.connect()
    received(client)

    announcer = load_test_server()._Announcer(bus.native._helper)
    InputManager._publish_input_ha_discovery(
        SimpleNamespace(_manager=announcer), ha_type=BINARY_SENSOR, input_id="in1", name="Hall button",
    )
    platform, object_id, payload = announcer.last()
    bus.publish(f"homeassistant/{platform}/blk_test01/{object_id}/config", payload, retain=True)
    _gone(bus, "event_input")                                      # the old kind's discovery goes after
    await _past_the_quiet_period()

    messages = received(client)
    assert [m["type"] for m in messages] == ["entity_updated", "state"]
    assert messages[0]["entity"]["platform"] == "binary_sensor"
    bus.publish("boneio/blk_test01/input/in1", "pressed", retain=True)
    assert [m["state"] for m in received(client)] == [{"on": True}]


async def test_a_topic_that_announced_another_entity_since_removes_only_that_one(bus):
    first = bus.profile["switch_output"][2]
    second = dict(first, unique_id=first["unique_id"] + "_renamed")
    bus.announce("switch_output")
    _gone(bus, "switch_output")
    bus.announce("switch_output", second)
    await _past_the_quiet_period()
    assert [e["id"] for e in _snapshot(bus)["entities"]] == [second["unique_id"]]

    _gone(bus, "switch_output")
    await _past_the_quiet_period()
    assert _snapshot(bus)["entities"] == []


async def test_a_removed_entity_stays_in_the_snapshot_until_the_quiet_period_ends(bus):
    bus.announce("switch_output")
    _gone(bus, "switch_output")
    assert [e["id"] for e in _snapshot(bus)["entities"]] == [bus.entity_id("switch_output")]
    await _past_the_quiet_period()
    assert _snapshot(bus)["entities"] == []


async def test_an_empty_discovery_for_no_known_entity_removes_nothing(bus):
    bus.announce("switch_output")
    bus.publish("homeassistant/switch/blk_test01/nothing/config", None, retain=True)
    bus.publish("homeassistant/switch/blk_other/out1/config", None, retain=True)
    assert bus.native._pending == {}
    await _past_the_quiet_period()
    assert len(_snapshot(bus)["entities"]) == 1


async def test_shutting_down_cancels_every_pending_removal(bus):
    bus.announce("switch_output")
    _gone(bus, "switch_output")
    assert set(bus.native._pending) == {bus.entity_id("switch_output")}

    await bus.composite.announce_offline()
    assert bus.native._pending == {}
    await _past_the_quiet_period()
    assert len(_snapshot(bus)["entities"]) == 1


def test_ready_is_sent_once(bus, doc_examples):
    waiting, subscribed = Client(), bus.connect()
    bus.native.clients.add(waiting)
    received(subscribed)
    assert bus.native.hello(A_KEY)["ready"] is False

    bus.native.mark_ready()
    bus.native.mark_ready()
    assert received(waiting) == received(subscribed) == [{"type": "ready"}] == [doc_examples["ready"]]
    assert bus.native.hello(A_KEY)["ready"] is True


def test_ready_before_subscribe_survives_it(bus):
    client = Client()
    bus.native.clients.add(client)
    bus.native.mark_ready()
    bus.native.subscribe(client, None)
    assert [m["type"] for m in received(client)] == ["snapshot", "ready"]


def test_a_modbus_entity_says_it_is_dynamic(bus):
    for name in ("modbus_sensor", "can_module_input", "switch_output"):
        bus.announce(name)
    dynamic = {e["id"]: e["dynamic"] for e in _snapshot(bus)["entities"]}
    assert dynamic == {
        bus.entity_id("modbus_sensor"): True, bus.entity_id("can_module_input"): True,
        bus.entity_id("switch_output"): False,
    }

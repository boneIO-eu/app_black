"""The controller's clock, for another controller alone: when a message was made, and until when a command counts."""

from __future__ import annotations

import itertools
import time
from unittest.mock import AsyncMock

import pytest

from boneio.core import cause
from boneio.core.auth.api_keys import ApiKey, KeyScope
from boneio.core.cause import caused
from boneio.core.native_api import bus as bus_module
from boneio.core.native_api.commands import CommandError
from boneio.webui.routes import native_api as route

from .conftest import A_KEY, load_labelled_examples, received

CONTROLLER = KeyScope.CONTROLLER
CONTROLLER_KEY = ApiKey("b-key", "b", "pawel", CONTROLLER, "", "", "")
PREFIX = "boneio/blk_test01"
CLOCK = "blk_test01_clock"


@pytest.fixture
def clock(monkeypatch):
    """The controller's clock, in ms: it stands still until ``clock[0]`` is set."""
    now = [81_000_000]
    monkeypatch.setattr(bus_module, "clock_ms", lambda: now[0])
    return now


def test_the_clock_is_the_monotonic_one_in_whole_milliseconds():
    before = time.monotonic()
    now = bus_module.clock_ms()
    assert type(now) is int and before * 1000 - 1 <= now <= time.monotonic() * 1000


def test_home_assistant_gets_every_message_as_before(bus, clock, monkeypatch):
    """Byte for byte, with another controller connected beside it."""
    monkeypatch.setattr(cause, "_sequence", itertools.count(5))
    bus.announce("switch_output")
    bus.announce("event_input")
    ha, _ = bus.connect(), bus.connect(scope=CONTROLLER)
    (snapshot,) = ha.drain()
    assert "clock" not in snapshot and '"at"' not in snapshot
    with caused("api"):
        bus.publish(f"{PREFIX}/output/out1", {"state": "ON"}, retain=True)
    bus.publish(f"{PREFIX}/input/in1", {"event_type": "long", "duration": 1.2})
    bus.hide("cover")
    bus.announce("cover")
    messages = ha.drain()
    assert messages[0] == ('{"type":"event","entity":"boneio_blk_test01_inputin1","event_type":"long",'
                           '"attributes":{"duration":1.2}}')
    assert messages[-2] == ('{"type":"state","entity":"boneio_blk_test01_outputout1","state":{"on":true},'
                            '"available":true,"cause":{"kind":"api","seq":5}}')
    assert not [text for text in messages if '"at"' in text]
    clock[0] += 60_000
    assert bus.native.due_clock(ha) is False


def test_a_controller_is_told_when_an_event_and_a_state_were_made(bus, clock):
    bus.announce("switch_output")
    bus.announce("event_input")
    client = bus.connect(scope=CONTROLLER)
    (snapshot,) = received(client)
    assert not any("at" in (e["state"] or {}) for e in snapshot["entities"])
    bus.publish(f"{PREFIX}/input/in1", {"event_type": "long", "duration": 1.2})
    clock[0] += 7
    bus.publish(f"{PREFIX}/output/out1", {"state": "ON"}, retain=True)
    clock[0] += 5000                                       # the messages wait for the socket
    event, state = received(client)
    assert event["attributes"] == {"duration": 1.2, "at": 81_000_000}
    assert state["state"] == {"on": True, "at": 81_000_007}
    # The same state again is no change, whatever the time.
    bus.publish(f"{PREFIX}/output/out1", {"state": "ON"}, retain=True)
    assert received(client) == []


def test_a_state_told_to_a_controller_with_a_new_entity_has_its_time_and_null_stays_null(bus, clock):
    ha, client = bus.connect(), bus.connect(scope=CONTROLLER)
    received(ha), received(client)
    bus.publish(f"{PREFIX}/input/in2", "pressed", retain=True)
    bus.announce("event_input")
    bus.announce("binary_input_area")
    states = {m["entity"]: m["state"] for m in received(client) if m["type"] == "state"}
    assert states == {bus.entity_id("event_input"): None,
                      bus.entity_id("binary_input_area"): {"on": True, "at": 81_000_000}}
    bus.native.clients.discard(client)
    # Known to Home Assistant already, and only now to a controller.
    bus.announce("switch_output", {**bus.profile["switch_output"][2], "_boneio": {
        **bus.profile["switch_output"][2]["_boneio"], "foreign_members": True}})
    client = bus.connect(scope=CONTROLLER)
    received(client)
    bus.publish(f"{PREFIX}/output/out1", {"state": "ON"}, retain=True)
    assert received(client) == []
    bus.announce("switch_output")
    assert [m["state"] for m in received(client) if m["type"] == "state"] == [{"on": True, "at": 81_000_000}]


def test_the_clock_is_an_entity_for_a_controller_alone(bus, clock):
    bus.announce("switch_output")
    (snapshot,) = received(bus.connect(scope=CONTROLLER))
    (entity,) = [e for e in snapshot["entities"] if e["id"] == CLOCK]
    assert entity["clock"] is True and entity["state"] == {"value": 81_000_000} and entity["available"] is True
    assert (entity["platform"], entity["device"], entity["commands"]) == ("sensor", "blk_test01", [])
    switch = next(e for e in snapshot["entities"] if e["id"] != CLOCK)
    assert set(switch) <= set(entity)                      # the fields every entity has
    assert entity == load_labelled_examples()["snapshot-clock"]
    for snapshot in (bus.native.snapshot(), bus.native.snapshot([CLOCK]),
                     bus.native.snapshot([bus.entity_id("switch_output")], CONTROLLER)):
        assert CLOCK not in {e["id"] for e in snapshot["entities"]}
    assert CLOCK not in {e.id for e in bus.native.entities} and CLOCK not in bus.native._sent


def test_the_clock_is_due_after_a_snapshot_and_then_every_half_a_minute(bus, clock):
    client = bus_module.Client(scope=CONTROLLER)
    bus.native.clients.add(client)
    assert bus.native.due_clock(client) is False           # not subscribed yet
    bus.native.subscribe(client, None)
    assert [bus.native.due_clock(client) for _ in range(2)] == [True, False]
    clock[0] += 29_999
    assert bus.native.due_clock(client) is False
    clock[0] += 1
    assert [bus.native.due_clock(client) for _ in range(2)] == [True, False]
    bus.native.subscribe(client, None)
    assert bus.native.due_clock(client) is True
    bus.native.subscribe(client, ["boneio_blk_test01_outputout1"])
    assert bus.native.due_clock(client) is False


def _open(nc, scope):
    return nc.tc.websocket_connect("wss://testserver" + route.WS_PATH,
                                   headers={"Authorization": f"Bearer {nc.secrets[scope]}"})


def test_the_socket_sends_the_clock_as_it_is_then(native_client, clock, monkeypatch):
    monkeypatch.setattr(route, "RECHECK_SECONDS", 0.02)
    with _open(native_client, CONTROLLER) as ws:
        ws.receive_json()
        ws.send_json({"type": "subscribe", "version": 1})
        assert ws.receive_json()["type"] == "snapshot"
        told = load_labelled_examples()["state-clock"]
        assert ws.receive_json() == told
        clock[0] += 30_000                                 # nothing else wakes the sender
        assert ws.receive_json() == {**told, "state": {"value": 81_030_000}}


async def test_a_command_past_its_time_is_refused_and_does_nothing(bus, clock):
    bus.announce("switch_output")
    bus.native._deliver = deliver = AsyncMock()
    entity = bus.entity_id("switch_output")
    with pytest.raises(CommandError) as err:
        await bus.native.command(CONTROLLER_KEY, entity, "turn_on", {"before": 80_999_999})
    assert err.value.code == "too_late"
    deliver.assert_not_called()
    # In time to the millisecond, without a time, and with what is none.
    for args in ({"before": 81_000_000}, {}, {"before": None}, {"before": 1.5}, {"before": "1"}, {"before": True}):
        await bus.native.command(CONTROLLER_KEY, entity, "turn_on", args)
    assert deliver.call_count == 6
    # Home Assistant's argument of that name is one the entity does not take.
    await bus.native.command(A_KEY, entity, "turn_on", {"before": 1})
    assert deliver.call_count == 7


def test_the_socket_answers_too_late(native_client, clock):
    nc = native_client
    nc.bus.announce("switch_output")
    labelled = load_labelled_examples()
    with _open(nc, CONTROLLER) as ws:
        ws.receive_json()
        ws.send_json(labelled["command-before"])
        assert ws.receive_json() == {"type": "result", "id": 8, "ok": True}
        clock[0] = labelled["command-before"]["args"]["before"] + 1
        ws.send_json(labelled["command-before"])
        assert ws.receive_json() == labelled["result-too-late"]
        ws.send_json({"type": "subscribe", "version": 1})
        assert [ws.receive_json()["type"] for _ in range(2)] == ["snapshot", "state"]
        ws.send_json(labelled["command-before"])
        assert ws.receive_json() == labelled["result-too-late"]
        assert ws.receive_json()["state"] == {"value": clock[0]}   # though it was told just now
    assert nc.bus.manager.receive_message.await_count == 1


def test_the_examples_with_a_time_add_nothing_else(bus, clock):
    labelled = load_labelled_examples()
    bus.announce("switch_output")
    bus.announce("event_input")
    client = bus.connect(scope=CONTROLLER)
    received(client)
    bus.publish(f"{PREFIX}/input/in1", {"event_type": "long", "duration": 1.2})
    bus.publish(f"{PREFIX}/output/out1", {"state": "ON"}, retain=True)
    assert received(client) == [labelled["event-at"], labelled["state-at"]]

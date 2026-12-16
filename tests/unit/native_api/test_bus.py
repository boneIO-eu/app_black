"""NativeApiBus: what it keeps of what the controller publishes, and what its clients hear."""

from __future__ import annotations

import json
from unittest.mock import call

import pytest

from boneio.core.cause import caused, current
from boneio.core.native_api import bus as bus_module
from boneio.core.native_api.bus import Client, NativeApiBus
from boneio.core.native_api.commands import CommandError

from .conftest import A_KEY, received

OUT1 = "boneio/blk_test01/output/out1"
SDM = "boneio/blk_test01/modbus/sdm/0"
SDM_STATE = "boneio/blk_test01/modbus/sdm/state"


def _entity(snapshot: dict, entity_id: str) -> dict | None:
    return next((e for e in snapshot["entities"] if e["id"] == entity_id), None)


def _types(messages: list[dict]) -> list[str]:
    return [m["type"] for m in messages]


def test_a_state_published_before_its_discovery_is_in_the_snapshot(bus):
    # Start-up: resend_states runs before discovery goes out.
    bus.publish(OUT1, {"state": "ON"}, retain=True)
    bus.publish("boneio/blk_test01/input/in2", "pressed", retain=True)
    bus.announce("switch_output")
    bus.announce("binary_input_area")

    (snapshot,) = received(bus.connect())
    assert _entity(snapshot, bus.entity_id("switch_output"))["state"] == {"on": True}
    assert _entity(snapshot, bus.entity_id("binary_input_area"))["state"] == {"on": True}


def test_with_no_client_a_state_costs_a_lookup_and_no_parsing(bus, monkeypatch):
    bus.announce("switch_output")
    bus.announce("modbus_sensor")
    bus.announce("event_input")

    def boom(*args, **kwargs):
        raise AssertionError("parsed or serialised with no client")

    monkeypatch.setattr(json, "loads", boom)
    monkeypatch.setattr(bus_module, "decode_state", boom)
    monkeypatch.setattr(bus_module, "available", boom)
    monkeypatch.setattr(bus_module, "serialize", boom)
    bus.native.send_message(OUT1, '{"state": "ON"}', retain=True)
    bus.native.send_message(SDM, '{"voltage_phase1": 230.1}')
    bus.native.send_message("boneio/blk_test01/input/in1", '{"event_type": "single"}')
    monkeypatch.undo()

    (snapshot,) = received(bus.connect())
    assert _entity(snapshot, bus.entity_id("switch_output"))["state"] == {"on": True}
    assert _entity(snapshot, bus.entity_id("modbus_sensor"))["state"] == {"value": 230.1}


def test_an_unknown_non_retained_topic_is_not_kept(bus):
    bus.publish(OUT1, {"state": "ON"})                     # not retained, nobody reads it yet
    bus.publish("boneio/blk_test01/whatever", "x")
    bus.publish("boneio/blk_test01/cmd/output/out1/set", "ON", retain=True)
    bus.publish("elsewhere/topic", "x", retain=True)
    bus.announce("switch_output")

    (snapshot,) = received(bus.connect())
    assert _entity(snapshot, bus.entity_id("switch_output"))["state"] == {"on": None}
    assert set(bus.native._last) == set()


def test_the_snapshot_matches_the_doc_example_keys(bus, doc_examples):
    for name in ("cover_tilt", "can_output_led"):
        bus.announce(name)
    bus.publish("boneio/blk_test01/cover/c2/state", "open", retain=True)
    bus.publish("boneio/blk_test01/cover/c2/pos", '{"position": 40, "tilt": 70}', retain=True)
    bus.publish("boneio/blk_test01/can/0000abcd/state", "online", retain=True)
    bus.publish("boneio/blk_test01/can_output/can_s1_led1", '{"state": "ON", "brightness": 128}', retain=True)

    (snapshot,) = received(bus.connect())
    example = doc_examples["snapshot"]
    assert set(snapshot) == set(example)
    assert snapshot["areas"] == [{"id": "salon", "name": "Salon"}]
    documented = {e["id"]: e for e in example["entities"]}
    assert {e["id"] for e in snapshot["entities"]} == set(documented)
    for entity in snapshot["entities"]:
        assert set(entity) == set(documented[entity["id"]])
        assert set(entity["state"]) == set(documented[entity["id"]]["state"])
        assert entity["available"] is True
    devices = {d["id"]: d for d in example["devices"]}
    assert [d["id"] for d in snapshot["devices"]] == list(devices)
    for device in snapshot["devices"]:
        expected = set(devices[device["id"]]) - ({"serial"} if device["kind"] == "controller" else set())
        assert set(device) == expected, device["id"]


def test_hello_says_who_the_controller_is(bus, doc_examples):
    hello = bus.native.hello(A_KEY)
    assert set(hello) == set(doc_examples["hello"])
    assert (hello["type"], hello["serial"], hello["name"], hello["ready"]) == ("hello", "blk_test01", "black", False)
    assert (hello["version"], hello["min_version"]) == (bus_module.VERSION, bus_module.MIN_VERSION) == (1, 1)


def test_every_change_message_matches_its_doc_example_keys(bus, doc_examples, helper):
    client = bus.connect()
    bus.announce("switch_output")
    bus.announce("switch_output", dict(bus.profile["switch_output"][2], name="Hall light"))
    bus.publish(OUT1, {"state": "ON"})
    bus.announce("event_input")
    bus.publish("boneio/blk_test01/input/in1", '{"event_type": "long", "duration": 1.2}')
    helper.set_areas([{"id": "salon", "name": "Living room"}])
    bus.announce("event_input")

    seen = {}
    for message in received(client):
        seen.setdefault(message["type"], message)
    for kind in ("snapshot", "device_updated", "entity_added", "entity_updated", "state", "event", "areas"):
        assert set(seen[kind]) == set(doc_examples[kind]), kind
    assert set(seen["entity_added"]["entity"]) == set(doc_examples["entity_added"]["entity"])
    assert set(seen["device_updated"]["device"]) == set(doc_examples["device_updated"]["device"])


def test_a_changed_state_reaches_a_subscribed_client_once(bus):
    bus.announce("switch_output")
    client = bus.connect()
    received(client)

    bus.publish(OUT1, {"state": "ON"})
    bus.publish(OUT1, {"state": "ON"})
    assert received(client) == [
        {"type": "state", "entity": bus.entity_id("switch_output"), "state": {"on": True}, "available": True},
    ]
    bus.publish(OUT1, {"state": "OFF"})
    assert [m["state"] for m in received(client)] == [{"on": False}]


def test_a_state_seen_by_no_client_is_not_hidden_from_the_next(bus):
    bus.announce("switch_output")
    first = bus.connect()
    bus.publish(OUT1, {"state": "ON"})
    bus.native.clients.discard(first)
    bus.publish(OUT1, {"state": "OFF"})                     # nobody listening

    second = bus.connect()
    (snapshot,) = received(second)
    assert _entity(snapshot, bus.entity_id("switch_output"))["state"] == {"on": False}
    bus.publish(OUT1, {"state": "ON"})
    assert [m["state"] for m in received(second)] == [{"on": True}]


def test_an_unchanged_modbus_poll_sends_nothing(bus):
    bus.announce("modbus_sensor")
    bus.publish(SDM_STATE, "online", retain=True)
    client = bus.connect()
    received(client)

    bus.publish(SDM, {"voltage_phase1": 230.456, "current_phase1": 1.0})
    assert [m["state"] for m in received(client)] == [{"value": 230.46}]
    bus.publish(SDM, {"voltage_phase1": 230.456, "current_phase1": 1.0})
    bus.publish(SDM, {"voltage_phase1": 230.459, "current_phase1": 2.0})   # rounds to the same value
    assert received(client) == []


def test_one_modbus_block_updates_every_entity_on_it_parsing_once(bus, monkeypatch):
    sensor = bus.profile["modbus_sensor"][2]
    current = dict(sensor, unique_id=sensor["unique_id"] + "_current",
                   value_template="{{ value_json.current_phase1 | round(1) }}")
    bus.announce("modbus_sensor")
    bus.publish("homeassistant/sensor/blk_test01/sdm_currentphase1/config", current, retain=True)
    bus.publish(SDM_STATE, "online", retain=True)
    client = bus.connect()
    received(client)

    block = '{"voltage_phase1": 230.0, "current_phase1": 1.23}'
    parses = []
    real_loads = json.loads
    monkeypatch.setattr(json, "loads", lambda text, *a, **k: parses.append(text) or real_loads(text, *a, **k))
    bus.publish(SDM, block)
    monkeypatch.undo()

    assert parses.count(block) == 1
    assert {m["entity"]: m["state"]["value"] for m in received(client)} == {
        sensor["unique_id"]: 230, current["unique_id"]: 1.2,
    }


def test_a_cover_position_and_tilt_share_one_topic(bus):
    bus.announce("cover_tilt")
    client = bus.connect()
    received(client)

    bus.publish("boneio/blk_test01/cover/c2/state", "open")
    bus.publish("boneio/blk_test01/cover/c2/pos", '{"position": 40, "tilt": 70}')
    assert received(client)[-1]["state"] == {"state": "open", "position": 40, "tilt": 70}
    bus.publish("boneio/blk_test01/cover/c2/pos", '{"position": 40, "tilt": 75}')
    assert [m["state"] for m in received(client)] == [{"state": "open", "position": 40, "tilt": 75}]


def test_a_modbus_device_going_offline_makes_its_entities_unavailable(bus):
    bus.announce("modbus_sensor")
    bus.announce("modbus_polling")
    client = bus.connect()
    (snapshot,) = received(client)
    assert _entity(snapshot, bus.entity_id("modbus_sensor"))["available"] is False   # not heard from yet

    bus.publish(SDM_STATE, "online", retain=True)
    assert [(m["entity"], m["available"]) for m in received(client)] == [(bus.entity_id("modbus_sensor"), True)]
    bus.publish(SDM_STATE, "offline", retain=True)
    assert [m["available"] for m in received(client)] == [False]


def test_a_new_entity_brings_its_device_then_itself_then_its_state(bus):
    client = bus.connect()
    received(client)
    bus.publish("boneio/blk_test01/can_output/can_s1_led1", '{"state": "ON", "brightness": 65535}', retain=True)
    bus.announce("can_output_led")

    messages = received(client)
    assert _types(messages) == ["device_updated", "device_updated", "entity_added", "state"]
    assert [m["device"]["id"] for m in messages[:2]] == ["blk_test01_can_s1", "blk_test01_can_s1_led1"]
    assert messages[0]["device"]["model"] == "boneIO Black"
    assert messages[3]["state"] == {"on": True, "brightness": 255}

    bus.announce("can_cover_tilt")                         # the slave is known: only the cover's own device
    assert [m.get("device", {}).get("id") for m in received(client) if m["type"] == "device_updated"] == [
        "blk_test01_can_s1_blind",
    ]


def test_a_re_announced_identical_entity_sends_nothing(bus):
    client = bus.connect()
    bus.announce("switch_output")
    bus.announce("duration")
    received(client)

    bus.announce("switch_output")
    bus.announce("duration")
    assert received(client) == []


def test_a_child_device_is_named_after_its_main_entity(bus):
    client = bus.connect()
    bus.announce("duration")
    bus.announce("switch_output")
    names = [m["device"]["name"] for m in received(client) if m["type"] == "device_updated"]
    assert names == ["Out 1 Duration", "Out 1"]
    (snapshot,) = received(bus.connect())
    assert {d["id"]: d["name"] for d in snapshot["devices"]}["blk_test01_output_out1"] == "Out 1"


def test_a_renamed_entity_is_updated(bus):
    bus.announce("switch_output")
    client = bus.connect()
    received(client)

    bus.announce("switch_output", dict(bus.profile["switch_output"][2], name="Hall light"))
    messages = received(client)
    assert _types(messages) == ["device_updated", "entity_updated"]
    assert messages[0]["device"]["name"] == messages[1]["entity"]["name"] == "Hall light"


def test_a_payload_changed_after_publishing_changes_nothing_kept(bus):
    payload = dict(bus.profile["switch_output"][2])
    bus.announce("switch_output", payload)
    state = {"state": "ON"}
    bus.publish(OUT1, state, retain=True)
    payload["name"] = "Changed"
    state["state"] = "OFF"

    (snapshot,) = received(bus.connect())
    entity = _entity(snapshot, bus.entity_id("switch_output"))
    assert (entity["name"], entity["state"]) == ("Out 1", {"on": True})


def test_a_renamed_area_sends_areas(bus, helper):
    bus.announce("cover_tilt")
    client = bus.connect()
    received(client)

    helper.set_areas([{"id": "salon", "name": "Living room"}, {"id": "attic", "name": "Attic"}])
    bus.announce("cover_tilt")                             # refresh_area_discovery announces again
    assert received(client) == [{"type": "areas", "areas": [
        {"id": "salon", "name": "Living room"}, {"id": "attic", "name": "Attic"},
    ]}]
    bus.announce("cover_tilt")
    assert received(client) == []


def test_an_input_click_is_an_event_with_its_duration(bus):
    bus.announce("event_input")
    client = bus.connect()
    received(client)

    bus.publish("boneio/blk_test01/input/in1", json.dumps({"event_type": "long", "duration": 1.2}))
    bus.publish("boneio/blk_test01/input/in1", {"event_type": "single"})
    assert received(client) == [
        {"type": "event", "entity": bus.entity_id("event_input"), "event_type": "long",
         "attributes": {"duration": 1.2}},
        {"type": "event", "entity": bus.entity_id("event_input"), "event_type": "single", "attributes": {}},
    ]


def test_an_event_the_entity_does_not_list_or_cannot_be_read_is_dropped(bus):
    bus.announce("event_input")
    client = bus.connect()
    received(client)
    for payload in ('{"event_type": "triple"}', "not json", '["single"]', '{"duration": 1}'):
        bus.publish("boneio/blk_test01/input/in1", payload)
    assert received(client) == []


def test_an_input_without_an_entity_sends_no_event(bus):
    client = bus.connect()
    received(client)
    bus.publish("boneio/blk_test01/input/in9", '{"event_type": "single"}')
    assert received(client) == []


def test_an_input_on_a_can_input_module_fires_its_events(bus):
    bus.announce("can_module_input")
    client = bus.connect()
    received(client)
    bus.publish("boneio/blk_test01/input/cim1_in1", '{"event_type": "double"}')
    assert received(client) == [{"type": "event", "entity": bus.entity_id("can_module_input"),
                                 "event_type": "double", "attributes": {}}]


def test_an_event_is_never_replayed_in_a_snapshot(bus):
    topic = "boneio/blk_test01/input/in1"
    bus.publish(topic, '{"event_type": "single"}', retain=True)   # before its discovery
    bus.announce("event_input")
    bus.publish(topic, '{"event_type": "double"}', retain=True)   # after it

    client = bus.connect()
    (snapshot,) = received(client)
    assert _entity(snapshot, bus.entity_id("event_input"))["state"] is None
    assert received(client) == []
    assert topic not in bus.native._last


def test_an_irrigation_and_a_security_event_come_from_the_bus(bus):
    bus.announce("irrigation_event")
    bus.announce("security_event")
    client = bus.connect()
    received(client)

    bus.publish("boneio/blk_test01/irrigation/garden/event", json.dumps({"event_type": "cycle_complete", "zone": 2}))
    bus.publish("boneio/blk_test01/security/event", json.dumps({"event_type": "api_key_created", "name": "ha"}))
    assert [(m["entity"], m["event_type"], m["attributes"]) for m in received(client)] == [
        (bus.entity_id("irrigation_event"), "cycle_complete", {"zone": 2}),
        (bus.entity_id("security_event"), "api_key_created", {"name": "ha"}),
    ]


def test_a_filtered_client_hears_only_its_entities(bus):
    bus.announce("switch_output")
    bus.announce("cover_tilt")
    bus.announce("event_input")
    switch = bus.entity_id("switch_output")
    everyone, only_switch = bus.connect(), bus.connect([switch, "not_an_entity"])

    (snapshot,) = received(only_switch)
    assert [e["id"] for e in snapshot["entities"]] == [switch]
    assert [d["id"] for d in snapshot["devices"]] == ["blk_test01", "blk_test01_output_out1"]
    received(everyone)

    bus.publish(OUT1, {"state": "ON"})
    bus.publish("boneio/blk_test01/cover/c2/state", "open")
    bus.publish("boneio/blk_test01/input/in1", '{"event_type": "single"}')
    bus.announce("valve_output")
    assert [m.get("entity") for m in received(only_switch)] == [None, switch]          # device_updated, its state
    assert _types(received(everyone)) == ["event", "device_updated", "entity_added", "state", "state", "state"]

    bus.native.subscribe(only_switch, None)                # a new subscribe replaces the filter
    (snapshot,) = received(only_switch)
    assert len(snapshot["entities"]) == 4


async def test_a_command_reaches_the_manager_once_and_comes_back_as_state(bus, monkeypatch):
    bus.announce("switch_output")
    client = bus.connect()
    received(client)
    published = []
    monkeypatch.setattr(bus.local, "send_message", lambda *a, **k: published.append(a))

    await bus.native.command(A_KEY, bus.entity_id("switch_output"), "toggle", {})

    assert bus.manager.receive_message.await_args == call("boneio/blk_test01/cmd/output/out1/set", "TOGGLE")
    assert bus.manager.receive_message.await_count == 1
    assert published == []                                 # handed to the controller, never published
    bus.publish(OUT1, {"state": "ON"})                     # the output answers as it does
    assert [m["state"] for m in received(client)] == [{"on": True}]


async def test_a_command_reaches_a_listener_on_its_topic_as_mqtt_would(bus):
    bus.announce("cover_tilt")
    heard = []

    async def listener(topic, payload):
        heard.append((topic, payload))

    await bus.composite.subscribe_and_listen("boneio/blk_test01/cmd/cover/c2/set", listener)
    await bus.native.command(A_KEY, bus.entity_id("cover_tilt"), "tilt_step_open", {})

    assert heard == [("boneio/blk_test01/cmd/cover/c2/set", "TILT_STEP_OPEN")]
    bus.manager.receive_message.assert_not_awaited()       # claimed by the listener, as over MQTT


async def test_a_command_on_an_unknown_entity_is_a_key_error(bus):
    bus.announce("adc")
    with pytest.raises(KeyError):
        await bus.native.command(A_KEY, "boneio_blk_test01_nothing", "turn_on", {})
    with pytest.raises(CommandError) as err:
        await bus.native.command(A_KEY, bus.entity_id("adc"), "turn_on", {})
    assert err.value.code == "unsupported_command"
    bus.manager.receive_message.assert_not_awaited()


def test_a_slow_client_queue_overflows_and_says_so(bus, monkeypatch):
    monkeypatch.setattr(bus_module, "MAX_QUEUE", 3)
    bus.announce("event_input")
    client = bus.connect()                                 # the snapshot is one
    for _ in range(2):
        bus.publish("boneio/blk_test01/input/in1", '{"event_type": "single"}')
    assert not client.overflowed
    for _ in range(5):
        bus.publish("boneio/blk_test01/input/in1", '{"event_type": "single"}')
    assert client.overflowed and len(client.queue) == 3


def test_states_coalesce_but_events_do_not(bus):
    bus.announce("switch_output")
    bus.announce("event_input")
    client = bus.connect()
    received(client)

    for state in ("ON", "OFF", "ON"):
        bus.publish(OUT1, {"state": state})
        bus.publish("boneio/blk_test01/input/in1", '{"event_type": "single"}')
    assert client.wake.is_set()
    messages = received(client)
    assert _types(messages) == ["event", "event", "event", "state"]
    assert messages[-1]["state"] == {"on": True}
    assert not client.wake.is_set()


def test_a_new_subscribe_starts_from_a_snapshot_but_keeps_results(bus):
    bus.announce("switch_output")
    bus.announce("event_input")
    client = bus.connect()
    bus.publish(OUT1, {"state": "ON"})
    bus.publish("boneio/blk_test01/input/in1", '{"event_type": "single"}')
    client.push(bus_module.serialize({"type": "result", "id": 1, "ok": True}))

    bus.native.subscribe(client, None)
    assert _types(received(client)) == ["snapshot", "result"]


def test_the_snapshot_and_subscribe_agree(bus):
    for name in ("switch_output", "light_output", "modbus_sensor", "cover_tilt"):
        bus.announce(name)
    bus.publish(OUT1, {"state": "ON"}, retain=True)
    bus.publish(SDM, {"voltage_phase1": 230.1})

    (whole,) = received(bus.connect())
    assert bus.native.snapshot() == whole
    wanted = [bus.entity_id("switch_output"), bus.entity_id("modbus_sensor")]
    (part,) = received(bus.connect(wanted))
    assert bus.native.snapshot(wanted) == part
    assert [e["id"] for e in part["entities"]] == wanted


@pytest.mark.parametrize("connected", [False, True])
def test_a_snapshot_taken_for_someone_else_changes_nothing_clients_are_told(bus, connected):
    bus.announce("switch_output")
    client = bus.connect()
    received(client)
    if not connected:
        bus.native.clients.discard(client)
    bus.publish(OUT1, {"state": "ON"})            # told to the client only if it is still there
    received(client)
    told = dict(bus.native._sent)

    bus.native.snapshot()
    assert bus.native._sent == told
    bus.native.clients.add(client)
    bus.publish(OUT1, {"state": "ON"})
    assert received(client) == ([] if connected else [
        {"type": "state", "entity": bus.entity_id("switch_output"), "state": {"on": True}, "available": True},
    ])


def test_a_client_that_has_not_subscribed_hears_nothing_of_the_stream(bus):
    bus.announce("switch_output")
    client = Client()
    bus.native.clients.add(client)
    bus.publish(OUT1, {"state": "ON"})
    bus.announce("cover_tilt")
    assert received(client) == []


def test_a_foreign_controller_s_discovery_is_ignored(bus):
    client = bus.connect()
    received(client)
    payload = dict(bus.profile["switch_output"][2], unique_id="boneio_blk_other_outputout1")
    bus.publish("homeassistant/switch/blk_other/out1/config", payload, retain=True)
    bus.publish("homeassistant/switch/blk_test01/out1/state", "x", retain=True)
    assert received(client) == []
    (snapshot,) = received(bus.connect())
    assert snapshot["entities"] == []


def test_an_entity_the_api_does_not_offer_is_skipped_quietly(bus, caplog):
    client = bus.connect()
    received(client)
    bus.announce("modbus_text")
    bus.announce("remote_output")
    bad = dict(bus.profile["adc"][2], value_template="{{ value | float }}")
    for _ in range(2):
        bus.announce("adc", bad)
    assert received(client) == []
    warnings = [r.getMessage() for r in caplog.records if r.name == bus_module.__name__ and r.levelname == "WARNING"]
    assert len(warnings) == 1 and bus.entity_id("adc") in warnings[0]


async def test_the_bus_never_claims_a_broker_and_never_publishes(bus, helper, monkeypatch):
    native = NativeApiBus(helper)
    assert native.state is False
    from boneio.core.messaging.composite import CompositeMessageBus

    alone = CompositeMessageBus()
    alone.add_bus(native)
    assert alone.state is False                            # a controller without MQTT or local bus stays "down"
    assert bus.composite.state is True                     # the local bus decides, as before
    await native.start_client()                            # returns at once
    await native.wait_until_subscribed()

    async def listener(topic, payload):
        raise AssertionError("delivered by the native bus")

    await native.subscribe_and_listen("boneio/#", listener, retain_aware=True)
    await native.deliver("boneio/blk_test01/cmd/output/out1/set", "ON")
    await native.unsubscribe_and_stop_listen("boneio/#", listener)

    published = []
    monkeypatch.setattr(bus.local, "send_message", lambda *a, **k: published.append(a))
    bus.native.send_message(bus.discovery_topic("switch_output"), bus.profile["switch_output"][2], retain=True)
    bus.native.send_message(OUT1, {"state": "ON"}, retain=True)
    assert published == []


async def test_shutting_down_tells_every_client_to_close(bus):
    first, second = bus.connect(), Client()
    bus.native.clients.add(second)
    await bus.composite.announce_offline()
    assert first.closing and second.closing
    assert first.wake.is_set() and second.wake.is_set()


def test_a_state_change_carries_the_cause_it_was_announced_in(bus):
    bus.announce("switch_output")
    client = bus.connect()
    received(client)

    with caused("panel"):
        bus.publish(OUT1, {"state": "ON"})
        seq = bus.native.last_cause(bus.entity_id("switch_output"))["seq"]
        bus.publish(OUT1, {"state": "ON"})
    (first,) = received(client)
    bus.publish(OUT1, {"state": "OFF"})
    (second,) = received(client)
    assert first["cause"] == {"kind": "panel", "seq": seq}
    assert "cause" not in second


def test_a_snapshot_never_has_a_cause(bus):
    bus.announce("switch_output")
    with caused("panel"):
        bus.publish(OUT1, {"state": "ON"})
    client = bus.connect()
    assert "cause" not in json.dumps(received(client))


def test_an_input_event_has_the_number_of_the_input_cause_only(bus):
    bus.announce("event_input")
    client = bus.connect()
    received(client)
    topic = "boneio/blk_test01/input/in1"

    with caused("input", id="in1"):
        bus.publish(topic, {"event_type": "single"})
        seq = current()["seq"]
    with caused("panel"):
        bus.publish(topic, {"event_type": "single"})
    bus.publish(topic, {"event_type": "single"})
    with_seq, other, none = received(client)
    assert with_seq["seq"] == seq
    assert "seq" not in other and "seq" not in none


def test_last_cause_follows_the_last_change_with_no_client_connected(bus):
    bus.announce("switch_output")
    entity = bus.entity_id("switch_output")
    assert bus.native.last_cause(entity) is None
    with caused("api"):
        bus.publish(OUT1, {"state": "ON"})
    assert bus.native.last_cause(entity)["kind"] == "api"
    bus.publish(OUT1, {"state": "OFF"})
    assert bus.native.last_cause(entity) is None


def test_without_a_client_an_unchanged_payload_does_not_get_a_cause(bus):
    bus.announce("switch_output")
    entity = bus.entity_id("switch_output")
    bus.publish(OUT1, {"state": "OFF"})
    bus.publish(OUT1, {"state": "ON"})
    with caused("api"):
        bus.publish(OUT1, {"state": "ON"})
    assert bus.native.last_cause(entity) is None


def test_without_a_client_the_cause_follows_the_published_payload(bus):
    bus.announce("switch_output")
    entity = bus.entity_id("switch_output")
    bus.publish(OUT1, {"state": "OFF"})
    with caused("panel"):
        bus.publish(OUT1, {"state": "ON"})
    assert bus.native.last_cause(entity)["kind"] == "panel"
    bus.publish(OUT1, {"state": "OFF"})
    assert bus.native.last_cause(entity) is None


def test_last_cause_is_a_copy(bus):
    bus.announce("switch_output")
    entity = bus.entity_id("switch_output")
    with caused("panel"):
        bus.publish(OUT1, {"state": "ON"})
    bus.native.last_cause(entity)["kind"] = "api"
    assert bus.native.last_cause(entity)["kind"] == "panel"


def test_a_client_joining_after_changes_without_one_hears_the_next_change_once(bus):
    bus.announce("switch_output")
    bus.publish(OUT1, {"state": "ON"})
    client = bus.connect()
    received(client)
    bus.publish(OUT1, {"state": "OFF"})
    assert [m["state"] for m in received(client)] == [{"on": False}]

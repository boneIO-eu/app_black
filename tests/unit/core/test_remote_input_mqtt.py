"""Tests for remote inputs carried over MQTT.

The schema advertised `remote_source: mqtt` long before anything implemented
it: the input was created and then nothing ever changed its state, which in
Home Assistant looks like a sensor stuck at "released" rather than a missing
feature. These cover the implementation and the refusal that replaced the
other half of that promise.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from boneio.components.input.remote.mqtt import MqttBinarySensorInput
from boneio.core.events import EventBus
from boneio.core.manager.inputs import InputManager
from boneio.core.manager.manager import Manager
from boneio.core.remote.base import RemoteDeviceType
from boneio.core.remote.mqtt import MQTTRemoteDevice
from boneio.models.control import InputEvent, InputState


def make_input(mode: str = "binary_sensor", inverted: bool = False, topic: str = "peer/input/in_01", **fields):
    return MqttBinarySensorInput(
        device_id="peer",
        sensor_id="in_01",
        topic=topic,
        id="peer_in01",
        name="Peer IN 01",
        event_bus=MagicMock(),
        actions={},
        mode=mode,
        inverted=inverted,
        **fields,
    )


# ── reading a payload ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "payload",
    ["ON", "on", "true", "1", "pressed", "open", " ON ", '"ON"'],
)
def test_payloads_that_mean_on(payload):
    """Three vocabularies at once: boneIO says pressed, ESPHome says ON, and
    everything else says true."""
    assert MqttBinarySensorInput.parse_state(payload) is True


@pytest.mark.parametrize("payload", ["OFF", "off", "false", "0", "released", "closed"])
def test_payloads_that_mean_off(payload):
    assert MqttBinarySensorInput.parse_state(payload) is False


@pytest.mark.parametrize("payload", ["", "maybe", "17", "{}", None])
def test_a_payload_that_means_nothing_is_not_guessed_at(payload):
    """None, not False. A wrong guess here silently drives a relay."""
    assert MqttBinarySensorInput.parse_state(payload) is None


@pytest.mark.parametrize("retained", [True, False])
@pytest.mark.parametrize("inverted", [True, False])
@pytest.mark.parametrize("mode", ["event", "binary_sensor"])
@pytest.mark.parametrize(
    "words",
    [{}, {"payload_on": "pressed"}, {"payload_off": "released"}, {"payload_on": "pressed", "payload_off": "released"},
     {"value_key": "state", "payload_on": "pressed"}],
)
@pytest.mark.asyncio
async def test_a_state_taken_back_is_no_change(words, mode, inverted, retained, caplog):
    """A controller that stops publishing empties its input topics: nothing may happen here, nor be logged."""
    remote = make_input(mode, inverted, topic="boneio/peer/input/in_01", **words)
    await remote.on_mqtt_message(remote.topic, '{"state": "pressed"}' if "value_key" in words else "pressed")
    before = remote._level
    remote.press_callback = remote._feed_detector = MagicMock()
    for payload in ("", " "):
        await remote.on_mqtt_message(remote.topic, payload, retained=retained)
    remote.press_callback.assert_not_called()
    assert remote._level is before
    assert not caplog.records


@pytest.mark.parametrize(
    ("words", "pressed", "topic"),
    [
        # Another device: whatever is not its word for on is off, and the other way round.
        ({"payload_on": "x"}, "x", "bell/state"),
        ({"payload_on": "x"}, "x", "peer/input/in_01"),
        ({"payload_on": "x"}, "x", "boneio/peer/input/in_01/raw"),
        ({"payload_off": "x"}, "", "bell/state"),
        # An empty word given: an empty message is one the device sends.
        ({"payload_on": "x", "payload_off": ""}, "x", "boneio/peer/input/in_01"),
        ({"payload_on": "", "payload_off": "x"}, "", "boneio/peer/input/in_01"),
    ],
)
@pytest.mark.asyncio
async def test_an_empty_message_of_another_device_is_a_state(words, pressed, topic):
    released = "" if pressed else "x"
    remote = make_input(topic=topic, **words)
    seen: list = []
    remote.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(click_type)
    for payload in (pressed, released, pressed):
        await remote.on_mqtt_message(topic, payload)
    assert seen == ["pressed", "released", "pressed"]

    remote = make_input("event", topic=topic, **words)
    remote._detector = MagicMock()
    for payload in (pressed, released, pressed):
        await remote.on_mqtt_message(topic, payload)
    fed = [call.kwargs["is_pressed"] for call in remote._detector.handle_raw_state.call_args_list]
    assert fed == [True, False, True]


@pytest.mark.asyncio
async def test_an_empty_message_without_words_on_another_topic_is_told_as_unreadable(caplog):
    remote = make_input(topic="bell/state")
    await remote.on_mqtt_message(remote.topic, "on")
    await remote.on_mqtt_message(remote.topic, "")
    assert remote.is_active is True and "cannot read" in caplog.text


# ── binary sensor mode ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_state_message_moves_the_input():
    remote = make_input()
    seen: list = []
    remote.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(click_type)

    await remote.on_mqtt_message("peer/input/in_01", "pressed")
    assert seen == ["pressed"]
    assert remote.is_active is True

    await remote.on_mqtt_message("peer/input/in_01", "released")
    assert seen == ["pressed", "released"]
    assert remote.is_active is False


@pytest.mark.asyncio
async def test_a_repeated_state_does_not_rerun_actions():
    """Many devices publish their state on a timer; only a change is an event."""
    remote = make_input()
    seen: list = []
    remote.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(click_type)

    for payload in ("ON", "ON", "on", "OFF", "OFF", "ON"):
        await remote.on_mqtt_message("peer/input/in_01", payload)
    assert seen == ["pressed", "released", "pressed"]


@pytest.mark.asyncio
async def test_the_first_live_state_runs_actions_even_if_off():
    remote = make_input()
    seen: list = []
    remote.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(click_type)

    await remote.on_mqtt_message("peer/input/in_01", "OFF")
    assert seen == ["released"]


@pytest.mark.asyncio
async def test_a_repeated_state_is_not_a_new_press_in_event_mode():
    """The click detector takes a second `pressed` as a new press."""
    remote = make_input(mode="event")
    remote._detector = MagicMock()

    for payload in ("ON", "ON", "OFF", "OFF"):
        await remote.on_mqtt_message("peer/input/in_01", payload)
    assert [c.kwargs["is_pressed"] for c in remote._detector.handle_raw_state.call_args_list] == [True, False]


@pytest.mark.asyncio
async def test_repeated_click_events_all_pass_through():
    """A click is an event, not a state: two singles are two clicks."""
    remote = make_input(mode="event")
    seen: list = []
    remote.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(click_type)

    await remote.on_mqtt_message("peer/input/in_01", '{"event_type": "single"}')
    await remote.on_mqtt_message("peer/input/in_01", '{"event_type": "single"}')
    assert seen == ["single", "single"]


@pytest.mark.asyncio
async def test_inversion_is_applied():
    remote = make_input(inverted=True)
    seen: list = []
    remote.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(click_type)

    await remote.on_mqtt_message("peer/input/in_01", "ON")
    assert seen == ["released"]


@pytest.mark.asyncio
async def test_an_unreadable_payload_leaves_the_state_alone(caplog):
    remote = make_input()
    seen: list = []
    remote.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(click_type)

    with caplog.at_level("WARNING"):
        await remote.on_mqtt_message("peer/input/in_01", "banana")
    assert seen == []
    assert any("cannot read" in record.message for record in caplog.records)


# ── retained replays ─────────────────────────────────────────────────────
#
# A peer's binary sensor topics are retained (issue #70), so the broker replays
# them on every subscribe — every reconnect. That is the state, not a change.


@pytest.mark.asyncio
async def test_a_retained_state_is_taken_without_running_actions():
    remote = make_input()
    seen: list = []
    remote.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(
        (click_type, publish_only)
    )

    await remote.on_mqtt_message("peer/input/in_01", "pressed", retained=True)
    assert seen == [("pressed", True)]
    assert remote.is_active is True


@pytest.mark.asyncio
async def test_a_live_state_still_runs_actions():
    remote = make_input()
    seen: list = []
    remote.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(
        (click_type, publish_only)
    )

    await remote.on_mqtt_message("peer/input/in_01", "pressed", retained=False)
    assert seen == [("pressed", False)]


@pytest.mark.asyncio
async def test_a_retained_state_then_the_same_live_state_runs_nothing():
    remote = make_input()
    seen: list = []
    remote.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(
        (click_type, publish_only)
    )

    await remote.on_mqtt_message("peer/input/in_01", "pressed", retained=True)
    await remote.on_mqtt_message("peer/input/in_01", "pressed")
    assert seen == [("pressed", True)]
    await remote.on_mqtt_message("peer/input/in_01", "released")
    assert seen == [("pressed", True), ("released", False)]


@pytest.mark.asyncio
async def test_a_retained_publish_only_event_skips_actions_on_the_bus():
    """The flag has to reach the EventBus: that is where actions are skipped."""
    remote = make_input()
    await remote.on_mqtt_message("peer/input/in_01", "pressed", retained=True)
    await asyncio.sleep(0)
    event = remote._event_bus.trigger_event.call_args.args[0]
    assert event.click_type == "pressed"
    assert event.publish_only is True


@pytest.mark.asyncio
async def test_a_retained_state_does_not_reach_the_click_detector():
    """A lone replayed `pressed` with no release would become a long press."""
    remote = make_input(mode="event")
    remote._detector = MagicMock()
    remote.press_callback = MagicMock()

    await remote.on_mqtt_message("peer/input/in_01", "pressed", retained=True)
    await remote.on_mqtt_message("peer/input/in_01", '{"event_type": "single"}', retained=True)
    remote._detector.handle_raw_state.assert_not_called()
    remote.press_callback.assert_not_called()


# ── event mode ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_click_event_is_passed_through():
    """A boneIO event input publishes a click it has already classified. Feeding
    that through the local detector would try to re-derive it from a press this
    side never saw."""
    remote = make_input(mode="event")
    seen: list = []
    remote.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(click_type)

    await remote.on_mqtt_message("peer/input/in_01", '{"event_type": "double"}')
    assert seen == ["double"]


@pytest.mark.asyncio
async def test_a_click_event_in_binary_mode_is_ignored(caplog):
    remote = make_input(mode="binary_sensor")
    seen: list = []
    remote.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(click_type)

    with caplog.at_level("DEBUG"):
        await remote.on_mqtt_message("peer/input/in_01", '{"event_type": "single"}')
    assert seen == []


@pytest.mark.asyncio
async def test_malformed_json_falls_through_to_the_state_parser(caplog):
    """Not every payload starting with a brace is a click, and dropping the
    message outright would hide a device publishing something unexpected."""
    remote = make_input()
    with caplog.at_level("WARNING"):
        await remote.on_mqtt_message("peer/input/in_01", "{not json")
    assert remote.is_active is False
    assert any("cannot read" in record.message for record in caplog.records)


# ── a JSON field and the device's own on/off words ───────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fields", "payload", "expected"),
    [
        # value_key: a field of a JSON object; dots go deeper, a number indexes a list.
        ({"value_key": "val"}, '{"val":1,"tmp":0}', True),
        ({"value_key": "val"}, '{"val":0,"tmp":0}', False),
        ({"value_key": "tmp"}, '{"val":0,"tmp":1}', True),
        ({"value_key": "status.zones.1"}, '{"status":{"zones":[0,1]}}', True),
        ({"value_key": "zones.0"}, '{"zones":[0,3]}', False),
        ({"value_key": "a.0"}, '{"a":{"0":"on"}}', True),  # a dict keeps "0" as a key
        # Missing field, index out of range, not JSON: the state stays.
        ({"value_key": "val"}, '{"tmp":1}', None),
        ({"value_key": "zones.5"}, '{"zones":[0,1]}', None),
        ({"value_key": "zones.x"}, '{"zones":[0,1]}', None),
        ({"value_key": "val"}, "1", None),
        ({"value_key": "val"}, "{not json", None),
        # The value as text: bools as true/false, a whole float without .0.
        ({"value_key": "ok"}, '{"ok":true}', True),
        ({"value_key": "ok"}, '{"ok":false}', False),
        ({"value_key": "val", "payload_on": "1"}, '{"val":1.0}', True),
        ({"value_key": "val", "payload_on": "true"}, '{"val":true}', True),
        ({"value_key": "val", "payload_on": "2.5"}, '{"val":2.5}', True),
        # Only payload_on: equal is on, anything else off.
        ({"payload_on": "triggered"}, "triggered", True),
        ({"payload_on": "triggered"}, " TRIGGERED ", True),
        ({"payload_on": "triggered"}, "armed_away", False),
        # Only payload_off: equal is off, anything else on.
        ({"payload_off": "disarmed"}, "disarmed", False),
        ({"payload_off": "disarmed"}, "armed_night", True),
        ({"payload_off": "Disarmed"}, "pending", True),
        # Both: one of them, or the state stays.
        ({"payload_on": "armed_away", "payload_off": "disarmed"}, "armed_away", True),
        ({"payload_on": "armed_away", "payload_off": "disarmed"}, "disarmed", False),
        ({"payload_on": "armed_away", "payload_off": "disarmed"}, "pending", None),
        # An empty word is no word: the usual vocabulary applies.
        ({"payload_on": "", "payload_off": ""}, "ON", True),
        ({"payload_on": ""}, "off", False),
        # Words with a field.
        ({"value_key": "val", "payload_off": "0"}, '{"val":2}', True),
    ],
)
async def test_reading_a_field_and_custom_words(fields, payload, expected):
    remote = make_input(**fields)
    seen: list = []
    remote.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(click_type)

    await remote.on_mqtt_message("n64/c9/in1", payload)
    assert seen == ({True: ["pressed"], False: ["released"], None: []}[expected])


@pytest.mark.asyncio
async def test_a_frame_without_the_field_logs_on_debug_only(caplog):
    """Devices publish such frames on a timer; a warning each time floods the log."""
    remote = make_input(value_key="val")
    with caplog.at_level("DEBUG"):
        await remote.on_mqtt_message("n64/c9/in1", '{"tmp":1}')
        await remote.on_mqtt_message("n64/c9/in1", "online")
    assert remote.is_active is False
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


@pytest.mark.asyncio
async def test_a_json_field_is_not_taken_for_a_click_event():
    """With value_key the message is the device's, not a boneIO click."""
    remote = make_input(mode="event", value_key="state")
    remote._detector = MagicMock()
    seen: list = []
    remote.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(click_type)

    await remote.on_mqtt_message("x/y", '{"event_type":"single","state":"ON"}')
    assert seen == []
    remote._detector.handle_raw_state.assert_called_once_with(is_pressed=True)


@pytest.mark.asyncio
async def test_inversion_applies_after_reading_the_field():
    remote = make_input(inverted=True, value_key="val")
    seen: list = []
    remote.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(click_type)

    await remote.on_mqtt_message("n64/c9/in1", '{"val":1,"tmp":0}')
    assert seen == ["released"]


@pytest.mark.asyncio
async def test_a_cyclic_zone_state_runs_its_actions_once():
    """Ropam publishes part<X> on a timer: the alarm word repeats until it ends."""
    remote = make_input(payload_on="triggered")
    seen: list = []
    remote.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(
        (click_type, publish_only)
    )

    await remote.on_mqtt_message("n64/c9/part1", "armed_away", retained=True)
    for payload in ("armed_away", "triggered", "triggered", "disarmed", "armed_night"):
        await remote.on_mqtt_message("n64/c9/part1", payload)
    assert seen == [("released", True), ("pressed", False), ("released", False)]


def test_the_model_takes_the_fields_and_reads_numbers_as_text():
    from boneio.core.config.models.remote_inputs import SECTION_ADAPTERS

    [entry] = SECTION_ADAPTERS["remote_inputs"].validate_python([{
        "id": "zone", "remote_source": "mqtt", "device_id": "ropam", "input_id": "in1",
        "topic": "n64/c9/in1", "value_key": "val", "payload_on": 1, "payload_off": 0,
    }])
    assert (entry.value_key, entry.payload_on, entry.payload_off) == ("val", "1", "0")


# ── the registrar ────────────────────────────────────────────────────────


def make_registrar(config, device=None):
    from boneio.core.manager.remote_input_registrar import RemoteInputRegistrar

    manager = MagicMock()
    manager.parse_actions.return_value = {}
    registrar = RemoteInputRegistrar(manager=manager)
    inputs: dict = {}
    devices = MagicMock()
    devices.get_device.return_value = device or MagicMock(spec=[])  # no ESPHome callback
    registrar.register_all(inputs, devices, config)
    return registrar, inputs


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("device_type", "topic"),
    [("boneio_black", "boneio/blk_peer/input/in_01"), ("generic", "blk_peer/input/in_01")],
)
async def test_an_mqtt_input_gets_the_peer_topic_by_default(device_type, topic):
    """A boneIO publishes under boneio/<id>, so mirroring one needs no topic at all."""
    device = MQTTRemoteDevice(id="blk_peer", name="Peer", device_type=RemoteDeviceType(device_type))
    registrar, inputs = make_registrar(
        [{"id": "peer_in01", "remote_source": "mqtt", "device_id": "blk_peer", "input_id": "in_01"}], device
    )
    assert inputs["peer_in01"].topic == topic
    assert len(registrar._mqtt_inputs) == 1


@pytest.mark.asyncio
async def test_an_explicit_topic_wins():
    _, inputs = make_registrar(
        [{
            "id": "door", "remote_source": "mqtt", "device_id": "esp",
            "input_id": "door", "topic": "esphome/door/state",
        }]
    )
    assert inputs["door"].topic == "esphome/door/state"


@pytest.mark.asyncio
async def test_the_registrar_passes_the_json_field_and_words():
    _, inputs = make_registrar(
        [{
            "id": "zone", "remote_source": "mqtt", "device_id": "ropam", "input_id": "in1",
            "topic": "n64/c9/in1", "value_key": "val", "payload_off": "0",
        }]
    )
    seen: list = []
    inputs["zone"].press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(click_type)
    await inputs["zone"].on_mqtt_message("n64/c9/in1", '{"val":1,"tmp":0}')
    assert seen == ["pressed"]


@pytest.mark.asyncio
async def test_an_unimplemented_source_is_refused_not_created(caplog):
    """Creating it would put an entity in Home Assistant that never updates,
    which reads as a wiring fault rather than a missing feature."""
    with caplog.at_level("ERROR"):
        _, inputs = make_registrar(
            [{"id": "lox_in", "remote_source": "lox", "device_id": "node1", "input_id": "in_01"}]
        )
    assert inputs == {}
    assert any("not implemented" in record.message for record in caplog.records)


@pytest.mark.asyncio
async def test_start_subscribes_every_mqtt_input():
    registrar, _ = make_registrar(
        [{"id": "peer_in01", "remote_source": "mqtt", "device_id": "blk_peer", "input_id": "in_01"}]
    )
    subscribed: list = []

    async def subscribe(topic, handler, *, retain_aware=False):
        subscribed.append((topic, handler, retain_aware))

    registrar._manager.message_bus.subscribe_and_listen = subscribe
    await registrar.start()
    assert subscribed[0][0] == "blk_peer/input/in_01"
    # Retained replays must be told apart from live changes (issue #70).
    assert subscribed[0][2] is True


@pytest.mark.asyncio
async def test_stop_unsubscribes_so_a_reload_does_not_double_up():
    registrar, _ = make_registrar(
        [{"id": "peer_in01", "remote_source": "mqtt", "device_id": "blk_peer", "input_id": "in_01"}]
    )
    removed: list = []

    async def unsubscribe(topic, owner):
        removed.append(topic)

    registrar._manager.message_bus.unsubscribe_and_stop_listen = unsubscribe
    await registrar.stop()
    assert removed == ["blk_peer/input/in_01"]
    assert registrar._mqtt_inputs == []


@pytest.mark.asyncio
async def test_one_failing_subscription_does_not_stop_the_others(caplog):
    registrar, _ = make_registrar([
        {"id": "a", "remote_source": "mqtt", "device_id": "p", "input_id": "in_01"},
        {"id": "b", "remote_source": "mqtt", "device_id": "p", "input_id": "in_02"},
    ])
    done: list = []

    async def subscribe(topic, handler, *, retain_aware=False):
        if topic.endswith("in_01"):
            raise RuntimeError("broker said no")
        done.append(topic)

    registrar._manager.message_bus.subscribe_and_listen = subscribe
    with caplog.at_level("ERROR"):
        await registrar.start()
    assert done == ["p/input/in_02"]


@pytest.mark.asyncio
async def test_inputs_reading_one_topic_all_get_its_messages():
    """An alarm partition's one topic is both "armed" and "alarm": the message
    bus keeps one listener per topic, so each input subscribing alone left
    only the last one listening."""
    from unittest.mock import AsyncMock

    from boneio.core.messaging.mqtt import MQTTClient

    registrar, inputs = make_registrar([
        {"id": "armed", "remote_source": "mqtt", "device_id": "ropam", "input_id": "part1",
         "topic": "n64/c9/part1", "payload_off": "disarmed"},
        {"id": "alarm", "remote_source": "mqtt", "device_id": "ropam", "input_id": "part1_alarm",
         "topic": "n64/c9/part1", "payload_on": "triggered"},
    ])
    client = MQTTClient.__new__(MQTTClient)
    client._mqtt_energy_listeners = {}
    client._connection_established = False
    client._manager = None
    client.asyncio_client = MagicMock(unsubscribe=AsyncMock())
    registrar._manager.message_bus = client
    armed, alarm = record(inputs["armed"]), record(inputs["alarm"])

    await registrar.start()
    await client.deliver("n64/c9/part1", "triggered")
    assert (armed, alarm) == (["pressed"], ["pressed"])

    await registrar.stop()
    assert client._mqtt_energy_listeners == {}


@pytest.mark.asyncio
async def test_an_input_on_a_gate_s_command_topic_and_the_gate_both_work_across_a_reload():
    """An MQTT input may read a topic another component listens on: here the
    gate cover's own command topic. Neither may take it from the other, and
    a reload of the inputs must not leave the gate deaf."""
    from unittest.mock import AsyncMock

    from boneio.components.template.gate_cover import BoneIOGateCover
    from boneio.core.messaging.mqtt import MQTTClient

    helper = MagicMock(ha_discovery=False, ha_types=[], subscribe_topic="boneio/cmd/+/+/#",
                       cmd_topic_prefix="boneio/cmd/", topic_prefix="boneio", receive_boneio_autodiscovery=False)
    client = MQTTClient(host="localhost", config_helper=helper, port=1883)
    client.subscribe, client.unsubscribe = AsyncMock(), AsyncMock()
    gate = BoneIOGateCover(id="gate", name="Gate", message_bus=client, event_bus=MagicMock(), topic_prefix="boneio")
    gate._cmd_open, gate._cmd_close = AsyncMock(), AsyncMock()
    entry = {"id": "gate_cmd", "remote_source": "mqtt", "device_id": "boneio", "input_id": "gate",
             "topic": "boneio/cmd/cover/gate/set", "payload_on": "OPEN", "payload_off": "CLOSE"}
    registrar, inputs = make_registrar([entry])
    registrar._manager.message_bus = client

    await gate.start()
    await registrar.start()
    await gate.start()  # a reconnect starts it again: still one listener
    seen = record(inputs["gate_cmd"])
    await client.deliver("boneio/cmd/cover/gate/set", "OPEN")
    gate._cmd_open.assert_awaited_once()
    assert seen == ["pressed"]

    # Reconnected: the broker is up, the reload re-registers the input.
    client._connection_established = True
    client.subscribe.reset_mock()
    await registrar.stop()
    client.unsubscribe.assert_not_awaited()  # the gate still listens
    registrar.unregister_all(inputs)
    devices = MagicMock()
    devices.get_device.return_value = MagicMock(spec=[])
    registrar.register_all(inputs, devices, [entry])
    await registrar.start()
    # Subscribed again so the broker replays the retained copy to the new input.
    client.subscribe.assert_awaited_once_with(topics=["boneio/cmd/cover/gate/set"])

    seen = record(inputs["gate_cmd"])
    await client.deliver("boneio/cmd/cover/gate/set", "CLOSE")
    gate._cmd_close.assert_awaited_once()
    gate._cmd_open.assert_awaited_once()
    assert seen == ["released"]

    await gate.stop()
    client.unsubscribe.assert_not_awaited()  # the input still listens
    await registrar.stop()
    client.unsubscribe.assert_awaited_once_with(["boneio/cmd/cover/gate/set"])


@pytest.mark.asyncio
async def test_registering_after_the_broker_connected_still_subscribes():
    """At startup remote inputs register seconds after MQTT connects, so the
    on-connect start() has already run with nothing to subscribe; registering
    must subscribe on its own or the input stays deaf until a reconnect."""
    from boneio.core.manager.manager import Manager
    from boneio.core.manager.remote_input_registrar import RemoteInputRegistrar

    bus_manager = MagicMock()
    bus_manager.parse_actions.return_value = {}
    subscribed: list = []

    async def subscribe(topic, handler, *, retain_aware=False):
        subscribed.append(topic)

    bus_manager.message_bus.subscribe_and_listen = subscribe
    registrar = RemoteInputRegistrar(manager=bus_manager)
    await registrar.start()  # the connect, before anything is registered

    async def no_covers():
        """Nothing to follow."""

    manager = MagicMock()
    manager.remote_devices.follow_covers = manager._follow_output_topics = no_covers
    manager._config_helper.get_config.return_value = {"remote_inputs": [
        {"id": "peer_in01", "remote_source": "mqtt", "device_id": "blk_peer", "input_id": "in_01"}
    ]}
    manager.remote_devices.get_device.return_value = MagicMock(spec=[])
    manager.inputs._remote_registrar = registrar
    manager.canopen = None  # no CAN here
    manager.inputs.register_remote_inputs = lambda devices, config, errors: registrar.register_all(
        {}, devices, config, errors
    )
    await Manager.register_remote_inputs(manager)

    assert subscribed == ["blk_peer/input/in_01"]


# ── a reload of the section ──────────────────────────────────────────────
#
# Saving remote_inputs rebuilds every input. A device that publishes on a timer
# and not retained would otherwise see its next unchanged frame as a change and
# run the actions again: "I saved the config and the lights came on".

ZONE = {
    "id": "zone", "remote_source": "mqtt", "device_id": "ropam", "input_id": "part1",
    "topic": "n64/c9/part1", "payload_off": "disarmed",
}


async def reload(registrar, inputs, config):
    """As Manager._reload_remote_inputs does it."""
    from unittest.mock import AsyncMock

    registrar._manager.message_bus.unsubscribe_and_stop_listen = AsyncMock()
    await registrar.stop()
    registrar.unregister_all(inputs)
    devices = MagicMock()
    devices.get_device.return_value = MagicMock(spec=[])
    registrar.register_all(inputs, devices, config)


def record(remote) -> list:
    seen: list = []
    remote.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(click_type)
    return seen


@pytest.mark.asyncio
async def test_a_reload_keeps_the_state_and_an_unchanged_frame_runs_nothing():
    registrar, inputs = make_registrar([ZONE])
    await inputs["zone"].on_mqtt_message("n64/c9/part1", "armed_away")
    await asyncio.sleep(0)
    assert inputs["zone"].last_state == "pressed"

    await reload(registrar, inputs, [ZONE])
    rebuilt = inputs["zone"]
    assert rebuilt.is_active is True  # conditions read the right state at once
    assert rebuilt.last_state == "pressed"  # and so does the panel
    seen = record(rebuilt)

    await rebuilt.on_mqtt_message("n64/c9/part1", "armed_away")
    assert seen == []
    await rebuilt.on_mqtt_message("n64/c9/part1", "disarmed")
    assert seen == ["released"]


@pytest.mark.asyncio
async def test_a_button_held_during_a_reload_is_not_held_after_it():
    """Only the new input hears the release: the old one would report a long press for half a minute."""
    button = {"id": "zone", "remote_source": "mqtt", "device_id": "peer", "input_id": "in_01",
              "topic": "peer/input/in_01", "mode": "event", "long_press_duration": 50}
    registrar, inputs = make_registrar([button])
    held = inputs["zone"]
    seen: list = []
    held.press_callback = lambda **press: seen.append(press["click_type"])
    await held.on_mqtt_message("peer/input/in_01", "pressed")
    await asyncio.sleep(0.1)
    assert seen == ["long"]

    await reload(registrar, inputs, [button])
    assert inputs["zone"] is not held
    await inputs["zone"].on_mqtt_message("peer/input/in_01", "released")
    await asyncio.sleep(0.5)
    assert seen == ["long"]


@pytest.mark.asyncio
@pytest.mark.parametrize("presses, told", [(1, "single"), (2, "double")])
async def test_a_click_made_right_before_a_reload_is_told(presses, told):
    """It only waits whether another one follows."""
    button = {"id": "zone", "remote_source": "mqtt", "device_id": "peer", "input_id": "in_01",
              "topic": "peer/input/in_01", "mode": "event"}
    registrar, inputs = make_registrar([button])
    seen: list = []
    clicked = inputs["zone"]
    clicked.press_callback = lambda **press: seen.append(press["click_type"])
    for _ in range(presses):
        await clicked.on_mqtt_message("peer/input/in_01", "pressed")
        await asyncio.sleep(0.03)
        await clicked.on_mqtt_message("peer/input/in_01", "released")
        await asyncio.sleep(0.03)
    await reload(registrar, inputs, [button])
    await asyncio.sleep(0.4)
    assert seen == [told]


@pytest.mark.asyncio
async def test_taking_over_the_state_publishes_and_runs_nothing():
    registrar, inputs = make_registrar([ZONE])
    record(inputs["zone"])
    await inputs["zone"].on_mqtt_message("n64/c9/part1", "armed_away")
    bus = registrar._manager._event_bus
    bus.reset_mock()

    await reload(registrar, inputs, [ZONE])
    await asyncio.sleep(0)
    bus.trigger_event.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"payload_off": "armed_night"}, {"inverted": True}, {"mode": "event"},
                                    {"topic": "n64/c9/part2"}])
async def test_a_reload_that_reads_the_topic_differently_starts_afresh(change):
    registrar, inputs = make_registrar([ZONE])
    record(inputs["zone"])
    await inputs["zone"].on_mqtt_message("n64/c9/part1", "armed_away")

    await reload(registrar, inputs, [{**ZONE, **change}])
    rebuilt = inputs["zone"]
    assert rebuilt.is_active is False
    assert rebuilt._level is None


@pytest.mark.asyncio
async def test_an_entry_removed_and_added_back_starts_afresh():
    """What a removed entry knew is not kept for a later reload."""
    registrar, inputs = make_registrar([ZONE])
    record(inputs["zone"])
    await inputs["zone"].on_mqtt_message("n64/c9/part1", "armed_away")

    await reload(registrar, inputs, [])
    await reload(registrar, inputs, [ZONE])
    assert inputs["zone"]._level is None


@pytest.mark.asyncio
async def test_after_a_start_the_first_frame_still_counts_as_a_change():
    _, inputs = make_registrar([ZONE])
    seen = record(inputs["zone"])
    await inputs["zone"].on_mqtt_message("n64/c9/part1", "armed_away")
    assert seen == ["pressed"]


# ── long presses of another controller ───────────────────────────────────


@pytest.fixture
async def button():
    """An event input on a peer's topic, through the real input manager, event bus and action runner.

    ``await button.told(duration)`` is the peer's report of a long press; ``button.ran`` has what the actions sent.
    """
    manager = Manager.__new__(Manager)
    manager._pending_delayed_actions = {}
    manager.sun, manager.templates, manager._config_helper = None, MagicMock(), MagicMock()
    manager._event_bus = EventBus(asyncio.get_running_loop())
    manager._config_helper.topic_prefix = "boneio/here"
    ran: list = []
    published: list = []
    manager.send_message = lambda topic, payload, retain=False: (
        ran if topic == "run" else published).append(payload)
    manager.inputs = InputManager(manager, [], [])
    await manager._event_bus.start()

    def action(name, **more):
        return {"action": "mqtt", "topic": "run", "action_mqtt_msg": name, **more}

    remote = make_input(mode="event")
    remote._event_bus = manager._event_bus
    remote.set_actions(manager.parse_actions("peer_in01", {
        "long": [action("gate"), action("late", min_duration=1000)], "single": [action("single")]}))
    manager.inputs._inputs[remote.id] = remote

    async def told(*durations):
        for duration in durations:
            payload = {"event_type": "long"} | ({} if duration is None else {"duration": duration})
            await remote.on_mqtt_message("peer/input/in_01", json.dumps(payload))
        await asyncio.sleep(0.02)

    yield SimpleNamespace(told=told, ran=ran, remote=remote, published=published, manager=manager, action=action)
    await manager._event_bus.stop()


async def test_every_long_press_runs_its_action(button):
    """A peer that tells each hold once tells nearly the same duration each time."""
    for duration in (0.4, 0.401, 0.401, 0.4, 0.42):
        await button.told(duration)
        await asyncio.sleep(0.6)                          # let go, and held for 0.4 s again
    assert button.ran == ["gate"] * 5


async def test_a_periodic_long_press_runs_a_plain_action_once(button):
    await button.told(0.4, 0.6, 0.8, 1.0, 1.2, 1.21, 1.21)
    assert button.ran == ["gate", "late"]
    await button.told(0.4, 0.4)                           # let go right after the first report
    assert button.ran == ["gate", "late", "gate"]
    await asyncio.sleep(0.6)
    await button.told(0.4, 0.6)
    await asyncio.sleep(0.6)                              # its last report came late
    await button.told(0.61)
    assert button.ran == ["gate", "late", "gate", "gate"]


async def test_a_long_press_without_a_duration_runs_each_time(button):
    """How long it is held is not known, so the action that waits for a second runs as well."""
    await button.told(None)
    await button.told(None)
    await button.remote.on_mqtt_message("peer/input/in_01", '{"event_type": "single"}')
    await button.told("x")
    assert button.ran == ["gate", "late", "gate", "late", "single", "gate", "late"]


@pytest.mark.parametrize(("later", "runs"), [(19, 1), (21, 2)])
async def test_a_longer_report_far_too_late_is_another_press(button, later, runs):
    """Told once a hold, one press may last a step longer than the last; a stalled report of a hold looks the same."""
    state = InputState(name="x", state="long", type="input", pin="x", timestamp=0.0, boneio_input="")
    for duration, made in ((0.4, 1000.0), (0.551, 1000.151 + later)):
        await button.manager.inputs.handle_input_event(InputEvent(
            entity_id=button.remote.id, click_type="long", duration=duration, state=state, press=0, made=made))
    assert button.ran == ["gate"] * runs


async def test_a_repeating_action_keeps_its_interval(button):
    button.remote.set_actions(button.manager.parse_actions("peer_in01", {
        "long": [button.action("dim", repeat=True, repeat_interval=500)]}))
    await button.told(*(round(0.4 + 0.2 * step, 3) for step in range(9)))      # 0.4 to 2.0 s
    assert button.ran == ["dim"] * 3                      # at 0.4, 1.0 and 1.6 s


@pytest.mark.parametrize(("mode", "published"), [("single", [0.4]), ("periodic", [0.4, 0.6, 0.8])])
async def test_a_hold_is_published_once_unless_the_entry_is_periodic(button, mode, published):
    button.remote._long_press_mqtt_mode = mode
    await button.told(0.4, 0.6, 0.8)
    assert [json.loads(payload)["duration"] for payload in button.published] == published

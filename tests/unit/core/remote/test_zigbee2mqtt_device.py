"""A Zigbee2MQTT bridge on the controller's own broker, as a remote device."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from boneio.core.remote.zigbee2mqtt import Zigbee2MQTTDevice

FIXTURE = Path(__file__).parent / "fixtures" / "z2m_bridge_devices.json"
DEVICES = json.loads(FIXTURE.read_text())

PLUG = "0x00158d0001a2b3c4"
DOUBLE = "0x00158d0001a2b3c5"
BULB = "0x00158d0001a2b3c6"
DOOR = "0x00158d0001a2b3c7"
REMOTE = "0x00158d0001a2b3c9"
CLIMATE = "0x00158d0001a2b3ca"
BLIND = "0x00158d0001a2b3cb"
TRV = "0x00158d0001a2b3cc"
LOCK = "0x00158d0001a2b3cd"


class FakeBus:
    def __init__(self):
        self.listeners = {}
        self.sent = []
        self.gets = []  # state requests, kept apart from commands

    async def subscribe_and_listen(self, topic, callback, *, retain_aware=False):
        self.listeners[topic] = (callback, retain_aware)

    async def unsubscribe_and_stop_listen(self, topic, owner):
        self.listeners.pop(topic, None)

    def send_message(self, topic, payload, retain=False, qos=0):
        if topic.endswith("/get"):
            self.gets.append((topic, json.loads(payload)))
            return
        self.sent.append((topic, json.loads(payload) if isinstance(payload, str) else payload))

    async def feed(self, topic, payload, retained=False):
        callback, _ = self.listeners["zigbee2mqtt/#"]
        if not isinstance(payload, str):
            payload = json.dumps(payload)
        await callback(topic, payload, retained=retained)


@pytest.fixture
def no_get_spacing(monkeypatch):
    monkeypatch.setattr(Zigbee2MQTTDevice, "_GET_INTERVAL", 0)


async def drained(device):
    while device._get_task is not None and not device._get_task.done():
        await asyncio.sleep(0)


@pytest.fixture
async def setup(no_get_spacing):
    bus = FakeBus()
    event_bus = MagicMock()
    device = Zigbee2MQTTDevice(id="zigbee", name="Zigbee", event_bus=event_bus)
    await device.start(bus)
    await bus.feed("zigbee2mqtt/bridge/state", {"state": "online"}, retained=True)
    await bus.feed("zigbee2mqtt/bridge/devices", DEVICES, retained=True)
    yield device, bus, event_bus
    await device.stop()


def renamed(ieee, name):
    return [{**d, "friendly_name": name} if d.get("ieee_address") == ieee else d for d in DEVICES]


async def test_start_subscribes_to_everything_under_the_base_topic_retain_aware():
    bus = FakeBus()
    device = Zigbee2MQTTDevice(id="zigbee", name="Zigbee")
    await device.start(bus)
    assert bus.listeners["zigbee2mqtt/#"][1] is True
    await device.stop()
    assert bus.listeners == {}


@pytest.mark.parametrize("payload", ['{"state":"online"}', "online"])
async def test_bridge_online_in_both_formats(payload):
    bus = FakeBus()
    device = Zigbee2MQTTDevice(id="zigbee", name="Zigbee")
    await device.start(bus)
    assert device.bridge_online is False
    await bus.feed("zigbee2mqtt/bridge/state", payload)
    assert device.bridge_online is True
    await bus.feed("zigbee2mqtt/bridge/state", '{"state":"offline"}')
    assert device.bridge_online is False


async def test_devices_and_entities_are_read_from_bridge_devices(setup):
    device, _, _ = setup
    assert len(device.devices) == 10
    assert device.entity(f"{DOUBLE}/state_l2").kind == "switch"
    assert device.entity(f"{DOUBLE}/nope") is None


async def test_a_bad_bridge_devices_keeps_the_last_good_list(setup):
    device, bus, _ = setup
    await bus.feed("zigbee2mqtt/bridge/devices", "not json")
    await bus.feed("zigbee2mqtt/bridge/devices", {"not": "a list"})
    assert len(device.devices) == 10


async def test_a_large_bridge_devices_is_parsed_off_the_loop(monkeypatch):
    calls = []
    real = asyncio.to_thread

    async def spy(fn, *args):
        calls.append(fn)
        return await real(fn, *args)

    monkeypatch.setattr("boneio.core.remote.zigbee2mqtt.asyncio.to_thread", spy)
    bus = FakeBus()
    device = Zigbee2MQTTDevice(id="zigbee", name="Zigbee")
    await device.start(bus)
    big = DEVICES + [{"ieee_address": f"0x{i:016x}", "friendly_name": f"n{i}", "type": "EndDevice",
                      "definition": None, "pad": "x" * 100} for i in range(700)]
    payload = json.dumps(big)
    assert len(payload) > 64 * 1024
    await bus.feed("zigbee2mqtt/bridge/devices", payload)
    assert calls and len(device.devices) == 10


async def test_state_reaches_get_output_is_on_and_the_output_callback(setup):
    device, bus, _ = setup
    seen = []
    device.register_output_callback(f"{DOUBLE}/state_l2", lambda on, brightness: seen.append((on, brightness)))
    assert device.get_output_is_on(f"{DOUBLE}/state_l2") is None
    await bus.feed("zigbee2mqtt/double_switch", {"state_l1": "OFF", "state_l2": "ON"})
    assert device.get_output_is_on(f"{DOUBLE}/state_l2") is True
    assert device.get_output_is_on(f"{DOUBLE}/state_l1") is False
    assert seen == [(True, None)]
    assert device.state_of(DOUBLE)["state_l2"] == "ON"


async def test_light_brightness_reaches_the_output_callback(setup):
    device, bus, _ = setup
    seen = []
    device.register_output_callback(f"{BULB}/state", lambda on, brightness: seen.append((on, brightness)))
    await bus.feed("zigbee2mqtt/bulb", {"state": "ON", "brightness": 128})
    assert seen == [(True, 128)]


async def test_control_output_publishes_on_the_set_topic(setup):
    device, bus, _ = setup
    assert await device.control_output(f"{DOUBLE}/state_l2", "OFF") is True
    assert bus.sent[-1] == ("zigbee2mqtt/double_switch/set", {"state_l2": "OFF"})
    assert await device.control_output(f"{DOUBLE}/state_l1", "TOGGLE") is True
    assert bus.sent[-1] == ("zigbee2mqtt/double_switch/set", {"state_l1": "TOGGLE"})


async def test_light_brightness_is_sent_capped_at_254(setup):
    device, bus, _ = setup
    assert await device.control_output(f"{BULB}/state", "ON", brightness=255) is True
    assert bus.sent[-1] == ("zigbee2mqtt/bulb/set", {"state": "ON", "brightness": 254})


async def test_a_renamed_device_is_still_controlled_and_reported(setup):
    device, bus, _ = setup
    seen = []
    device.register_output_callback(f"{DOUBLE}/state_l2", lambda on, b: seen.append(on))
    await bus.feed("zigbee2mqtt/double_switch", {"state_l2": "ON"})
    await bus.feed("zigbee2mqtt/bridge/devices", renamed(DOUBLE, "kitchen/switch"))
    assert device.get_output_is_on(f"{DOUBLE}/state_l2") is True
    assert await device.control_output(f"{DOUBLE}/state_l2", "OFF") is True
    assert bus.sent[-1] == ("zigbee2mqtt/kitchen/switch/set", {"state_l2": "OFF"})
    await bus.feed("zigbee2mqtt/kitchen/switch", {"state_l2": "OFF"})
    assert seen == [True, False]
    await bus.feed("zigbee2mqtt/double_switch", {"state_l2": "ON"})  # the old name means nothing now
    assert seen == [True, False]


async def test_state_and_availability_before_bridge_devices_are_kept():
    bus = FakeBus()
    device = Zigbee2MQTTDevice(id="zigbee", name="Zigbee")
    await device.start(bus)
    await bus.feed("zigbee2mqtt/bridge/state", "online", retained=True)
    await bus.feed("zigbee2mqtt/double_switch", {"state_l2": "ON"}, retained=True)
    await bus.feed("zigbee2mqtt/door/availability", {"state": "offline"}, retained=True)
    await bus.feed("zigbee2mqtt/bridge/devices", DEVICES, retained=True)
    assert device.get_output_is_on(f"{DOUBLE}/state_l2") is True
    assert device.available(DOOR) is False
    assert device.available(DOUBLE) is True


async def test_availability(setup):
    device, bus, _ = setup
    seen = []
    device.register_availability_callback(f"{PLUG}/state", seen.append)
    assert seen == [True]
    await bus.feed("zigbee2mqtt/plug/availability", {"state": "offline"})
    assert device.available(PLUG) is False
    await bus.feed("zigbee2mqtt/plug/availability", "online")
    await bus.feed("zigbee2mqtt/bridge/state", {"state": "offline"})
    assert seen == [True, False, True, False]
    assert device.available(PLUG) is False


async def test_an_entity_unknown_until_bridge_devices_becomes_available():
    bus = FakeBus()
    device = Zigbee2MQTTDevice(id="zigbee", name="Zigbee")
    await device.start(bus)
    seen = []
    device.register_availability_callback(f"{PLUG}/state", seen.append)
    await bus.feed("zigbee2mqtt/bridge/state", "online")
    assert seen == [False]
    await bus.feed("zigbee2mqtt/bridge/devices", DEVICES)
    assert seen == [False, True]


async def test_an_unavailable_target_is_not_sent_to(setup):
    device, bus, _ = setup
    await bus.feed("zigbee2mqtt/double_switch/availability", {"state": "offline"})
    assert await device.control_output(f"{DOUBLE}/state_l2", "ON") is False
    assert await device.control_output("0xdead/state", "ON") is False
    assert await device.control_output(f"{LOCK}/state", "ON") is False  # locks are read-only
    assert await device.control_output(f"{CLIMATE}/temperature", "ON") is False
    assert bus.sent == []


async def test_numeric_properties_become_sensor_events(setup):
    device, bus, event_bus = setup
    await bus.feed("zigbee2mqtt/climate_sensor", {"temperature": 21.5, "humidity": 40, "linkquality": 90})
    events = {e.entity_id: e for (e,), _ in event_bus.trigger_event.call_args_list}
    temp = events[f"zigbee_{CLIMATE}_temperature"]
    assert device.sensor_entity_id(CLIMATE, "temperature") == f"zigbee_{CLIMATE}_temperature"
    assert temp.state.id == temp.entity_id
    assert temp.state.state == 21.5 and temp.state.unit == "°C"
    assert temp.state.name == f"climate_sensor {device.entity(f'{CLIMATE}/temperature').label}"
    assert f"zigbee_{CLIMATE}_humidity" in events and f"zigbee_{CLIMATE}_linkquality" in events


async def test_binary_input_callback_gets_state_and_retained(setup):
    device, bus, _ = setup
    seen = []
    device.register_input_callback(f"{DOOR}/contact", lambda *a: seen.append(a))
    await bus.feed("zigbee2mqtt/door", {"contact": True}, retained=True)
    await bus.feed("zigbee2mqtt/door", {"contact": False})
    # Z2M's contact has value_on false: open
    assert seen == [(False, None, True), (True, None, False)]


async def test_action_reaches_only_its_value_and_never_when_retained(setup):
    device, bus, _ = setup
    on, off = [], []
    device.register_input_callback(f"{REMOTE}/action/on", lambda *a: on.append(a))
    device.register_input_callback(f"{REMOTE}/action/off", lambda *a: off.append(a))
    await bus.feed("zigbee2mqtt/remote", {"action": "on"}, retained=True)
    assert on == []
    await bus.feed("zigbee2mqtt/remote", {"action": "on"})
    await bus.feed("zigbee2mqtt/remote", {"action": ""})
    assert on == [(None, "on", False)] and off == []


async def test_contact_repeat_with_other_property_change_fires_once(setup):
    device, bus, _ = setup
    seen = []
    device.register_input_callback(f"{DOOR}/contact", lambda *a: seen.append(a))
    await bus.feed("zigbee2mqtt/door", {"contact": True, "battery": 90})
    await bus.feed("zigbee2mqtt/door", {"contact": True, "battery": 89})
    assert seen == [(False, None, False)]
    await bus.feed("zigbee2mqtt/door", {"contact": False, "battery": 89})
    assert seen == [(False, None, False), (True, None, False)]


async def test_register_with_known_state_seeds_it_as_learned(setup):
    device, bus, _ = setup
    await bus.feed("zigbee2mqtt/door", {"contact": False})
    seen = []
    device.register_input_callback(f"{DOOR}/contact", lambda *a: seen.append(a), owner="kontaktron")
    assert seen == [(True, None, True)]
    await bus.feed("zigbee2mqtt/door", {"contact": False, "battery": 80})
    assert seen == [(True, None, True)]


async def test_register_without_known_state_passes_first_value(setup):
    device, bus, _ = setup
    seen = []
    device.register_input_callback(f"{DOOR}/contact", lambda *a: seen.append(a), owner="kontaktron")
    assert seen == []
    await bus.feed("zigbee2mqtt/door", {"contact": True})
    assert seen == [(False, None, False)]


async def test_an_unregistered_owner_registered_again_is_seeded_anew(setup):
    device, bus, _ = setup
    seen = []
    device.register_input_callback(f"{DOOR}/contact", lambda *a: seen.append(a), owner="kontaktron")
    await bus.feed("zigbee2mqtt/door", {"contact": False})
    device.unregister_input_callback(f"{DOOR}/contact", "kontaktron")
    device.register_input_callback(f"{DOOR}/contact", lambda *a: seen.append(a), owner="kontaktron")
    assert seen == [(True, None, False), (True, None, True)]


async def test_action_values_are_never_deduplicated(setup):
    device, bus, _ = setup
    on = []
    device.register_input_callback(f"{REMOTE}/action/on", lambda *a: on.append(a))
    assert on == []
    await bus.feed("zigbee2mqtt/remote", {"action": "on"})
    await bus.feed("zigbee2mqtt/remote", {"action": "on"})
    assert on == [(None, "on", False), (None, "on", False)]


async def test_climate_on_is_heat_off_is_off(setup):
    device, bus, _ = setup
    assert await device.control_output(f"{TRV}/system_mode", "ON") is True
    assert bus.sent[-1] == ("zigbee2mqtt/trv/set", {"system_mode": "heat"})
    await bus.feed("zigbee2mqtt/trv", {"system_mode": "heat"})
    assert device.get_output_is_on(f"{TRV}/system_mode") is True
    assert await device.control_output(f"{TRV}/system_mode", "TOGGLE") is True
    assert bus.sent[-1] == ("zigbee2mqtt/trv/set", {"system_mode": "off"})


async def test_climate_without_heat_turns_on_as_auto(setup):
    device, bus, _ = setup
    no_heat = json.loads(json.dumps(DEVICES))
    for d in no_heat:
        if d.get("ieee_address") == TRV:
            for expose in d["definition"]["exposes"]:
                for f in expose.get("features", []):
                    if f.get("property") == "system_mode":
                        f["values"] = ["off", "auto"]
    await bus.feed("zigbee2mqtt/bridge/devices", no_heat)
    assert await device.control_output(f"{TRV}/system_mode", "ON") is True
    assert bus.sent[-1] == ("zigbee2mqtt/trv/set", {"system_mode": "auto"})


async def test_cover_control_and_state(setup):
    device, bus, _ = setup
    seen = []
    device.register_cover_callback(f"{BLIND}/state", seen.append)
    assert await device.control_cover(f"{BLIND}/state", "OPEN") is True
    assert bus.sent[-1] == ("zigbee2mqtt/blind/set", {"state": "OPEN"})
    assert await device.control_cover(f"{BLIND}/state", "SET_POSITION", position=30) is True
    assert bus.sent[-1] == ("zigbee2mqtt/blind/set", {"position": 30})
    await bus.feed("zigbee2mqtt/blind", {"state": "OPEN", "position": 40, "moving": "DOWN"})
    assert seen[-1] == {"position": 0.4, "tilt": None, "current_operation": 2}
    assert device._cover_states[f"{BLIND}/state"]["position"] == 0.4
    assert await device.control_cover(f"{BLIND}/state", "TOGGLE") is True
    assert bus.sent[-1] == ("zigbee2mqtt/blind/set", {"state": "STOP"})


async def test_to_dict_lists_devices_and_entities(setup):
    device, bus, _ = setup
    await bus.feed("zigbee2mqtt/plug", {"state": "ON", "power": 12.5})
    d = device.to_dict()
    assert d["protocol"] == "zigbee2mqtt" and d["device_type"] == "zigbee2mqtt"
    assert d["bridge_online"] is True and d["base_topic"] == "zigbee2mqtt"
    plug = next(x for x in d["devices"] if x["ieee"] == PLUG)
    assert plug["friendly_name"] == "plug" and plug["available"] is True
    power = next(e for e in plug["entities"] if e["property"] == "power")
    assert power["value"] == 12.5 and power["key"] == f"{PLUG}/power" and power["controllable"] is False
    json.dumps(d)


# --- the remote_devices model -------------------------------------------------

def _validate(entry):
    from boneio.core.config.models.remote_devices import SECTION_ADAPTERS

    return SECTION_ADAPTERS["remote_devices"].validate_python([entry])


def test_model_accepts_a_zigbee2mqtt_device():
    (dev,) = _validate({"id": "zigbee", "name": "Zigbee", "protocol": "zigbee2mqtt"})
    assert dev.protocol == "zigbee2mqtt"
    (dev,) = _validate({"id": "zigbee", "name": "Zigbee", "protocol": "zigbee2mqtt",
                        "device_type": "zigbee2mqtt", "zigbee2mqtt": {"base_topic": "z2m/home"}})
    assert dev.zigbee2mqtt.base_topic == "z2m/home"


def test_model_rejects_the_block_on_another_protocol():
    with pytest.raises(ValidationError, match="zigbee2mqtt"):
        _validate({"id": "x", "name": "x", "protocol": "mqtt", "zigbee2mqtt": {}})


@pytest.mark.parametrize("topic", ["", "#", "z2m/#", "z2m/+/x", "/z2m", "z2m/"])
def test_model_rejects_a_base_topic_that_is_not_a_plain_topic(topic):
    with pytest.raises(ValidationError, match="base_topic"):
        _validate({"id": "x", "name": "x", "protocol": "zigbee2mqtt", "zigbee2mqtt": {"base_topic": topic}})


def test_the_block_adds_no_secrets():
    from boneio.core.config.models.remote_devices import Zigbee2mqttBlock
    from boneio.core.config.secret_masking import SECRET_KEYS
    from boneio.core.config.sections import AGENT_SECRET_KEYS, secret_sections

    assert not set(Zigbee2mqttBlock.model_fields) & (SECRET_KEYS | AGENT_SECRET_KEYS)
    assert "remote_devices" in secret_sections()
    assert not {"remote_outputs", "remote_inputs", "threshold"} & secret_sections()


# --- the manager --------------------------------------------------------------

async def test_manager_builds_starts_and_stops_the_bridge():
    from boneio.core.manager.remote import RemoteDeviceManager

    bus = FakeBus()
    event_bus = MagicMock()
    config = [{"id": "zigbee", "name": "Zigbee", "protocol": "zigbee2mqtt",
               "zigbee2mqtt": {"base_topic": "z2m"}}]
    manager = RemoteDeviceManager(message_bus=bus, remote_devices_config=config, event_bus=event_bus)
    await manager.initialize(delay_seconds=0)
    device = manager.get_device("zigbee")
    assert isinstance(device, Zigbee2MQTTDevice)
    assert device.base_topic == "z2m" and device._event_bus is event_bus
    assert "z2m/#" in bus.listeners

    await manager.stop_all_connections()
    # Only the listener for bridges to propose, which lives as long as the manager.
    assert set(bus.listeners) == {"+/bridge/state"}

    await manager.reload(config)
    assert "z2m/#" in bus.listeners and manager.get_device("zigbee") is not device


async def test_manager_passes_brightness_to_the_bridge(setup):
    from boneio.core.manager.remote import RemoteDeviceManager

    device, bus, _ = setup
    manager = RemoteDeviceManager(message_bus=bus)
    manager.add_device(device)
    assert await manager.control_output("zigbee", f"{BULB}/state", "ON", brightness=100) is True
    assert bus.sent[-1] == ("zigbee2mqtt/bulb/set", {"state": "ON", "brightness": 100})
    assert await manager.control_cover("zigbee", f"{BLIND}/state", "CLOSE") is True
    assert bus.sent[-1] == ("zigbee2mqtt/blind/set", {"state": "CLOSE"})


# --- asking for state ---------------------------------------------------------

async def test_listed_devices_are_asked_for_their_controllable_state(setup):
    device, bus, _ = setup
    await drained(device)
    gets = dict(bus.gets)
    assert gets["zigbee2mqtt/plug/get"] == {"state": ""}
    assert gets["zigbee2mqtt/double_switch/get"] == {"state_l1": "", "state_l2": ""}
    assert gets["zigbee2mqtt/trv/get"] == {"system_mode": ""}
    assert "zigbee2mqtt/climate_sensor/get" not in gets  # read-only
    assert "zigbee2mqtt/lock/get" not in gets  # read-only
    assert "zigbee2mqtt/blind/get" not in gets  # its state cannot be read on demand (access 3)
    assert len(bus.gets) == len(gets)


async def test_a_second_list_asks_only_new_devices(setup):
    device, bus, _ = setup
    await drained(device)
    before = len(bus.gets)
    await bus.feed("zigbee2mqtt/bridge/devices", DEVICES)
    await drained(device)
    assert len(bus.gets) == before
    await bus.feed("zigbee2mqtt/bridge/devices", renamed(PLUG, "plug2"))  # a rename is not a new device
    await drained(device)
    assert len(bus.gets) == before


async def test_a_device_added_later_is_asked(no_get_spacing):
    bus = FakeBus()
    device = Zigbee2MQTTDevice(id="zigbee", name="Zigbee")
    await device.start(bus)
    await bus.feed("zigbee2mqtt/bridge/state", "online")
    await bus.feed("zigbee2mqtt/bridge/devices", [d for d in DEVICES if d.get("ieee_address") != PLUG])
    await drained(device)
    assert "zigbee2mqtt/plug/get" not in dict(bus.gets)
    await bus.feed("zigbee2mqtt/bridge/devices", DEVICES)
    await drained(device)
    assert [g for g in bus.gets if g[0] == "zigbee2mqtt/plug/get"] == [("zigbee2mqtt/plug/get", {"state": ""})]
    await bus.feed("zigbee2mqtt/bridge/devices", [d for d in DEVICES if d.get("ieee_address") != PLUG])
    await bus.feed("zigbee2mqtt/bridge/devices", DEVICES)  # removed and paired again
    await drained(device)
    assert len([g for g in bus.gets if g[0] == "zigbee2mqtt/plug/get"]) == 2
    await device.stop()


async def test_nothing_is_asked_while_the_bridge_is_offline_and_all_again_once_back(no_get_spacing):
    bus = FakeBus()
    device = Zigbee2MQTTDevice(id="zigbee", name="Zigbee")
    await device.start(bus)
    await bus.feed("zigbee2mqtt/bridge/devices", DEVICES, retained=True)
    await drained(device)
    assert bus.gets == []
    await bus.feed("zigbee2mqtt/bridge/state", "online", retained=True)
    await drained(device)
    first = len(bus.gets)
    assert first == 4
    await bus.feed("zigbee2mqtt/bridge/state", {"state": "online"})  # no change, no new round
    await drained(device)
    assert len(bus.gets) == first
    await bus.feed("zigbee2mqtt/bridge/state", {"state": "offline"})
    await bus.feed("zigbee2mqtt/bridge/state", {"state": "online"})
    await drained(device)
    assert len(bus.gets) == 2 * first
    await device.stop()


async def test_state_requests_are_spaced_and_stop_ends_them(monkeypatch):
    monkeypatch.setattr(Zigbee2MQTTDevice, "_GET_INTERVAL", 10)
    bus = FakeBus()
    device = Zigbee2MQTTDevice(id="zigbee", name="Zigbee")
    await device.start(bus)
    await bus.feed("zigbee2mqtt/bridge/state", "online")
    await bus.feed("zigbee2mqtt/bridge/devices", DEVICES)
    for _ in range(5):
        await asyncio.sleep(0)
    assert len(bus.gets) == 1
    task = device._get_task
    await device.stop()
    assert task.cancelled() or task.done()
    assert len(bus.gets) == 1


@pytest.mark.parametrize("motor, operation", [("opening", 1), ("closing", 2), ("stopped", 0), ("pause", 0)])
async def test_cover_movement_from_motor_state(setup, motor, operation):
    device, bus, _ = setup
    seen = []
    device.register_cover_callback(f"{BLIND}/state", seen.append)
    await bus.feed("zigbee2mqtt/blind", {"position": 40, "motor_state": motor})
    assert seen[-1]["current_operation"] == operation


async def test_cover_moving_still_counts_beside_motor_state(setup):
    device, bus, _ = setup
    seen = []
    device.register_cover_callback(f"{BLIND}/state", seen.append)
    await bus.feed("zigbee2mqtt/blind", {"position": 40, "moving": "UP", "motor_state": "stopped"})
    assert seen[-1]["current_operation"] == 1


# --- commands a device cannot take --------------------------------------------

async def test_set_property_refuses_an_unavailable_device(setup):
    device, bus, _ = setup
    await bus.feed("zigbee2mqtt/plug/availability", "offline")
    assert await device.set_property(PLUG, {"state": "ON"}) is False
    await bus.feed("zigbee2mqtt/plug/availability", "online")
    await bus.feed("zigbee2mqtt/bridge/state", "offline")
    assert await device.set_property(PLUG, {"state": "ON"}) is False
    assert bus.sent == []


async def test_requests_queued_before_the_bridge_went_offline_are_dropped(monkeypatch):
    monkeypatch.setattr(Zigbee2MQTTDevice, "_GET_INTERVAL", 10)
    bus = FakeBus()
    device = Zigbee2MQTTDevice(id="zigbee", name="Zigbee")
    await device.start(bus)
    await bus.feed("zigbee2mqtt/bridge/devices", DEVICES)
    await bus.feed("zigbee2mqtt/bridge/state", "online")
    await asyncio.sleep(0)
    assert len(bus.gets) == 1 and len(device._gets) == 3
    await bus.feed("zigbee2mqtt/bridge/state", "offline")
    assert len(device._gets) == 0
    await bus.feed("zigbee2mqtt/bridge/state", "online")
    assert len(device._gets) == 4  # one new round, not the old one plus a new one
    await device.stop()


async def test_climate_off_is_refused_when_the_device_has_no_off(setup):
    device, bus, _ = setup
    no_off = json.loads(json.dumps(DEVICES))
    for d in no_off:
        if d.get("ieee_address") == TRV:
            for expose in d["definition"]["exposes"]:
                for f in expose.get("features", []):
                    if f.get("property") == "system_mode":
                        f["values"] = ["heat", "auto"]
    await bus.feed("zigbee2mqtt/bridge/devices", no_off)
    assert await device.control_output(f"{TRV}/system_mode", "OFF") is False
    assert bus.sent == []


@pytest.mark.parametrize("motor, operation", [("OPENING", 1), ("Closing", 2), ("STOPPED", 0)])
async def test_motor_state_in_any_case(setup, motor, operation):
    device, bus, _ = setup
    seen = []
    device.register_cover_callback(f"{BLIND}/state", seen.append)
    await bus.feed("zigbee2mqtt/blind", {"position": 40, "motor_state": motor})
    assert seen[-1]["current_operation"] == operation


@pytest.mark.parametrize("topic", ["boneio", "boneio/zigbee", "homeassistant", "homeassistant/z2m", "$SYS", "$share/x"])
def test_model_rejects_a_base_topic_under_boneio_home_assistant_or_the_broker(topic):
    with pytest.raises(ValidationError, match="base_topic"):
        _validate({"id": "x", "name": "x", "protocol": "zigbee2mqtt", "zigbee2mqtt": {"base_topic": topic}})


@pytest.mark.parametrize("topic", ["zigbee2mqtt", "boneio_zigbee", "z2m/homeassistant"])
def test_model_accepts_a_base_topic_merely_resembling_those(topic):
    (dev,) = _validate({"id": "x", "name": "x", "protocol": "zigbee2mqtt", "zigbee2mqtt": {"base_topic": topic}})
    assert dev.zigbee2mqtt.base_topic == topic


async def test_a_reload_before_the_background_start_is_not_undone_by_it():
    from boneio.core.manager.remote import RemoteDeviceManager

    def bridge(name):
        return {"id": name, "name": name, "protocol": "zigbee2mqtt", "zigbee2mqtt": {"base_topic": name}}

    remote = RemoteDeviceManager(message_bus=FakeBus(), remote_devices_config=[bridge("old")])
    await remote.reload([bridge("new")])
    await remote.initialize(delay_seconds=0)
    try:
        assert list(remote._devices) == ["new"]
    finally:
        await remote.stop_all_connections()

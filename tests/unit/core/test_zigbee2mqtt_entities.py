"""Zigbee2MQTT switches, lights, covers, sensors and buttons as boneIO entities.

Driven through a real ``Zigbee2MQTTDevice`` on a fake broker, and the
manager's own registration of ``remote_outputs`` and ``remote_inputs``.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

mock_gpiod = MagicMock()
sys.modules.setdefault("gpiod", mock_gpiod)
sys.modules.setdefault("gpiod.line", mock_gpiod.line)

from boneio.components.irrigation import IrrigationZone  # noqa: E402
from boneio.components.sensor.virtual_energy import VirtualEnergySensor  # noqa: E402
from boneio.components.template.thermostat import BoneIOThermostat  # noqa: E402
from boneio.core.config.models.remote_inputs import RemoteInput  # noqa: E402
from boneio.core.config.models.remote_outputs import RemoteOutput  # noqa: E402
from boneio.core.manager.manager import Manager  # noqa: E402
from boneio.core.manager.irrigation import IrrigationManager  # noqa: E402
from boneio.core.manager.outputs import OutputManager  # noqa: E402
from boneio.core.manager.remote import RemoteDeviceManager  # noqa: E402
from boneio.core.manager.remote_input_registrar import RemoteInputRegistrar  # noqa: E402
from boneio.core.manager.sensors import SensorManager  # noqa: E402
from boneio.core.manager.templates import TemplateManager  # noqa: E402
from boneio.core.remote.zigbee2mqtt import Zigbee2MQTTDevice  # noqa: E402
from boneio.models.control import CoverEvent, InputEvent, OutputEvent  # noqa: E402

FIXTURE = Path(__file__).parent / "remote" / "fixtures" / "z2m_bridge_devices.json"
PLUG = "0x00158d0001a2b3c4"
DOOR = "0x00158d0001a2b3c7"
BLIND = "0x00158d0001a2b3cb"
PILOT = "0x00158d0007a8b9c0"

DEVICES = json.loads(FIXTURE.read_text()) + [
    {
        "ieee_address": PILOT,
        "friendly_name": "pilot",
        "type": "EndDevice",
        "definition": {
            "model": "WXKG02LM",
            "vendor": "Aqara",
            "description": "Wireless remote switch (double rocker)",
            "exposes": [
                {"type": "enum", "name": "action", "property": "action", "access": 1,
                 "values": ["1_single", "1_double", "2_single"]},
            ],
        },
    }
]

SINGLE_ACTION = {"single": [{"action": "output", "boneio_output": "gniazdko", "action_output": "TOGGLE"}]}


def config(**overrides):
    cfg = {
        "remote_devices": [{"id": "zigbee", "name": "Zigbee", "protocol": "zigbee2mqtt", "zigbee2mqtt": {}}],
        "remote_outputs": [
            {"id": "gniazdko", "remote_source": "zigbee2mqtt", "device_id": "zigbee",
             "output_id": f"{PLUG}/state", "output_type": "switch"},
            {"id": "roleta", "remote_source": "zigbee2mqtt", "device_id": "zigbee",
             "output_id": f"{BLIND}/state", "output_type": "cover"},
        ],
        "remote_inputs": [
            {"id": "kontaktron", "remote_source": "zigbee2mqtt", "device_id": "zigbee",
             "input_id": f"{DOOR}/contact"},
            {"id": "pilot_1_single", "remote_source": "zigbee2mqtt", "device_id": "zigbee",
             "input_id": f"{PILOT}/action/1_single", "mode": "event", "actions": SINGLE_ACTION},
        ],
    }
    cfg.update(overrides)
    return cfg


class FakeBus:
    def __init__(self):
        self.listeners = {}
        self.sent = []

    async def subscribe_and_listen(self, topic, callback, *, retain_aware=False):
        self.listeners[topic] = callback

    async def unsubscribe_and_stop_listen(self, topic, owner):
        self.listeners.pop(topic, None)

    def send_message(self, topic, payload, retain=False, qos=0):
        if topic.startswith("zigbee2mqtt/") and not topic.endswith("/get"):
            self.sent.append((topic, json.loads(payload)))

    async def feed(self, topic, payload, retained=False):
        await self.listeners["zigbee2mqtt/#"](topic, json.dumps(payload), retained=retained)


@pytest.fixture(autouse=True)
def no_get_spacing(monkeypatch):
    monkeypatch.setattr(Zigbee2MQTTDevice, "_GET_INTERVAL", 0)


async def bridge_up(bus):
    await bus.feed("zigbee2mqtt/bridge/state", {"state": "online"}, retained=True)
    await bus.feed("zigbee2mqtt/bridge/devices", DEVICES, retained=True)


def build(cfg=None, *, device_now=True):
    """A manager with only what remote outputs and inputs touch, and a real bridge device."""
    bus = FakeBus()
    device = Zigbee2MQTTDevice(id="zigbee", name="Zigbee")
    remote_devices = RemoteDeviceManager(message_bus=bus)
    if device_now:
        remote_devices.add_device(device)

    manager = Manager.__new__(Manager)
    manager._pending_tilt_restores = {}
    manager.sun = None
    manager.canopen = None
    manager._event_bus = MagicMock()
    manager._message_bus = bus
    manager._topic_prefix = "boneio"
    manager._config_helper = MagicMock()
    manager._config_helper.get_config.return_value = cfg or config()
    manager.outputs = OutputManager.__new__(OutputManager)
    manager.outputs._manager = manager
    manager.outputs._outputs = {}
    manager.outputs._configured_output_groups = {}
    manager.outputs._interlock_manager = MagicMock()
    covers: dict = {}
    manager.covers = SimpleNamespace(_covers=covers, get_cover=covers.get, get_controllable=covers.get, refresh_cover_groups=lambda: [])
    manager.remote_devices = remote_devices
    inputs: dict = {}
    registrar = RemoteInputRegistrar(manager)
    manager.inputs = SimpleNamespace(
        _inputs=inputs,
        _remote_registrar=registrar,
        register_remote_inputs=lambda devs, cfg_, errors: registrar.register_all(inputs, devs, cfg_, errors),
        unregister_remote_inputs=lambda: registrar.unregister_all(inputs),
        _broadcast_all_input_states=lambda: None,
    )
    return manager, device, bus


async def started(cfg=None):
    manager, device, bus = build(cfg)
    manager.register_remote_outputs()
    await manager.register_remote_inputs()
    await device.start(bus)
    await bridge_up(bus)
    manager._event_bus.trigger_event.reset_mock()
    return manager, device, bus


def events(manager, kind, entity_id):
    return [c.args[0] for c in manager._event_bus.trigger_event.call_args_list
            if isinstance(c.args[0], kind) and c.args[0].entity_id == entity_id]


async def settle():
    for _ in range(3):
        await asyncio.sleep(0)


# --- outputs ------------------------------------------------------------------

async def test_turning_a_zigbee_output_on_publishes_to_its_set_topic():
    manager, _, bus = await started()
    assert await manager.outputs.get_output("gniazdko").async_turn_on() is True
    assert bus.sent[-1] == ("zigbee2mqtt/plug/set", {"state": "ON"})


async def test_state_from_zigbee2mqtt_becomes_an_output_event():
    manager, _, bus = await started()
    await bus.feed("zigbee2mqtt/plug", {"state": "ON", "power": 12})
    (event,) = events(manager, OutputEvent, "gniazdko")
    assert event.state.state == "ON"
    assert manager.outputs.get_output("gniazdko").state == "ON"


async def test_remote_output_and_cover_states_name_the_device_entity_they_drive():
    """The panel hides a device's own tile when an entry already shows that entity."""
    manager, _, bus = await started()
    await bus.feed("zigbee2mqtt/plug", {"state": "ON"})
    await bus.feed("zigbee2mqtt/blind", {"state": "OPEN", "position": 40})
    assert events(manager, OutputEvent, "gniazdko")[-1].state.remote_target == f"zigbee/{PLUG}/state"
    assert events(manager, CoverEvent, "roleta")[-1].state.remote_target == f"zigbee/{BLIND}/state"


async def test_a_connecting_panel_learns_which_device_entity_each_entry_drives():
    """The first burst of states carries remote_target too, not only later changes."""
    from unittest.mock import MagicMock
    from starlette.websockets import WebSocketState
    from boneio.webui.app import send_initial_states

    manager, _, _ = await started()
    snapshot = MagicMock()
    snapshot._startup_complete = True
    snapshot.inputs.get_inputs_list.return_value = []
    snapshot.outputs.get_all_outputs.return_value = {"gniazdko": manager.outputs.get_output("gniazdko")}
    snapshot.outputs.get_all_output_groups.return_value = {}
    snapshot.covers.get_all_covers.return_value = {"roleta": manager.covers.get_cover("roleta")}
    snapshot.virtual_switches.all.return_value = []
    snapshot.modbus.get_all_coordinators.return_value = {}
    sent = []
    websocket = MagicMock()
    websocket.application_state = WebSocketState.CONNECTED

    async def send_json(payload):
        sent.append(payload)

    websocket.send_json = send_json
    await send_initial_states(websocket, snapshot)
    targets = {p["state"]["id"]: p["state"].get("remote_target") for p in sent if "state" in p}
    assert targets["gniazdko"] == f"zigbee/{PLUG}/state"
    assert targets["roleta"] == f"zigbee/{BLIND}/state"


async def test_a_zigbee_output_follows_availability_and_refuses_commands_while_offline():
    manager, _, bus = await started()
    output = manager.outputs.get_output("gniazdko")
    assert output.available is True
    await bus.feed("zigbee2mqtt/plug/availability", {"state": "offline"})
    assert output.available is False
    assert await output.async_turn_on() is False
    assert bus.sent == []
    await bus.feed("zigbee2mqtt/bridge/state", {"state": "online"})
    await bus.feed("zigbee2mqtt/plug/availability", {"state": "online"})
    assert output.available is True


async def test_turn_off_on_disconnect_does_not_switch_off_on_the_first_availability():
    """Nothing was forced off before the first time the device is seen."""
    cfg = config()
    cfg["remote_outputs"][0]["on_disconnect"] = "turn_off"
    manager, _, bus = await started(cfg)
    await settle()
    assert bus.sent == []

    await bus.feed("zigbee2mqtt/plug", {"state": "ON"})
    await bus.feed("zigbee2mqtt/plug/availability", {"state": "offline"})
    assert manager.outputs.get_output("gniazdko").state == "OFF"
    await bus.feed("zigbee2mqtt/plug/availability", {"state": "online"})
    await settle()
    assert bus.sent == [("zigbee2mqtt/plug/set", {"state": "OFF"})]


async def test_a_zigbee_light_with_brightness_gets_the_slider():
    cfg = config(remote_outputs=[{"id": "zarowka", "remote_source": "zigbee2mqtt", "device_id": "zigbee",
                                  "output_id": "0x00158d0001a2b3c6/state", "output_type": "light"}])
    manager, _, _ = await started(cfg)
    assert manager.outputs.get_output("zarowka")._supports_brightness is True


async def test_a_zigbee_light_registered_before_its_device_exists_gets_the_slider():
    """At start the device is built after the outputs are registered."""
    cfg = config(remote_outputs=[{"id": "zarowka", "remote_source": "zigbee2mqtt", "device_id": "zigbee",
                                  "output_id": "0x00158d0001a2b3c6/state", "output_type": "light"}])
    manager, _, _ = build(cfg, device_now=False)
    manager.register_remote_outputs()
    assert manager.outputs.get_output("zarowka")._supports_brightness is True


# --- covers -------------------------------------------------------------------

async def test_a_zigbee_cover_opens_moves_to_a_position_and_reports_it():
    manager, _, bus = await started()
    open_action = manager.parse_actions("x", {"single": [{"action": "cover", "boneio_cover": "roleta",
                                                         "action_cover": "OPEN"}]})["single"][0]
    await manager._execute_single_action(open_action, 0)
    assert bus.sent[-1] == ("zigbee2mqtt/blind/set", {"state": "OPEN"})

    position_action = manager.parse_actions("x", {"single": [{"action": "cover", "boneio_cover": "roleta",
                                                             "action_cover": "SET_POSITION",
                                                             "data": {"position": 30}}]})["single"][0]
    await manager._execute_single_action(position_action, 0)
    assert bus.sent[-1] == ("zigbee2mqtt/blind/set", {"position": 30})

    await bus.feed("zigbee2mqtt/blind", {"state": "OPEN", "position": 40})
    assert events(manager, CoverEvent, "roleta")[-1].state.position == 40
    assert manager.covers.get_cover("roleta").position == 40


async def test_a_zigbee_cover_follows_availability():
    manager, _, bus = await started()
    cover = manager.covers.get_cover("roleta")
    assert cover._available is True
    await bus.feed("zigbee2mqtt/bridge/state", {"state": "offline"})
    assert cover._available is False


# --- inputs -------------------------------------------------------------------

@pytest.mark.parametrize(("inverted", "click"), [(False, "pressed"), (True, "released")])
async def test_a_contact_sensor_is_on_by_value_on_and_inverted_turns_it_over(inverted, click):
    """The bridge declares ``value_on: false`` for ``contact``: open is on."""
    cfg = config()
    cfg["remote_inputs"][0]["inverted"] = inverted
    manager, _, bus = await started(cfg)
    await bus.feed("zigbee2mqtt/door", {"contact": False})
    await settle()
    (event,) = events(manager, InputEvent, "kontaktron")
    assert event.click_type == click and event.publish_only is False


async def test_a_retained_contact_state_is_taken_without_running_actions():
    manager, _, bus = await started()
    await bus.feed("zigbee2mqtt/door", {"contact": False}, retained=True)
    await settle()
    (event,) = events(manager, InputEvent, "kontaktron")
    assert event.click_type == "pressed" and event.publish_only is True


def actions_run(manager, entity_id):
    return [e.click_type for e in events(manager, InputEvent, entity_id) if not e.publish_only]


async def test_contact_entry_released_actions_run_once_for_repeated_state():
    cfg = config()
    cfg["remote_inputs"][0]["actions"] = {
        "released": [{"action": "output", "boneio_output": "gniazdko", "action_output": "TOGGLE"}]
    }
    manager, _, bus = await started(cfg)
    await bus.feed("zigbee2mqtt/door", {"contact": True, "battery": 90})
    await bus.feed("zigbee2mqtt/door", {"contact": True, "battery": 89})
    await settle()
    assert actions_run(manager, "kontaktron") == ["released"]


async def test_reloaded_input_runs_nothing_on_next_unchanged_value():
    manager, _, bus = await started()
    await bus.feed("zigbee2mqtt/door", {"contact": False})  # open: pressed
    await manager._reload_remote_inputs()
    await settle()
    reloaded = manager.inputs._inputs["kontaktron"]
    assert reloaded._state is True
    assert actions_run(manager, "kontaktron") == ["pressed"]  # the one before the reload
    manager._event_bus.trigger_event.reset_mock()

    await bus.feed("zigbee2mqtt/door", {"contact": False, "battery": 80})
    await settle()
    assert events(manager, InputEvent, "kontaktron") == []

    await bus.feed("zigbee2mqtt/door", {"contact": True, "battery": 80})
    await settle()
    assert actions_run(manager, "kontaktron") == ["released"]


async def test_an_action_value_runs_single_on_its_own_entry_only():
    manager, _, bus = await started()
    pilot = manager.inputs._inputs["pilot_1_single"]
    assert pilot.get_actions_of_click("single")

    await bus.feed("zigbee2mqtt/pilot", {"action": "1_double"})
    await settle()
    assert events(manager, InputEvent, "pilot_1_single") == []

    await bus.feed("zigbee2mqtt/pilot", {"action": "1_single"})
    await settle()
    (event,) = events(manager, InputEvent, "pilot_1_single")
    assert event.click_type == "single"


async def test_a_retained_action_runs_nothing():
    manager, _, bus = await started()
    await bus.feed("zigbee2mqtt/pilot", {"action": "1_single"}, retained=True)
    await settle()
    assert events(manager, InputEvent, "pilot_1_single") == []


# --- before the bridge lists its devices --------------------------------------

async def test_entries_made_before_bridge_devices_come_alive_when_the_list_arrives():
    manager, device, bus = build()
    manager.register_remote_outputs()
    await manager.register_remote_inputs()
    await device.start(bus)
    output = manager.outputs.get_output("gniazdko")
    assert output.available is False

    await bridge_up(bus)
    assert output.available is True
    await bus.feed("zigbee2mqtt/plug", {"state": "ON"})
    await bus.feed("zigbee2mqtt/pilot", {"action": "1_single"})
    await settle()
    assert events(manager, OutputEvent, "gniazdko")[-1].state.state == "ON"
    assert events(manager, InputEvent, "pilot_1_single")[-1].click_type == "single"
    assert await output.async_turn_off() is None
    assert bus.sent[-1] == ("zigbee2mqtt/plug/set", {"state": "OFF"})


async def test_outputs_registered_before_the_device_exists_are_bound_once_it_does():
    """At start remote devices are built in the background, after remote outputs."""
    manager, device, bus = build(device_now=False)
    manager.register_remote_outputs()
    manager.remote_devices.add_device(device)
    await manager.register_remote_inputs()
    await device.start(bus)
    await bridge_up(bus)

    await bus.feed("zigbee2mqtt/plug", {"state": "ON"})
    await bus.feed("zigbee2mqtt/blind", {"position": 70})
    assert manager.outputs.get_output("gniazdko").state == "ON"
    assert manager.outputs.get_output("gniazdko").available is True
    assert manager.covers.get_cover("roleta").position == 70


# --- holders of an output follow it across a reload ----------------------------

def attach_holders(manager, output_id):
    """A thermostat, an irrigation zone and an energy sensor that took the output at their setup."""
    output = manager.outputs.get_output(output_id)
    thermostat = BoneIOThermostat.__new__(BoneIOThermostat)
    thermostat._id = "termostat"
    thermostat._output = output
    manager.templates = TemplateManager.__new__(TemplateManager)
    manager.templates._thermostats = SimpleNamespace(items=[thermostat])
    manager.templates._gates = SimpleNamespace(items=[])
    manager.templates._alarms = SimpleNamespace(items=[])
    manager.templates._manager = manager
    zone = IrrigationZone(id="trawnik", name="Trawnik", valve=output, run_duration=60)
    manager.irrigation = IrrigationManager.__new__(IrrigationManager)
    manager.irrigation._manager = manager
    manager.irrigation._controllers = {"ogrod": MagicMock(zones=[zone], water_sources=[])}
    energy = VirtualEnergySensor.__new__(VirtualEnergySensor)
    energy._id = "licznik"
    energy._output = output
    manager.sensors = SensorManager.__new__(SensorManager)
    manager.sensors._manager = manager
    manager.sensors._virtual_energy_sensors = [energy]
    return {"thermostat": lambda: thermostat._output, "zone": lambda: zone.valve,
            "energy": lambda: energy._output}


async def test_holders_of_a_zigbee_output_follow_it_across_a_remote_outputs_reload():
    """A reload drops the old object's device callbacks, so a holder must take the new one."""
    manager, _, bus = await started()
    held = attach_holders(manager, "gniazdko")
    before = manager.outputs.get_output("gniazdko")

    await manager._reload_remote_outputs()

    current = manager.outputs.get_output("gniazdko")
    assert current is not before
    await bus.feed("zigbee2mqtt/plug", {"state": "ON"})
    for name, get in held.items():
        assert get() is current, name
        assert get().state == "ON", name


# --- callbacks are not doubled ------------------------------------------------

async def test_a_resent_device_list_and_a_reload_do_not_double_callbacks():
    manager, _, bus = await started()
    await bus.feed("zigbee2mqtt/bridge/devices", DEVICES, retained=True)
    await manager._reload_remote_outputs()
    await manager._reload_remote_inputs()
    manager._event_bus.trigger_event.reset_mock()

    await bus.feed("zigbee2mqtt/plug", {"state": "ON"})
    await bus.feed("zigbee2mqtt/pilot", {"action": "1_single"})
    await settle()
    assert len(events(manager, OutputEvent, "gniazdko")) == 1
    assert len(events(manager, InputEvent, "pilot_1_single")) == 1


# --- config -------------------------------------------------------------------

def test_zigbee2mqtt_is_a_remote_source_for_outputs_and_inputs():
    RemoteOutput.model_validate({"remote_source": "zigbee2mqtt", "device_id": "zigbee",
                                 "output_id": f"{PLUG}/state"})
    RemoteInput.model_validate({"remote_source": "zigbee2mqtt", "device_id": "zigbee",
                                "input_id": f"{DOOR}/contact"})


def test_a_zigbee_action_entry_must_be_in_event_mode():
    with pytest.raises(ValidationError, match="event"):
        RemoteInput.model_validate({"remote_source": "zigbee2mqtt", "device_id": "zigbee",
                                    "input_id": f"{PILOT}/action/1_single"})


# --- several entries on one property, removed entries -------------------------

def with_second_door_input(cfg=None):
    cfg = cfg or config()
    cfg["remote_inputs"].append({"id": "kontaktron_alarm", "remote_source": "zigbee2mqtt", "device_id": "zigbee",
                                 "input_id": f"{DOOR}/contact"})
    return cfg


async def test_two_inputs_on_one_property_both_get_its_state():
    manager, _, bus = await started(with_second_door_input())
    await bus.feed("zigbee2mqtt/door", {"contact": False})
    await settle()
    assert len(events(manager, InputEvent, "kontaktron")) == 1
    assert len(events(manager, InputEvent, "kontaktron_alarm")) == 1


async def test_two_outputs_on_one_property_both_get_its_state():
    cfg = config()
    cfg["remote_outputs"].append({"id": "gniazdko_2", "remote_source": "zigbee2mqtt", "device_id": "zigbee",
                                  "output_id": f"{PLUG}/state"})
    manager, _, bus = await started(cfg)
    await bus.feed("zigbee2mqtt/plug", {"state": "ON"})
    assert manager.outputs.get_output("gniazdko").state == "ON"
    assert manager.outputs.get_output("gniazdko_2").state == "ON"


async def test_an_input_removed_on_reload_stops_listening_and_a_kept_one_fires_once():
    cfg = with_second_door_input()
    manager, _, bus = await started(cfg)
    removed = manager.inputs._inputs["kontaktron_alarm"]
    removed.press_callback = MagicMock()
    cfg["remote_inputs"] = [i for i in cfg["remote_inputs"] if i["id"] != "kontaktron_alarm"]
    await manager._reload_remote_inputs()
    manager._event_bus.trigger_event.reset_mock()

    await bus.feed("zigbee2mqtt/door", {"contact": False})
    await settle()
    removed.press_callback.assert_not_called()
    assert len(events(manager, InputEvent, "kontaktron")) == 1


async def test_an_output_removed_on_reload_stops_listening():
    manager, device, bus = await started()
    removed_output = manager.outputs.get_output("gniazdko")
    removed_cover = manager.covers.get_cover("roleta")
    manager._config_helper.get_config.return_value = config(remote_outputs=[])
    await manager._reload_remote_outputs()

    await bus.feed("zigbee2mqtt/plug", {"state": "ON"})
    await bus.feed("zigbee2mqtt/blind", {"position": 70})
    await bus.feed("zigbee2mqtt/bridge/state", {"state": "offline"})
    assert removed_output.state == "OFF" and removed_output.available is True
    assert removed_cover.position == 0 and removed_cover._available is True
    assert not any(device._output_callbacks.values())
    assert not any(device._cover_callbacks.values())
    assert not any(device._availability_callbacks.values())


# --- refused entries ----------------------------------------------------------

async def test_a_zigbee_output_on_a_device_that_is_not_a_bridge_is_skipped_on_reload(caplog):
    manager, _, _ = await started()
    manager.remote_devices.add_device(SimpleNamespace(id="esp", name="ESP", protocol=MagicMock()))
    cfg = config()
    cfg["remote_outputs"].insert(0, {"id": "zle", "remote_source": "zigbee2mqtt", "device_id": "esp",
                                     "output_id": f"{PLUG}/state", "output_type": "light"})
    manager._config_helper.get_config.return_value = cfg
    with pytest.raises(RuntimeError, match="remote output 'zle': .* is not a Zigbee2MQTT bridge"):
        await manager._reload_remote_outputs()

    assert manager.outputs.get_output("zle") is None
    assert manager.outputs.get_output("gniazdko") is not None
    assert manager.covers.get_cover("roleta") is not None
    assert "is not a Zigbee2MQTT bridge" in caplog.text


@pytest.mark.parametrize("input_id", [f"{PILOT}/action", f"{PILOT}/action/"])
def test_a_bare_zigbee_action_entry_is_refused(input_id):
    with pytest.raises(ValidationError, match="action/<value>"):
        RemoteInput.model_validate({"remote_source": "zigbee2mqtt", "device_id": "zigbee",
                                    "input_id": input_id, "mode": "event"})


async def test_a_momentary_turn_read_raw_from_the_file_turns_the_output_off():
    """A hot reload reads the file without the models: the duration is still a string."""
    from boneio.core.events import utcnow

    cfg = config()
    cfg["remote_outputs"][0]["momentary_turn_on"] = "200ms"
    manager, _, bus = await started(cfg)
    output = manager.outputs.get_output("gniazdko")
    assert await output.async_turn_on() is True
    kind, due = output._momentary_due
    assert kind == "ON" and 0 < (due - utcnow()).total_seconds() <= 0.2
    output._cancel_momentary()
    await output._momentary_callback(0, output.async_turn_off)
    assert [p for t, p in bus.sent if t == "zigbee2mqtt/plug/set"] == [{"state": "ON"}, {"state": "OFF"}]


async def test_a_momentary_turn_off_at_its_point_in_time_reports_the_new_state():
    """The scheduler calls back with a datetime: the turn-off still sends its state event."""
    from boneio.core.events import utcnow

    cfg = config()
    cfg["remote_outputs"][0]["momentary_turn_on"] = "30s"
    manager, _, bus = await started(cfg)
    output = manager.outputs.get_output("gniazdko")
    assert await output.async_turn_on() is True
    output._cancel_momentary()
    events = []
    output._event_bus.trigger_event = events.append

    await output._momentary_callback(utcnow(), output.async_turn_off)

    assert output.state == "OFF"
    assert [e.state.state for e in events] == ["OFF"]


async def test_a_pending_momentary_turn_off_carries_over_a_remote_outputs_reload():
    cfg = config()
    cfg["remote_outputs"][0]["momentary_turn_on"] = "30s"
    manager, _, bus = await started(cfg)
    before = manager.outputs.get_output("gniazdko")
    assert await before.async_turn_on() is True
    due = before._momentary_due

    await manager._reload_remote_outputs()

    current = manager.outputs.get_output("gniazdko")
    assert current is not before and current.state == "ON"
    assert before._momentary_action is None
    assert current._momentary_action is not None and current._momentary_due == due
    current._cancel_momentary()
    await current._momentary_callback(0, current.async_turn_off)
    assert [p for t, p in bus.sent if t == "zigbee2mqtt/plug/set"] == [{"state": "ON"}, {"state": "OFF"}]


async def test_a_pending_momentary_turn_stays_with_its_device_when_the_entry_is_repointed():
    """Same id, another entity: the pending turn-off is for the old one, which
    still gets it; the entry's new entity is not switched by it."""
    cfg = config()
    cfg["remote_outputs"][0]["momentary_turn_on"] = "30s"
    manager, _, bus = await started(cfg)
    before = manager.outputs.get_output("gniazdko")
    assert await before.async_turn_on() is True

    cfg["remote_outputs"][0]["output_id"] = f"{BLIND}/state"
    await manager._reload_remote_outputs()

    current = manager.outputs.get_output("gniazdko")
    assert current is not before and current.output_id_on_device == f"{BLIND}/state"
    assert current._momentary_action is None
    assert before._momentary_action is not None
    before._cancel_momentary()
    await before._momentary_callback(0, before.async_turn_off)
    assert [p for t, p in bus.sent if t == "zigbee2mqtt/plug/set"] == [{"state": "ON"}, {"state": "OFF"}]
    assert not [t for t, _ in bus.sent if t.startswith("zigbee2mqtt/blind")]

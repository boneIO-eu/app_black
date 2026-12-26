"""A reload builds everything that can work and says at its end what cannot.

One wrong entry: the others are live, and the error names the entry and why.
At the start of the controller the same entry is only logged.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

_gpiod = MagicMock()
sys.modules.setdefault("gpiod", _gpiod)
sys.modules.setdefault("gpiod.line", _gpiod.line)

from boneio.core.remote.controller_store import ControllerStore  # noqa: E402
from boneio.core.manager.covers import CoverManager  # noqa: E402
from boneio.core.manager.display import DisplayManager  # noqa: E402
from boneio.core.manager.inputs import InputManager  # noqa: E402
from boneio.core.manager.irrigation import IrrigationManager  # noqa: E402
from boneio.core.manager.manager import Manager  # noqa: E402
from boneio.core.manager.outputs import OutputManager  # noqa: E402
from boneio.core.manager.remote import RemoteDeviceManager  # noqa: E402
from boneio.core.manager.remote_input_registrar import RemoteInputRegistrar  # noqa: E402
from boneio.core.manager.scheduler import Scheduler  # noqa: E402
from boneio.core.manager.sensors import SensorManager  # noqa: E402
from boneio.core.manager.sun import SunProvider  # noqa: E402
from boneio.core.manager.templates import TemplateManager  # noqa: E402
from boneio.core.manager.virtual_switches import VirtualSwitchManager  # noqa: E402
from boneio.exceptions import HIDDEN, NEEDS_RESTART, ConfigurationException, NotApplied, ReloadFailed, reason_of  # noqa: E402

THERMOSTAT = {"id": "heating", "platform": "thermostat", "sensor_id": "t1", "output_id": "fan"}
GATE = {"id": "gate", "platform": "gate_cover", "pulse_output": "fan"}
ALARM = {"id": "alarm", "platform": "alarm_control_panel", "codes": [{"name": "me", "code": "9753"}],
         "zones": [{"name": "z", "inputs": []}], "outputs": [{"id": "fan"}]}
GARDEN = {"id": "garden", "zones": [{"id": "lawn", "valve_id": "fan", "run_duration": "5min"}]}


@pytest.fixture
def house():
    """A manager with the outputs ``fan``, ``up`` and ``down``; ``house.config`` is what a reload reads."""
    fake = MagicMock()
    fake.config = {}
    outputs = {}
    for name in ("fan", "up", "down"):
        outputs[name] = MagicMock(output_type="switch", state="OFF", is_remote=False)
        outputs[name].id = name
    fake.outputs.get_output = outputs.get
    fake.outputs.get_output_group = lambda _id: None
    fake.outputs.get_all_outputs.return_value = outputs
    fake._topic_prefix = "boneio/test"
    helper = fake._config_helper = fake.config_helper = MagicMock(topic_prefix="boneio/test", native_api_enabled=False)
    helper.get_config = lambda *_a, **_kw: fake.config
    helper.get_autodiscovery_topics_for_id.return_value = []
    bus = fake._message_bus = fake.message_bus = MagicMock()
    bus.subscribe_and_listen = AsyncMock()
    bus.unsubscribe_and_stop_listen = AsyncMock()
    fake._state_manager = fake.state_manager = MagicMock(get=lambda *a, **k: k.get("default_value", a[2] if len(a) > 2 else None))
    fake.sun = SunProvider(None)
    return fake


def failed(call) -> str:
    """The reason a synchronous reload ends with."""
    with pytest.raises((RuntimeError, ValueError)) as err:
        call()
    return err.value.reason


def readable(why: str, reason) -> None:
    """The reason says ``why``, to a reader as well - unless it ends where somebody else's error begins."""
    assert why in reason
    assert (f"{why}{HIDDEN}" if why.endswith(": ") else why) in reason.for_readers


async def failed_async(reload) -> str:
    with pytest.raises(RuntimeError) as err:
        await reload
    return err.value.reason


# ── templates ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("bad", "why"), [
    ({**THERMOSTAT, "id": "bad", "output_id": "gone"}, "thermostat 'bad': output 'gone' not found"),
    ({**THERMOSTAT, "id": "bad", "sensor_id": ""}, "thermostat 'bad': id, sensor_id(s)"),
    ({**GATE, "id": "bad", "pulse_output": "gone"}, "gate cover 'bad': pulse_output 'gone' not found"),
    ({**GATE, "id": "bad", "control_mode": "separate"}, "gate cover 'bad': open_output or close_output"),
    ({"id": "bad", "platform": "kettle"}, "template 'bad': "),
    ({**THERMOSTAT, "id": ""}, "thermostat '': no id"),
])
async def test_a_template_that_cannot_work_costs_no_other(house, bad, why):
    templates = TemplateManager(house, [])
    house.config = {"template": [bad, THERMOSTAT, ALARM, GATE, {"id": "garden", "platform": "irrigation"}]}

    readable(why, await failed_async(templates.reload_templates()))

    assert [t.id for t in templates.thermostat_manager.items] == ["heating"]
    assert [a.id for a in templates.alarm_manager.items] == ["alarm"]
    assert [g.id for g in templates.gate_manager.items] == ["gate"]
    assert house.event_bus.add_event_listener.call_args.kwargs["entity_id"] == "t1"


async def test_a_template_that_does_not_start_costs_no_other(house, monkeypatch):
    from boneio.components.template.thermostat import BoneIOThermostat

    monkeypatch.setattr(BoneIOThermostat, "start", AsyncMock(side_effect=OSError("no route")))
    templates = TemplateManager(house, [])
    house.config = {"template": [THERMOSTAT, GATE]}

    assert await failed_async(templates.reload_templates()) == "thermostat 'heating': no route"

    assert [g.id for g in templates.gate_manager.items] == ["gate"]


async def test_an_alarm_without_one_of_its_sirens_runs_and_is_told_of(house):
    templates = TemplateManager(house, [])
    house.config = {"template": [{**ALARM, "outputs": [{"id": "siren"}, {"id": "fan"}]}]}

    await templates.reload_templates()
    (why,) = templates.alarms_without()
    assert why == "alarm panel 'alarm': output 'siren' not found"
    # Of an alarm a reader is told nothing but its id.
    assert why.for_readers == "alarm panel 'alarm': an output it names is not found"

    (alarm,) = templates.alarm_manager.items
    assert len(alarm._outputs) == 1


async def test_a_gate_without_its_stop_output_runs_and_is_told_of(house):
    templates = TemplateManager(house, [])
    house.config = {"template": [
        {"id": "gate", "platform": "gate_cover", "control_mode": "separate", "open_output": "fan", "stop_output": "gone"},
    ]}
    assert await failed_async(templates.reload_templates()) == "gate cover 'gate': stop_output 'gone' not found"
    assert [g.id for g in templates.gate_manager.items] == ["gate"]


async def test_an_alarm_without_an_id_shows_its_codes_nowhere(house, caplog):
    caplog.set_level(logging.DEBUG)
    # Longer than any address or id the log may hold: "9753" can be part of one by chance.
    code = "97531864209753186420"
    nameless = {**{k: v for k, v in ALARM.items() if k != "id"}, "codes": [{"name": "me", "code": code}]}
    templates = TemplateManager(house, [nameless, THERMOSTAT])  # at the start, only logged
    assert len(templates.thermostat_manager.items) == 1 and "no id" in caplog.text
    house.config = {"template": [nameless]}

    assert code not in await failed_async(templates.reload_templates())

    assert code not in caplog.text


# ── irrigation ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(("bad", "why"), [
    ({"id": "bad", "zones": [{"id": "z", "valve_id": "gone", "run_duration": "5min"}]},
     "irrigation 'bad': zone 'z': valve 'gone' not found; no zone is left"),
    ({"id": "bad", "zones": []}, "irrigation 'bad': no zone is left"),
    ({"id": "bad", "zones": [{"id": "z", "valve_id": "fan"}], "multiplier": "much"}, "irrigation 'bad': "),
    ({"zones": []}, "irrigation '': no id"),
])
async def test_an_irrigation_controller_that_cannot_work_costs_no_other(house, bad, why):
    irrigation = IrrigationManager(house, [])
    house.config = {"irrigation": [bad, GARDEN]}

    readable(why, await failed_async(irrigation.reload_irrigation()))

    assert list(irrigation.controllers) == ["garden"]


async def test_a_zone_or_water_source_left_out_is_told_of_and_the_rest_waters(house):
    irrigation = IrrigationManager(house, [])
    house.config = {"irrigation": [{
        **GARDEN,
        "zones": [*GARDEN["zones"], {"id": "beds", "valve_id": "gone", "run_duration": "5min"}],
        "water_sources": [{"id": "well", "outputs": ["gone"]}],
    }]}
    why = await failed_async(irrigation.reload_irrigation())
    assert why == ("irrigation 'garden': zone 'beds': valve 'gone' not found; "
                   "water source 'well': output 'gone' not found")
    assert [z.id for z in irrigation.controllers["garden"].zones] == ["lawn"]


async def test_irrigation_says_which_section_the_entry_is_in(house):
    irrigation = IrrigationManager(house, [])
    bad = {"id": "bad", "zones": []}
    house.config = {"irrigation": [GARDEN], "template": [{**bad, "platform": "irrigation"}]}
    with pytest.raises(ReloadFailed) as err:
        await irrigation.reload_irrigation()
    assert err.value.failed == {("template", "irrigation"): "irrigation 'bad': no zone is left"}


def test_irrigation_that_cannot_work_does_not_stop_the_start(house):
    assert list(IrrigationManager(house, [{"id": "bad", "zones": []}, GARDEN]).controllers) == ["garden"]


# ── covers and their groups ──────────────────────────────────────────────

BLIND = {"id": "blind", "open_relay": "up", "close_relay": "down", "open_time": "1s", "close_time": "1s",
         "restore_state": False}


@pytest.mark.parametrize(("bad", "why"), [
    ({**BLIND, "id": "bad", "open_relay": "gone"}, "cover 'bad': open relay 'gone' not found"),
    ({**BLIND, "id": "bad", "close_relay": "gone"}, "cover 'bad': close relay 'gone' not found"),
    ({**BLIND, "id": "bad", "platform": "venetian"}, "cover 'bad': Tilt duration"),
    ({**BLIND, "id": "bad", "open_time": "soon"}, "cover 'bad': "),
])
async def test_a_cover_that_cannot_work_costs_no_other(house, bad, why):
    covers = CoverManager(house, [])
    house.config = {"cover": [bad, BLIND]}
    readable(why, failed(covers.reload_covers))
    assert list(covers.get_all_covers()) == ["blind"]


@pytest.mark.parametrize(("bad", "why"), [
    ({"id": "blind", "covers": ["blind", "far"]}, "cover group 'blind': a cover has this id"),
    ({"id": "bad", "covers": ["gone", "lost"]}, "cover group 'bad': none of its covers exists: gone, lost"),
    ({"covers": ["blind", "far"]}, "cover_group '0': it does not read (id: Field required) and is left out"),
    ({"id": "bad", "covers": ["blind"]},
     "cover_group 'bad': it does not read (covers: List should have at least 2 items after validation, not 1) and is left out"),
])
async def test_a_cover_group_that_cannot_work_costs_no_other(house, bad, why):
    covers = CoverManager(house, [])
    house.config = {"cover": [BLIND]}
    covers.reload_covers()
    house.config = {"cover_group": [bad, {"id": "all", "covers": ["blind", "far"]}]}
    assert failed(covers.reload_cover_groups) == why
    assert "all" in covers.get_all_cover_groups()


async def test_a_cover_group_is_looked_at_again_when_covers_change(house, manager):
    covers = manager.covers = CoverManager(house, [])
    group = {"id": "all", "covers": ["blind", "far"]}
    house.config = {"cover_group": [group], "cover": []}
    result = await manager.reload_config(["cover_group"])
    why = "cover group 'all': none of its covers exists: blind, far"
    assert result["failed_sections"] == [{"section": "cover_group", "error": why}]

    house.config = {"cover_group": [group], "cover": [BLIND]}
    assert (await manager.reload_config(["cover"]))["status"] == "success"
    assert manager.failed_reloads == {} and covers.get_cover_group("all") is not None

    house.config = {"cover_group": [group], "cover": []}
    result = await manager.reload_config(["cover"])
    assert result["reloaded_sections"] == ["cover"]
    assert result["failed_sections"] == [{"section": "cover_group", "error": why}]

    house.config = {"cover_group": [], "cover": []}  # one deleted with its cover is not missed
    assert (await manager.reload_config(["cover"]))["status"] == "success"


async def test_a_cover_group_waits_for_a_remote_cover(house):
    covers = CoverManager(house, [])
    house.config = {"cover_group": [{"id": "all", "covers": ["far", "farther"]}],
                    "remote_outputs": [{"id": "far", "output_type": "cover", "device_id": "d", "output_id": "c"}]}
    covers.reload_cover_groups()
    assert "all" in covers.get_all_cover_groups()


# ── inputs ───────────────────────────────────────────────────────────────


async def test_an_input_that_cannot_work_costs_no_other(house, monkeypatch):
    from boneio.hardware.gpio.input import get_gpio_manager

    gpio = get_gpio_manager(loop=asyncio.get_running_loop())
    monkeypatch.setattr(gpio, "_detectors", {})
    monkeypatch.setattr(gpio, "_inputs", [])
    house.parse_actions = lambda _pin, actions: actions
    monkeypatch.setattr("boneio.core.manager.inputs.DISCOVERY_REMOVAL_PAUSE", 0)
    inputs = InputManager(house, event_pins=[{"id": "in_01", "pin": "P8_7"}], binary_pins=[])
    monkeypatch.setattr(gpio, "_running", True)
    house.config = {
        "event": [{"id": "bad"}, {"id": "in_01", "pin": "P8_7", "name": "Doorbell"}],
        "binary_sensor": [{"id": "new", "pin": "P8_8"}, {"id": "wrong", "pin": "P8_9", "bounce_time": "soon"}],
    }

    why = await failed_async(inputs.reload_inputs())

    assert "event 'bad': no pin" in why
    assert "binary_sensor 'new': its pin P8_8 was not in use at the start; it works after a restart" in why
    assert "binary_sensor 'wrong': " in why
    assert inputs.get_input("in_01").name == "Doorbell"

    # Two of one id: a restart helps neither.
    twice = {"id": "in_01", "pin": "P8_7", "name": "One"}
    house.config = {"event": [twice, {**twice, "pin": "P8_10", "name": "Two"}]}
    why = await failed_async(inputs.reload_inputs())
    assert why == "event 'in_01': two inputs have this id; the first one is used" and not why.restart
    assert inputs.get_input("in_01").name == "One"

    # Still so until the restart, whatever is saved meanwhile.
    house.config = {"event": [{"id": "in_01", "pin": "P8_10"}], "binary_sensor": [{"id": "new", "pin": "P8_8"}]}
    assert await failed_async(inputs.reload_inputs()) == (
        "event 'in_01': it stays on pin P8_7; it moves to P8_10 after a restart; "
        "binary_sensor 'new': its pin P8_8 was not in use at the start; it works after a restart")


#: Entries of which one names what is not there, one fails on an error of somebody else's.
READ_BY_A_KEY = {
    "zones": lambda text: ("irrigation", {"irrigation": [{"id": "g", "zones": [{"id": text, "valve_id": "gone", "run_duration": "5min"}]}]}),
    "foreign": lambda text: ("irrigation", {"irrigation": [
        {"id": "g", "zones": [{"id": "z", "valve_id": "fan", "run_duration": "5min"}],
         "schedule": [{"time": "06:00", "days": text}]}]}),
    "alarm": lambda text: ("template", {"template": [{**ALARM, "outputs": [{"id": text}]}]}),
}


@pytest.mark.parametrize("secret", ["9753", "hunter22", "a" * 64])
@pytest.mark.parametrize("kind", list(READ_BY_A_KEY))
async def test_a_reader_learns_nothing_of_a_secret_by_writing_it_into_an_entry(house, kind, secret):
    """The reason is the same as for any other text there: nothing is masked or withheld for what it holds."""
    told = {}
    for text in (secret, "0000"):
        section, house.config = READ_BY_A_KEY[kind](text)
        owner = TemplateManager(house, []) if section == "template" else IrrigationManager(house, [])
        if section == "template":
            await owner.reload_templates()
            (why,) = owner.alarms_without()
        else:
            why = await failed_async(owner.reload_irrigation())
        assert text in why  # an administrator reads it
        told[text] = why.for_readers.replace(text, "<what I wrote>")
    assert told[secret] == told["0000"]
    assert HIDDEN in told[secret] or kind != "foreign"
    if kind != "zones":
        assert "<what I wrote>" not in told[secret]


# ── sensors ──────────────────────────────────────────────────────────────


@pytest.fixture
def sensors(house):
    manager = SensorManager.__new__(SensorManager)
    manager._manager = house
    manager._dallas_sensors, manager._temp_sensors, manager._sun_sensors = [], [], []
    manager._adc_sensors, manager._virtual_energy_sensors, manager._virtual_energy_sensor_configs = [], [], []
    return manager


async def test_a_one_wire_sensor_that_cannot_work_costs_no_other(house, sensors, monkeypatch):
    import boneio.hardware.onewire as onewire

    def build(address, id, name, **_kw):
        if address == "bad":
            raise ValueError("not an address")
        return SimpleNamespace(_address=address, id=id, name=name, async_update=AsyncMock())

    monkeypatch.setattr(onewire, "DallasSensor", build)
    house.config = {"sensor": [{"id": "a", "address": "bad"}, {"id": "b"}, {"id": "c", "address": "28-1"}]}
    why = await failed_async(sensors.reload_dallas_sensors())
    assert why == "sensor 'b': no address; sensor 'a': not an address"
    assert why.for_readers == f"sensor 'b': no address; sensor 'a': {HIDDEN}"
    assert [s.id for s in sensors.get_dallas_sensors()] == ["c"]


async def test_an_analog_sensor_that_cannot_work_costs_no_other(house, sensors, monkeypatch):
    import boneio.hardware.analog as analog

    def build(pin, id, name, **_kw):
        if pin == "P9_35":
            raise ValueError("Invalid ADC pin")
        return SimpleNamespace(_pin=pin, id=id, name=name, state=None)

    monkeypatch.setattr(analog, "GpioADCSensor", build)
    monkeypatch.setattr(analog, "initialize_adc", lambda: None)
    house.config = {"adc": [{"id": "a", "pin": "P9_35"}, {"id": "b"}, {"id": "c", "pin": "P9_33"}]}
    why = await failed_async(sensors.reload_adc_sensors())
    assert why == "adc 'b': no pin; adc 'a': Invalid ADC pin"
    assert [s.id for s in sensors.get_adc_sensors()] == ["c"]


async def test_an_analog_sensor_taken_out_or_renamed_stops_and_is_built_anew(house, sensors, monkeypatch):
    import boneio.hardware.analog as analog

    def build(pin, id, name, **_kw):
        return SimpleNamespace(_pin=pin, id=id, name=name, state=None, stop_updates=MagicMock(), show_in_ha=False)

    monkeypatch.setattr(analog, "GpioADCSensor", build)
    monkeypatch.setattr(analog, "initialize_adc", lambda: None)
    house.config = {"adc": [{"id": "a", "pin": "P9_33"}, {"id": "b", "pin": "P9_35"}]}
    await sensors.reload_adc_sensors()
    old = {s.id: s for s in sensors.get_adc_sensors()}

    house.config = {"adc": [{"id": "c", "pin": "P9_33"}]}
    await sensors.reload_adc_sensors()

    assert [(s.id, s._pin) for s in sensors.get_adc_sensors()] == [("c", "P9_33")]
    # A sensor's topic is set as it is built: a new id is a new sensor.
    old["a"].stop_updates.assert_called_once()
    old["b"].stop_updates.assert_called_once()


async def test_an_energy_sensor_that_cannot_work_costs_no_other(house, sensors, monkeypatch):
    monkeypatch.setattr(sensors, "_publish_virtual_energy_discovery", MagicMock())
    monkeypatch.setattr(sensors, "_broadcast_virtual_energy_states", AsyncMock())
    monkeypatch.setattr("boneio.components.sensor.VirtualEnergySensor",
                        lambda id, output, **kw: SimpleNamespace(id=id, output_id=output.id, name=kw["name"],
                                                                 _power_usage=kw["power_usage"]))
    good = {"id": "ves", "name": "Ves", "output_id": "fan", "sensor_type": "power", "power_usage": "60W"}
    house.config = {"virtual_energy_sensor": [
        good, {**good, "id": "far", "output_id": "gone"}, {**good, "name": "Again"}, {**good, "id": "odd", "power_usage": "much"},
    ]}
    why = await failed_async(sensors.reload_virtual_energy_sensors())
    assert "virtual energy sensor 'far': output 'gone' not found" in why
    assert "virtual energy sensor 'ves': another one has this id" in why
    assert "virtual_energy_sensor 'odd': " in why
    assert [(s.id, s.name) for s in sensors.get_virtual_energy_sensors()] == [("ves", "Ves")]

    house.config = {"virtual_energy_sensor": [{**good, "output_id": "gone"}]}
    why = await failed_async(sensors.reload_virtual_energy_sensors())
    assert why == "virtual energy sensor 'ves': output 'gone' not found, it still follows 'fan'"


# ── remote devices, their inputs and outputs ─────────────────────────────


async def test_a_remote_device_that_cannot_work_costs_no_other(tmp_path):
    devices = RemoteDeviceManager(controllers=ControllerStore(tmp_path / "controllers.json"))
    good = {"id": "good", "protocol": "mqtt"}
    why = await failed_async(devices.reload([
        {"id": "lox", "protocol": "lox"}, {"id": "odd", "protocol": "smoke"}, {"id": "can", "protocol": "can"},
        {"id": "esp", "protocol": "esphome_api", "esphome_api": {"encryption_key": "c2VrcmV0"}},
        {"protocol": "mqtt"}, good, {**good, "name": "Again"},
    ]))
    assert "remote device 'lox': the lox protocol is not implemented yet" in why
    assert "remote device 'odd': unknown protocol 'smoke'" in why
    assert "remote device 'can': no valid can.serial" in why
    assert "remote device 'esp': no host in esphome_api" in why and "c2VrcmV0" not in why
    assert "remote device '': no id" in why
    assert "remote device 'good': two devices have this id; 'Again' is used, not 'good'" in why
    assert list(devices.get_all_devices()) == ["good"]


def _far(**more):
    return {"device_id": "dev", "input_id": "in_01", "remote_source": "mqtt", **more}


async def test_a_remote_input_that_cannot_work_costs_no_other_and_one_without_its_device_waits(house):
    device = SimpleNamespace(topic_prefix="boneio/dev", protocol="mqtt")
    devices = SimpleNamespace(get_device={"dev": device}.get)
    house.canopen = None
    house.config = {"remote_devices": [{"id": "dev"}, {"id": "away"}]}
    house.lacks_device = lambda entry: Manager.lacks_device(
        SimpleNamespace(remote_devices=devices, _config_helper=house._config_helper), entry)
    inputs = {"door": object()}
    errors: list[str] = []
    RemoteInputRegistrar(house).register_all(inputs, devices, [
        _far(id="door"), _far(id="", device_id=""), _far(id="z", remote_source="zigbee2mqtt"), _far(id="c", remote_source="can"),
        _far(id="odd", remote_source="smoke"), _far(id="off", device_id="away"), _far(id="good"),
        _far(id="lost", device_id="removed"),
    ], errors)
    assert set(inputs) == {"door", "good"}
    text = "; ".join(errors)
    assert "remote input 'lost': its device 'removed' is not in remote_devices" in text
    for bad in ("door", "in_01", "z", "c", "odd"):
        assert f"remote input '{bad}': " in text
    assert "'off'" not in text


@pytest.fixture
def remote(house):
    """A real manager's remote outputs, over the house's outputs and covers."""
    manager = Manager.__new__(Manager)
    manager._config_helper = house._config_helper
    manager.templates = MagicMock(alarms_without=lambda: [])
    manager._event_bus, manager._message_bus, manager._topic_prefix = MagicMock(), MagicMock(), "boneio/test"
    manager.remote_devices = MagicMock(follow_covers=AsyncMock())
    manager.remote_devices.get_device.return_value = None
    manager.outputs = OutputManager.__new__(OutputManager)
    manager.outputs._manager = manager
    manager.outputs._outputs = {"fan": house.outputs.get_output("fan")}
    manager.outputs._configured_output_groups = {}
    manager.outputs._interlock_manager = MagicMock(groups={})
    manager.covers = MagicMock(_covers={}, get_controllable=lambda _id: None)
    manager._reload_reasons = {}
    manager._hardware_errors = []
    return manager


async def test_a_remote_output_that_cannot_work_costs_no_other_and_one_without_its_device_waits(house, remote):
    house.config = {"remote_devices": [{"id": "dev"}, {"id": "away"}], "remote_outputs": [
        {"id": "fan", "device_id": "dev", "output_id": "1", "remote_source": "mqtt"},
        {"id": "bad", "device_id": "", "output_id": "1", "remote_source": "mqtt"},
        {"id": "soon", "device_id": "dev", "output_id": "2", "remote_source": "mqtt", "momentary_turn_on": "soon"},
        {"id": "good", "device_id": "away", "output_id": "3", "remote_source": "mqtt"},
        {"id": "lost", "device_id": "removed", "output_id": "3", "remote_source": "mqtt"},
    ]}
    why = await failed_async(remote._reload_remote_outputs())
    assert "remote output 'fan': another output has this id" in why
    assert "remote_outputs 'bad': remote_outputs[0].device_id: Field required" in why
    assert "remote_outputs 'soon': " in why and "'good'" not in why
    assert "remote output 'lost': its device 'removed' is not in remote_devices" in why
    assert set(remote.outputs._outputs) == {"fan", "good", "lost"}


# ── virtual switches, schedules, thresholds, location, display ───────────


async def test_a_virtual_switch_that_cannot_work_costs_no_other(house):
    switches = house.virtual_switches = VirtualSwitchManager(house)
    why = await failed_async(switches.reload([{"icon": "x"}, {"id": "a"}, {"id": "a"}, {"id": "b"}]))
    assert why == "virtual switch '': no id or name; virtual switch 'a': another one has this id"
    assert [s.id for s in switches.all()] == ["a", "b"]


async def test_a_schedule_that_cannot_work_costs_no_other(house, monkeypatch):
    house.parse_actions = lambda _id, actions: {"fire": [a for a in actions["fire"] if a != "gone"]}
    house.loop = asyncio.get_running_loop()
    monkeypatch.setattr(SunProvider, "clock_ready", lambda *_a: True)
    scheduler = Scheduler(house, [])
    scheduler._running = True
    good = {"id": "good", "trigger": {"type": "time", "at": "23:00"}, "actions": ["go"]}
    why = await failed_async(scheduler.reload([
        {**good, "id": "idle", "actions": ["gone"]}, {**good, "id": "sun", "trigger": {"type": "sun", "event": "sunset"}},
        {**good, "id": "odd", "catch_up": "soon"}, {**good, "id": "off", "enabled": False, "actions": ["gone"]}, good,
    ]))
    assert "schedule 'idle': none of its actions can run" in why
    assert "schedule 'sun': a sun trigger needs the location" in why
    assert "schedule 'odd': " in why and "'off'" not in why
    assert next(e for e in scheduler._entries if e.id == "good").next_fire is not None
    scheduler.stop()


async def test_a_schedule_that_cannot_be_planned_is_told_once_the_clock_is_set(house):
    house.sun = MagicMock(configured=False)
    house.sun.clock_ready.return_value = False
    house.append_task = MagicMock()
    house.parse_actions = lambda _pin, actions: actions
    sunset = {"id": "eve", "trigger": {"type": "sun", "event": "sunset"}, "actions": [{"action": "mqtt"}]}
    scheduler = Scheduler(house, [sunset])
    house.sun.clock_ready.return_value = False
    await scheduler.start()
    house.keep_failed.assert_not_called()
    house.sun.clock_ready.return_value = True
    scheduler._next_fire = MagicMock(side_effect=NotApplied("no location is set"))
    scheduler._plan()
    house.keep_failed.assert_called_once_with({("schedule", "schedule"): ["schedule 'eve': no location is set"]})
    scheduler._plan()  # every minute from then on
    house.keep_failed.assert_called_once()


async def test_schedules_added_to_a_controller_that_had_none_are_armed_and_the_wrong_ones_told_of(house, monkeypatch):
    house.parse_actions = lambda _id, actions: actions
    house.loop = asyncio.get_running_loop()
    monkeypatch.setattr(SunProvider, "clock_ready", lambda *_a: True)
    house.scheduler = Scheduler(house, [])  # never started
    good = {"id": "good", "name": "Good", "trigger": {"type": "time", "at": "23:00"},
            "actions": [{"action": "output", "boneio_output": "fan"}]}
    house.config = {"schedule": [
        {**good, "id": "odd", "catch_up": "soon"}, {**good, "id": "sun", "trigger": {"type": "sun", "event": "sunset"}}, good]}
    why = await failed_async(Manager._reload_schedule(house))
    assert "schedule 'odd': " in why and "schedule 'sun': a sun trigger needs the location" in why
    assert next(e for e in house.scheduler._entries if e.id == "good").next_fire is not None
    house.scheduler.stop()


async def test_a_threshold_that_cannot_work_costs_no_other(house):
    inputs = {"door": object()}
    errors: list[str] = []
    RemoteInputRegistrar(house).register_thresholds(
        inputs, [{"id": "door", "sensor_id": "t1"}, {"id": "bad"}, {"id": "warm", "sensor_id": "t1", "above": 25}], errors)
    assert errors[0] == "threshold 'door': an input has this id" and errors[1].startswith("threshold 'bad': ")
    assert set(inputs) == {"door", "warm"}


def test_a_location_that_cannot_be_used_is_told_of(house):
    house.config = {"location": {"latitude": 152.0, "longitude": 21.0}}
    house.sensors.configure_sun_sensors = MagicMock()
    assert "location" in failed(lambda: Manager._reload_location(house))
    house.sensors.configure_sun_sensors.assert_called_once()
    house.config = {}
    Manager._reload_location(house)


def test_a_display_that_cannot_be_reloaded_is_told_of(house):
    display = DisplayManager.__new__(DisplayManager)
    display._manager, display._oled, display._screens, display._input_groups = house, None, [], []
    house.config = {"oled": {"enabled": False}}
    display.reload_oled()
    house.config = {}
    display.reload_oled()
    house.config = {"oled": {"enabled": True}}
    assert failed(display.reload_oled).restart
    display._oled = MagicMock()
    display._configure_screen_order = MagicMock(side_effect=ValueError("no such screen"))
    with pytest.raises(ValueError, match="no such screen"):
        display.reload_oled()


def test_the_display_is_reloaded_as_a_start_would_set_it_up(house):
    display = DisplayManager.__new__(DisplayManager)
    display._manager, display._oled, display._screens, display._input_groups = house, MagicMock(), ["cpu"], []
    house.outputs.grouped_outputs_by_expander = {}
    # Milliseconds without a unit; the screens a file does not name are the default ones.
    house.config = {"oled": {"screensaver_timeout": 90000}}
    display.reload_oled()
    assert display._oled._sleep_timeout.total_in_seconds == 90
    assert display._screens == ["uptime", "network", "ina", "cpu", "disk", "memory", "swap", "outputs"]

    house.config = {"oled": {"screensaver_timeout": "soon"}}
    readable("oled: ", failed(display.reload_oled))
    assert display._oled.shutdown.call_count == 0 and display._oled._sleep_timeout.total_in_seconds == 90


async def test_an_input_whose_pin_is_not_read_is_named(house, monkeypatch):
    from boneio.hardware.gpio.input import get_gpio_manager

    gpio = get_gpio_manager(loop=asyncio.get_running_loop())
    monkeypatch.setattr(gpio, "_detectors", {})
    monkeypatch.setattr(gpio, "_inputs", [])
    monkeypatch.setattr(gpio, "_requests", {})
    house.parse_actions = lambda _pin, actions: actions
    inputs = InputManager(house, event_pins=[{"id": "bell", "pin": "P8_7"}, {"id": "no_pin"}],
                          binary_pins=[{"boneio_input": "IN_02", "pin": "P8_12"}])
    assert inputs.failed_at_start["input", "input"] == ["event 'no_pin': no pin"]
    assert inputs.silent() == ["bell", "in_02"]  # the lines are not requested yet
    monkeypatch.setattr(gpio, "_running", True)
    (bell, door) = [definition.chip for definition in gpio._inputs]
    assert bell != door
    monkeypatch.setattr(gpio, "_requests", {bell: MagicMock()})
    assert inputs.silent() == ["in_02"]  # the other chip was refused


# ── the manager ──────────────────────────────────────────────────────────


@pytest.fixture
def manager(house):
    m = Manager.__new__(Manager)
    m._pending_delayed_actions = {}
    m._reload_lock = asyncio.Lock()
    m._config_helper = house._config_helper
    m._config_helper.reload_config = lambda: house.config
    m._reload_reasons = {}
    m._hardware_errors = []
    for name in ("outputs", "covers", "inputs", "modbus", "sensors", "display", "usage_history", "templates", "irrigation"):
        setattr(m, name, MagicMock())
    m.templates.reload_templates = AsyncMock()
    m.templates.alarms_without.return_value = []
    m.irrigation.reload_irrigation = AsyncMock()
    m._publish_discovery_for_sections = AsyncMock()
    return m


@pytest.mark.parametrize("asked", ["output", "output_group", "event", "binary_sensor", "input"])
def test_the_models_of_all_that_is_reloaded_are_built_off_the_loop(manager, monkeypatch, asked):
    built: set[str] = set()
    monkeypatch.setattr("boneio.core.manager.manager.build_models", built.update)
    manager._read_for_reload([asked])
    assert built >= ({"output", "output_group"} if "output" in asked else {"event", "binary_sensor"})


async def test_what_failed_is_kept_until_the_section_is_reloaded(manager):
    manager.outputs.reload_outputs.side_effect = RuntimeError("output 'a': no")
    result = await manager.reload_config(["output_group", "cover"])
    assert result["status"] == "partial" and result["reloaded_sections"] == ["cover"]
    assert result["failed_sections"] == [{"section": "output_group", "error": "output 'a': no"}]
    assert manager.failed_reloads == {"output": "output 'a': no"}
    # What is live of a section with one wrong entry is announced to the neighbours.
    assert set(manager._publish_discovery_for_sections.await_args.args[0]) == {"output_group", "cover"}

    manager.inputs.reload_inputs.side_effect = KeyError()
    await manager.reload_config(["binary_sensor"])
    assert manager.failed_reloads == {"output": "output 'a': no", "input": "KeyError"}

    manager.outputs.reload_outputs.side_effect = manager.inputs.reload_inputs.side_effect = None
    assert (await manager.reload_config(["output", "event"]))["status"] == "success"
    assert manager.failed_reloads == {}


async def test_irrigation_is_reloaded_when_a_template_fails_and_each_is_told_of(manager):
    manager.templates.reload_templates.side_effect = RuntimeError("thermostat 'a': no")
    manager.irrigation.reload_irrigation.side_effect = ReloadFailed(
        {("template", "irrigation"): "irrigation 'b': no", ("irrigation", "irrigation"): "irrigation 'c': no"})
    result = await manager.reload_config(["template"])
    assert result["status"] == "error"
    assert manager.failed_reloads == {"template": "thermostat 'a': no; irrigation 'b': no", "irrigation": "irrigation 'c': no"}
    assert {f["section"]: f["error"] for f in result["failed_sections"]} == manager.failed_reloads

    manager.templates.reload_templates.side_effect = manager.irrigation.reload_irrigation.side_effect = None
    await manager.reload_config(["template"])
    assert manager.failed_reloads == {}


async def test_the_reasons_of_two_reloads_in_one_call_are_all_told(manager):
    manager.templates.reload_templates.side_effect = RuntimeError("thermostat 'a': no")
    manager.irrigation.reload_irrigation.side_effect = ReloadFailed({("template", "irrigation"): "irrigation 'b': no"})
    result = await manager.reload_config(["template", "irrigation"])
    assert result["failed_sections"] == [
        {"section": "template", "error": "thermostat 'a': no; irrigation 'b': no"}]
    assert result["reloaded_sections"] == ["irrigation"]


async def test_irrigation_in_the_template_section_put_right_by_its_own_reload_is_dropped(manager):
    manager.templates.reload_templates.side_effect = RuntimeError("thermostat 'a': no")
    manager.irrigation.reload_irrigation.side_effect = ReloadFailed({("template", "irrigation"): "irrigation 'b': no"})
    await manager.reload_config(["template"])
    manager.irrigation.reload_irrigation.side_effect = None
    assert (await manager.reload_config(["irrigation"]))["status"] == "success"
    assert manager.failed_reloads == {"template": "thermostat 'a': no"}


async def test_a_device_reload_blames_the_section_an_entry_is_in(house, remote):
    remote._reload_lock, remote._pending_delayed_actions = asyncio.Lock(), {}
    remote._config_helper.reload_config = lambda: house.config
    remote._publish_discovery_for_sections = AsyncMock()
    remote.modbus = remote.sensors = remote.irrigation = remote.display = remote.usage_history = MagicMock()
    remote.canopen = None
    remote.inputs = MagicMock(_inputs={})
    remote.inputs._remote_registrar.stop = remote.inputs._remote_registrar.start = AsyncMock()
    remote.remote_devices._warm_backends = AsyncMock()
    remote.remote_devices.reload = AsyncMock()
    house.config = {"remote_devices": [], "remote_outputs": [{"id": "bad"}]}

    result = await remote.reload_config(["remote_devices"])

    assert result["reloaded_sections"] == ["remote_devices"] and result["status"] == "partial"
    assert [f["section"] for f in result["failed_sections"]] == ["remote_outputs"]
    house.config = {"remote_devices": [], "remote_outputs": []}
    assert (await remote.reload_config(["remote_outputs"]))["status"] == "success"
    assert remote.failed_reloads == {}


async def test_a_section_no_reload_applies_is_not_said_to_be_applied(manager):
    result = await manager.reload_config(["pca9685", "cover"])
    assert result["status"] == "partial" and result["reloaded_sections"] == ["cover"]
    assert "restart" in result["failed_sections"][0]["error"] and result["failed_sections"][0]["error"].restart
    assert (await manager.reload_config(["mcp"]))["status"] == "success"


async def test_a_section_only_a_restart_applies_is_kept_unless_the_save_keeps_it_or_it_is_none(manager):
    # The configuration helper keeps those of RESTART_REQUIRED_SECTIONS, also when they are put back.
    await manager.reload_config(["pca9685", "mqtt", "no_such_section"])
    assert manager.failed_reloads == {"pca9685": NEEDS_RESTART} and manager.failed_reloads["pca9685"].restart


async def test_files_that_load_again_are_not_said_not_to(manager):
    good = manager._config_helper.reload_config
    manager._config_helper.reload_config = MagicMock(side_effect=ConfigurationException("config.yaml, line 9"))
    await manager.reload_config(["cover"])
    await manager.reload_config(["output", "cover"])
    manager._config_helper.reload_config = good

    assert (await manager.reload_config(["output"]))["status"] == "success"
    # What was to be reloaded then is still not applied.
    (why,) = manager.failed_reloads.values()
    assert list(manager.failed_reloads) == ["cover"] and "line 9" not in why
    assert "not reloaded since" in why.for_readers and not why.restart

    assert (await manager.reload_config(["cover"]))["cleared_sections"] == ["cover"]
    assert manager.failed_reloads == {}


async def test_a_reason_found_since_is_not_taken_for_that_of_the_files(manager):
    good = manager._config_helper.reload_config
    manager._config_helper.reload_config = MagicMock(side_effect=ConfigurationException("config.yaml, line 9"))
    await manager.reload_config(["cover"])
    await manager._reload_by_button("cover", MagicMock(side_effect=ValueError("cover 'a': no")))
    manager._config_helper.reload_config = good
    await manager.reload_config(["output"])
    assert manager.failed_reloads == {"cover": "cover 'a': no"}


ALARM_CONFIG = "template:\n  - {id: alarm, platform: alarm_control_panel, arming_time: hunter2}\n"


@pytest.mark.parametrize(("config", "place"), [
    (ALARM_CONFIG, "template"),
    ("output:\n  - {id: hunter2, kind: gpio, pin: 30}\n", "output"),
    ("schedule:\n  - {name: hunter2, trigger: {type: time, at: '7:00'}, actions: [{action: virtual_switch, "
     "action_virtual_switch: 'ON', boneio_virtual_switch: gone}]}\n", "virtual switches"),
], ids=["a section", "an output's type", "a reference"])
def test_a_configuration_that_is_wrong_names_only_the_place_to_a_reader(tmp_path, config, place):
    from boneio.core.config.yaml_util import load_config_from_file

    file = tmp_path / "config.yaml"
    file.write_text("boneio: {name: t, config_version: 12}\n" + config, encoding="utf-8")
    with pytest.raises(ConfigurationException) as err:
        load_config_from_file(str(file))
    assert "hunter2" in err.value.reason or "output[0].output_type" in err.value.reason
    told = reason_of(err.value).for_readers
    assert place in told and "hunter2" not in told and "gone" not in told


def test_the_log_says_all_that_is_wrong_with_a_configuration(tmp_path, caplog):
    from boneio.core.manager.canopen import _store_sdo_config
    from boneio.webui.routes.config_core import _do_cache_rebuild

    file = tmp_path / "config.yaml"
    file.write_text("boneio: {name: t, config_version: 12}\n" + ALARM_CONFIG, encoding="utf-8")
    for attempt in (lambda: _do_cache_rebuild(str(file)), lambda: _store_sdo_config(str(file), file.read_text())):
        caplog.clear()
        attempt()
        assert "template[0].arming_time: " in caplog.text


@pytest.mark.parametrize(("asked", "sections"), [
    (["output", "event"], {"output", "input"}),
    (None, {"output", "cover", "input", "modbus_devices", "sensor", "cover_group"}),
])
async def test_files_that_do_not_load_fail_every_section_asked_for(manager, asked, sections):
    def broken():
        raise ConfigurationException("config.yaml, line 9", reason="config.yaml, line 9: !!hunter2")

    manager._config_helper.reload_config = broken
    result = await manager.reload_config(asked)
    assert result["status"] == "error" and result["failed_sections"] == []
    assert result["message"] == "config.yaml, line 9" and "hunter2" in result["reason"]
    assert set(manager.failed_reloads) == sections
    for why in manager.failed_reloads.values():
        assert "hunter2" in why and why.for_readers == "config.yaml, line 9"


async def test_files_that_do_not_load_are_no_reason_a_reload_could_not_take_back(manager):
    manager._config_helper.reload_config = MagicMock(side_effect=ConfigurationException("config.yaml, line 9"))
    await manager.reload_config(["pca9685", "no_such_section", "cover"])
    assert list(manager.failed_reloads) == ["cover"]


async def test_an_error_nobody_worded_for_readers_is_not_the_message_of_a_failed_load(manager):
    manager._config_helper.reload_config = MagicMock(side_effect=ValueError("password hunter2"))
    result = await manager.reload_config(["output"])
    assert result["message"] == HIDDEN and "hunter2" in result["reason"]
    assert manager.failed_reloads["output"].for_readers == HIDDEN


@pytest.mark.parametrize("button", ["inputs_reload", "cover_reload", "outputs_reload"])
async def test_a_reload_button_with_a_wrong_entry_logs_it_and_nothing_more(manager, caplog, button):
    manager.inputs.reload_inputs = AsyncMock(side_effect=RuntimeError("entry 'a': no"))
    manager.outputs.reload_outputs = AsyncMock(side_effect=RuntimeError("entry 'a': no"))
    manager.covers.reload_covers = MagicMock(side_effect=RuntimeError("entry 'a': no"))
    unhandled: list = []
    asyncio.get_running_loop().set_exception_handler(lambda _loop, context: unhandled.append(context))
    manager._topic_prefix = "boneio/test"
    manager._config_helper.receive_boneio_autodiscovery = False
    manager._config_helper.cmd_topic_prefix = "boneio/test/cmd/"

    await manager.receive_message(f"boneio/test/cmd/button/{button}/set", button)
    for _ in range(5):
        await asyncio.sleep(0)
    import gc
    gc.collect()

    assert "entry 'a': no" in caplog.text and unhandled == []
    # As any reload: kept, until one of the section succeeds.
    section = {"inputs_reload": "input", "cover_reload": "cover", "outputs_reload": "output"}[button]
    assert manager.failed_reloads == {section: "entry 'a': no"}
    manager.inputs.reload_inputs.side_effect = manager.outputs.reload_outputs.side_effect = None
    manager.covers.reload_covers.side_effect = None
    await manager.receive_message(f"boneio/test/cmd/button/{button}/set", button)
    for _ in range(5):
        await asyncio.sleep(0)
    assert manager.failed_reloads == {}


async def test_a_clean_reload_names_what_it_put_right_beside_what_was_asked(house, remote):
    remote._reload_lock, remote._pending_delayed_actions = asyncio.Lock(), {}
    remote._config_helper.reload_config = lambda: house.config
    remote._publish_discovery_for_sections = AsyncMock()
    remote.modbus = remote.sensors = remote.irrigation = remote.display = remote.usage_history = MagicMock()
    remote.canopen = None
    remote.inputs = MagicMock(_inputs={})
    remote.inputs._remote_registrar.stop = remote.inputs._remote_registrar.start = AsyncMock()
    remote.remote_devices._warm_backends = AsyncMock()
    remote.remote_devices.reload = AsyncMock()
    house.config = {"remote_devices": [], "remote_outputs": [{"name": "no id"}]}
    await remote.reload_config(["remote_outputs"])
    assert set(remote.failed_reloads) == {"remote_outputs"}
    house.config = {"remote_devices": [], "remote_outputs": []}
    result = await remote.reload_config(["remote_devices"])
    assert result["cleared_sections"] == ["remote_outputs"]

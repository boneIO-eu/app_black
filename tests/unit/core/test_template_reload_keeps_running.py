"""A reload of templates rebuilds what changed and leaves the rest running.

Real managers on a real config.yaml: the start reads it as an application
start does (validated, defaults filled in), a reload the fast way. An armed
alarm or a running cycle must not notice that another entry was saved.
"""

from __future__ import annotations

import asyncio
import copy
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml

_gpiod_mock = MagicMock()
for mod in ("gpiod", "gpiod.line", "gpiod.chip", "gpiod.edge_event"):
    sys.modules.setdefault(mod, _gpiod_mock)

from boneio.components.irrigation.controller import ControllerState  # noqa: E402
from boneio.components.template.alarm_panel import CODE_LOCKED, CODE_OK  # noqa: E402
from boneio.core.config.config_helper import ConfigHelper  # noqa: E402
from boneio.core.config.yaml_util import load_config_from_file  # noqa: E402
from boneio.core.manager.irrigation import IrrigationManager  # noqa: E402
from boneio.core.manager.manager import Manager  # noqa: E402
from boneio.core.manager.outputs import OutputManager  # noqa: E402
from boneio.core.manager.templates import TemplateManager  # noqa: E402
from boneio.core.messaging.local import LocalMessageBus  # noqa: E402
from boneio.core.state import StateManager  # noqa: E402
from boneio.core.utils.timeperiod import read_clock_time  # noqa: E402
from boneio.exceptions import ReloadFailed  # noqa: E402

ALARM = {
    "id": "alarm", "platform": "alarm_control_panel", "area": "hall",
    "arming_time": "50ms", "delay_time": "50ms", "trigger_time": "150ms",
    "codes": [{"name": "me", "code": "9753"}],
    "outputs": [{"id": "siren"}],
    "zones": [
        {"name": "door", "inputs": ["in_01"], "arm_modes": ["armed_away"]},
        {"name": "hall", "inputs": ["in_02"], "arm_modes": ["armed_away"], "entry_delay": True},
    ],
}
HEATING = {"id": "heating", "platform": "thermostat", "sensor_id": "t1", "output_id": "heater"}
GATE = {"id": "gate", "platform": "gate_cover", "pulse_output": "motor", "closed_sensor": "in_03"}
GARDEN = {
    "id": "garden", "platform": "irrigation", "name": "",
    "zones": [{"id": "lawn", "valve_id": "valve_1", "run_duration": "5min"},
              {"id": "beds", "valve_id": "valve_2", "run_duration": "5min"}],
    "water_sources": [{"id": "well", "outputs": ["pump"]}],
    "schedule": [{"time": "06:00"}],
}
YARD = {
    "id": "yard", "platform": "irrigation", "zones": [{"id": "trees", "valve_id": "valve_3", "run_duration": "5min"}],
    "water_sources": [{"id": "well", "outputs": ["pump"]}],
}
WARMER = {**HEATING, "target_temperature": 23.0}
PIN = '{"action": "%s", "code": "9753"}'


class Relay:
    def __init__(self, relay_id: str) -> None:
        self.id = relay_id
        self.state = "OFF"
        self.calls: list[str] = []

    async def async_turn_on(self, timestamp=None) -> bool:
        self.calls.append("ON")
        self.state = "ON"
        return True

    async def async_turn_off(self, timestamp=None) -> bool:
        self.calls.append("OFF")
        self.state = "OFF"
        return True


class States:
    """The states in memory, by ``(type, id)``."""

    def __init__(self, store: StateManager) -> None:
        self._store = store

    def __getitem__(self, key: tuple[str, str]) -> object:
        return self._store.state[key[0]][key[1]]

    def __contains__(self, key: tuple[str, str]) -> bool:
        return key[1] in self._store.state.get(key[0], {})

    def update(self, values: dict[tuple[str, str], object]) -> None:
        for (kind, name), value in values.items():
            self._store.state.setdefault(kind, {})[name] = value


class House:
    """The managers a template reload goes through, started from a config file."""

    def __init__(self, path) -> None:
        self.file = path / "config.yaml"
        self.store = StateManager(str(path / "state.json"))
        self.states = States(self.store)
        self.sent: list[tuple[str, object]] = []

    def write(self, *template, **sections) -> None:
        text = yaml.safe_dump({"boneio": {"name": "house"}, "template": list(template), **sections}, sort_keys=False)
        self.file.write_text(text.replace("'!secret pin'", "!secret pin"), encoding="utf-8")

    async def start(self, *template, **sections) -> House:
        self.write(*template, **sections)
        self.helper = ConfigHelper(name="house", serial_override="blk0001", config_file_path=str(self.file))
        config = self.helper.get_config()
        self.helper.set_areas(config.get("areas", []))
        self.outputs = OutputManager.__new__(OutputManager)
        names = ("siren", "heater", "motor", "valve_1", "valve_2", "valve_3", "pump")
        self.outputs._outputs = {name: Relay(name) for name in names}
        self.outputs._configured_output_groups = {}
        self.bus = LocalMessageBus()
        self.manager = m = SimpleNamespace(
            _config_helper=self.helper, config_helper=self.helper, message_bus=self.bus, outputs=self.outputs,
            inputs=MagicMock(_inputs={}, get_all_inputs=dict),
            event_bus=MagicMock(_loop=asyncio.get_running_loop()),
            state_manager=self.store,
            send_message=lambda topic, payload, retain=False: self.sent.append((topic, payload)),
        )
        m.publish_ha_discovery = lambda **kw: Manager.publish_ha_discovery(m, **kw)
        template = config.get("template", [])
        m.templates = self.templates = TemplateManager(m, [e for e in template if e["platform"] != "irrigation"])
        m.irrigation = self.irrigation = IrrigationManager(
            m, config.get("irrigation", []) + [e for e in template if e["platform"] == "irrigation"])
        await Manager.start_automations(SimpleNamespace(
            templates=m.templates, irrigation=m.irrigation, _switch_returns_armed=True))
        return self

    async def reload(self) -> dict[str, str]:
        """What a save of the section does; the reasons it ends with, by section."""
        self.helper.set_areas(self.helper.reload_config().get("areas", []))
        failed: dict[str, str] = {}
        try:
            await Manager._reload_templates_and_irrigation(self.manager)
        except ReloadFailed as err:
            failed = {section: str(why) for (section, _), why in err.failed.items()}
        # As Manager._reload_section adds them.
        for why in self.templates.alarms_without():
            failed["template"] = "; ".join(filter(None, [failed.get("template"), str(why)]))
        return failed

    async def save(self, *template, **sections) -> dict[str, str]:
        self.write(*template, **sections)
        return await self.reload()

    def relay(self, name: str) -> Relay:
        return self.outputs._outputs[name]

    def announced(self, entity_id: str) -> list[str]:
        return [ha_type for ha_type, _ in self.helper.get_autodiscovery_topics_for_id(entity_id)]

    @property
    def alarm(self):
        return self.templates.alarm_manager.get("alarm")

    @property
    def garden(self):
        return self.irrigation.controllers.get("garden")

    async def armed(self) -> None:
        await self.alarm.handle_command("", PIN % "ARM_AWAY")
        await until(lambda: self.alarm.state == "armed_away")


async def until(check, timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.005)


@pytest.fixture
async def house(tmp_path):
    h = House(tmp_path)
    yield h
    if hasattr(h, "irrigation"):
        await h.templates.stop()
        await h.irrigation.stop()


# ── an alarm while a thermostat is saved ─────────────────────────────────


async def test_an_armed_alarm_stays_armed_and_still_triggers(house):
    await house.start(ALARM, HEATING)
    alarm = house.alarm
    await house.armed()

    assert await house.save(ALARM, WARMER) == {}

    assert house.alarm is alarm and alarm.state == "armed_away"
    assert house.templates.thermostat_manager.get("heating").target_temperature == 23.0
    house.templates.on_input_event("in_01", "released")
    await until(lambda: house.relay("siren").state == "ON")


async def test_arming_goes_on_to_armed(house):
    await house.start({**ALARM, "arming_time": "200ms"}, HEATING)
    alarm = house.alarm
    await alarm.handle_command("", PIN % "ARM_AWAY")

    await house.save({**ALARM, "arming_time": "200ms"}, WARMER)

    assert house.alarm is alarm and alarm.state == "arming"
    await until(lambda: alarm.state == "armed_away")


async def test_an_entry_delay_goes_on_to_the_siren(house):
    await house.start({**ALARM, "delay_time": "200ms"}, HEATING)
    await house.armed()
    house.templates.on_input_event("in_02", "released")
    assert house.alarm.state == "pending"

    await house.save({**ALARM, "delay_time": "200ms"}, WARMER)

    assert house.alarm.state == "pending"
    await until(lambda: house.relay("siren").state == "ON")


async def test_a_siren_sounds_on_until_its_own_time_is_up(house):
    await house.start({**ALARM, "trigger_time": "300ms"}, HEATING)
    await house.alarm.handle_command("", "TRIGGER")

    await house.save({**ALARM, "trigger_time": "300ms"}, WARMER)

    assert house.alarm.state == "triggered" and house.relay("siren").calls == ["ON"]
    await until(lambda: house.alarm.state == "disarmed" and house.relay("siren").state == "OFF")
    assert house.relay("siren").calls == ["ON", "OFF"]


async def test_a_code_lockout_stays_and_is_still_told(house):
    await house.start(ALARM, HEATING)
    for _ in range(5):
        await house.alarm.handle_command("", '{"action": "DISARM", "code": "1"}')

    await house.save(ALARM, WARMER)

    assert await house.alarm.handle_command("", PIN % "DISARM") == CODE_LOCKED
    assert house.bus._retain_values[house.alarm._code_lock_topic] == "ON"


async def test_a_command_after_the_reload_is_heard_once(house):
    await house.start(ALARM, HEATING)
    await house.save(ALARM, WARMER)
    alarm, heard = house.alarm, []
    alarm._validate_code = lambda code, action: heard.append(action) or (CODE_OK, None)

    await house.bus.deliver(alarm._cmd_topic, PIN % "DISARM")

    assert heard == ["DISARM"]


# ── codes ────────────────────────────────────────────────────────────────


async def test_a_code_hashed_in_the_file_by_the_start_is_the_same_code(house):
    await house.start(ALARM, HEATING)
    alarm = house.alarm
    stored = yaml.safe_load(house.file.read_text())["template"]
    assert stored[0]["codes"][0]["code"] != "9753"
    await house.armed()

    await house.save(stored[0], WARMER)

    assert house.alarm is alarm and alarm.state == "armed_away"


async def test_the_same_code_typed_in_again_is_hashed_in_the_file_and_the_alarm_runs_on(house):
    await house.start(ALARM, HEATING)
    alarm = house.alarm
    await house.save(ALARM, HEATING)
    assert house.alarm is alarm and "9753" not in house.file.read_text()


async def test_a_code_in_secrets_is_the_same_until_the_secret_changes(house):
    secrets = house.file.with_name("secrets.yaml")
    secrets.write_text('pin: "9753"\n')
    entry = {**ALARM, "codes": [{"name": "me", "code": "!secret pin"}]}
    await house.start(entry, HEATING)
    alarm = house.alarm
    await house.save(entry, WARMER)
    assert house.alarm is alarm

    secrets.write_text('pin: "1111"\n')
    await house.save(entry, WARMER)
    assert house.alarm is not alarm
    assert await house.alarm.handle_command("", '{"action": "DISARM", "code": "1111"}') == CODE_OK


async def test_no_plain_code_is_kept_or_logged(house, caplog):
    await house.start(ALARM, HEATING)
    await house.save({**ALARM, "codes": [{"name": "me", "code": "8642"}]}, WARMER)
    assert "9753" not in repr(house.templates._built) and "8642" not in repr(house.templates._built)
    assert "9753" not in caplog.text and "8642" not in caplog.text


# ── what does change ─────────────────────────────────────────────────────


async def test_a_changed_alarm_is_built_anew(house):
    await house.start(ALARM, HEATING)
    alarm = house.alarm
    await house.armed()
    await alarm.handle_command("", "TRIGGER")

    await house.save({**ALARM, "trigger_time": "10min"}, HEATING)

    assert house.alarm is not alarm and house.alarm._trigger_time_s == 600
    # Back to what was last kept on disk, and silent.
    assert house.alarm.state == "armed_away" and house.relay("siren").state == "OFF"


async def test_control_from_the_panel_is_switched_without_touching_the_alarm(house):
    await house.start({**ALARM, "allow_frontend_control": True}, HEATING)
    alarm = house.alarm
    await house.armed()
    await house.save({**ALARM, "allow_frontend_control": True}, HEATING)
    assert house.alarm is alarm and alarm.allow_frontend_control
    await house.save(ALARM, HEATING)
    assert house.alarm is alarm and not alarm.allow_frontend_control


async def test_a_removed_entry_stops_and_a_new_id_is_another_entity(house):
    await house.start(ALARM, HEATING, GATE)
    alarm = house.alarm
    await alarm.handle_command("", "TRIGGER")

    await house.save({**ALARM, "id": "alarm_2"}, GATE)

    assert house.alarm is None and house.relay("siren").state == "OFF"
    assert not house.templates.thermostat_manager.items and not house.announced("alarm")
    assert alarm._cmd_topic not in house.bus._listeners
    assert [a.id for a in house.templates.alarm_manager.items] == ["alarm_2"]


async def test_entries_in_another_order_run_on_in_that_order(house):
    second = {**ALARM, "id": "garage"}
    await house.start(ALARM, second, GARDEN, YARD)
    before = {a.id: a for a in house.templates.alarm_manager.items} | dict(house.irrigation.controllers)

    await house.save(YARD, second, {**GARDEN, "repeat": 1}, ALARM)

    assert [a.id for a in house.templates.alarm_manager.items] == ["garage", "alarm"]
    assert all(before[a.id] is a for a in house.templates.alarm_manager.items)
    assert list(house.irrigation.controllers) == ["yard", "garden"]
    assert house.irrigation.controllers["yard"] is before["yard"] and house.garden is not before["garden"]


async def test_one_id_twice_leaves_one_alarm_that_then_runs_on(house):
    await house.start(ALARM, {**ALARM, "trigger_time": "10min"}, HEATING)
    first, second = house.templates.alarm_manager.items
    told = {"template": "alarm panel 'alarm': two entries have this id; the last one is used"}

    assert await house.save(ALARM, {**ALARM, "trigger_time": "10min"}, HEATING) == told
    (alarm,) = house.templates.alarm_manager.items
    listeners = house.bus._listeners[alarm._cmd_topic]
    assert alarm not in (first, second) and list(listeners) == [alarm.handle_command]

    await alarm.handle_command("", "TRIGGER")
    assert await house.save(ALARM, {**ALARM, "trigger_time": "10min"}, WARMER) == told
    assert house.alarm is alarm and alarm.state == "triggered"


async def test_two_alarms_on_one_siren_do_not_silence_each_other(house):
    await house.start(ALARM, {**ALARM, "id": "garage"})
    await house.alarm.handle_command("", "TRIGGER")

    await house.save(ALARM, {**ALARM, "id": "garage", "name": "Garage"})

    assert house.relay("siren").calls == ["ON"]


# ── what an entry depends on besides itself ──────────────────────────────


async def test_a_missing_siren_is_told_of_at_every_save_and_silences_nothing_until_it_is_there(house):
    entry = {**ALARM, "trigger_time": "10min", "outputs": [{"id": "siren"}, {"id": "bell"}]}
    await house.start(entry, HEATING)
    alarm = house.alarm
    await alarm.handle_command("", "TRIGGER")
    told = {"template": "alarm panel 'alarm': output 'bell' not found"}

    assert await house.save(entry, WARMER) == told
    assert await house.save(entry, HEATING) == told
    assert house.alarm is alarm and house.relay("siren").calls == ["ON"]

    house.outputs._outputs["bell"] = Relay("bell")
    assert await house.save(entry, HEATING) == {}
    assert [o.output.id for o in house.alarm.outputs] == ["siren", "bell"]


LOST = {"template": "alarm panel 'alarm': output 'siren' not found"}


@pytest.mark.parametrize("state", ["arming", "pending", "triggered", "armed_away", "disarmed"])
async def test_an_alarm_is_not_built_anew_for_an_output_that_goes_or_comes_back(house, state):
    entry = {**ALARM, "arming_time": "10min" if state == "arming" else "10ms", "delay_time": "10min", "trigger_time": "10min",
             "outputs": [{"id": "siren"}, {"id": "motor"}]}
    await house.start(entry, HEATING)
    alarm, siren = house.alarm, house.relay("siren")
    if state != "disarmed":
        await alarm.handle_command("", PIN % "ARM_AWAY")
        await until(lambda: alarm.state != "arming" or state == "arming")
    if state in ("pending", "triggered"):
        house.templates.on_input_event("in_02" if state == "pending" else "in_01", "released")
        await until(lambda: alarm.state == state)
    if state == "triggered":
        await until(lambda: siren.state == house.relay("motor").state == "ON")
    stored = copy.deepcopy(house.store.state)
    before = siren.state

    house.outputs._outputs.pop("siren")
    house.templates.rebind_outputs()  # as the reload of the outputs does
    assert [str(why) for why in house.templates.alarms_without()] == list(LOST.values())
    assert await house.save(entry, WARMER) == LOST
    assert await house.save(entry, HEATING) == LOST
    assert house.alarm is alarm and alarm.state == state and siren.state == before
    assert [o.output.id for o in alarm.outputs] == ["motor"]

    back = house.outputs._outputs["siren"] = Relay("siren")
    house.templates.rebind_outputs()
    await asyncio.sleep(0.02)
    assert back.state == before  # it sounds at once if the alarm does
    assert await house.save(entry, WARMER) == {} and house.templates.alarms_without() == []
    assert house.alarm is alarm and alarm.state == state and back.calls == (["ON"] if state == "triggered" else [])
    assert [o.output.id for o in alarm.outputs] == ["siren", "motor"]
    assert house.relay("motor").calls == (["ON"] if state == "triggered" else [])
    assert (house.store.state.get("alarm_phase"), house.store.state.get("alarm_control_panel")) == (
        stored.get("alarm_phase"), stored.get("alarm_control_panel"))


async def test_a_siren_taken_out_while_it_sounds_ends_with_the_alarm_and_is_not_used_again(house):
    entry = {**ALARM, "trigger_time": "10min", "outputs": [{"id": "siren"}, {"id": "motor", "type": "light"}]}
    await house.start(entry, HEATING)
    siren = house.relay("siren")
    await house.alarm.handle_command("", "TRIGGER")
    house.outputs._outputs.pop("siren")
    assert await house.save(entry, WARMER) == LOST

    await house.alarm.handle_command("", PIN % "DISARM")
    assert siren.calls == ["ON", "OFF"] and house.relay("motor").state == "OFF"

    await house.alarm.handle_command("", "TRIGGER")
    await house.alarm.handle_command("", PIN % "DISARM")
    assert siren.calls == ["ON", "OFF"] and house.relay("motor").calls == ["ON", "OFF"] * 2


async def test_a_siren_that_comes_back_just_as_the_alarm_ends_stays_off(house):
    await house.start({**ALARM, "trigger_time": "10min"}, HEATING)
    await house.alarm.handle_command("", "TRIGGER")
    house.outputs._outputs.pop("siren")
    house.templates.rebind_outputs()
    back = house.outputs._outputs["siren"] = Relay("siren")
    house.templates.rebind_outputs()
    await house.alarm.handle_command("", PIN % "DISARM")
    await asyncio.sleep(0.02)
    assert back.state == "OFF" and house.alarm.state == "disarmed"


async def test_a_siren_that_comes_back_between_the_disarm_and_the_relays_brings_no_alarm_back(house):
    await house.start({**ALARM, "trigger_time": "10min"}, HEATING)
    alarm = house.alarm
    await alarm.handle_command("", "TRIGGER")
    house.outputs._outputs.pop("siren")
    house.templates.rebind_outputs()
    finish = alarm._finish_coming_to_rest

    async def with_a_reload_first() -> None:
        house.outputs._outputs["siren"] = Relay("siren")
        house.templates.rebind_outputs()
        await finish()

    alarm._finish_coming_to_rest = with_a_reload_first
    await alarm.handle_command("", PIN % "DISARM")
    await asyncio.sleep(0.02)
    assert not house.store.state.get("alarm_phase")  # a restart would sound the siren
    assert house.relay("siren").state == "OFF" and alarm.state == "disarmed"


async def test_a_thermostat_whose_output_was_not_there_comes_up_with_the_next_save(house):
    entry = {**HEATING, "output_id": "boiler"}
    await house.start(entry, ALARM)
    assert await house.save(entry, ALARM) == {"template": "thermostat 'heating': output 'boiler' not found"}

    house.outputs._outputs["boiler"] = Relay("boiler")
    assert await house.save(entry, ALARM) == {}
    assert house.templates.thermostat_manager.get("heating") is not None

    del house.outputs._outputs["boiler"]
    assert await house.save(entry, ALARM) == {"template": "thermostat 'heating': output 'boiler' not found"}
    assert house.templates.thermostat_manager.get("heating") is None


async def test_what_runs_on_drives_the_outputs_registered_now(house):
    await house.start(ALARM, GARDEN, HEATING)
    house.outputs._outputs = {name: Relay(name) for name in house.outputs._outputs}

    await house.save(ALARM, GARDEN, WARMER)

    assert house.alarm.outputs[0].output is house.relay("siren")
    assert [z.valve for z in house.garden.zones] == [house.relay("valve_1"), house.relay("valve_2")]


async def test_an_area_renamed_reaches_what_runs_on(house):
    await house.start(ALARM, GARDEN, areas=[{"id": "hall", "name": "Hall"}])
    alarm = house.alarm

    await house.save(ALARM, GARDEN, areas=[{"id": "hall", "name": "Corridor"}])

    assert house.alarm is alarm
    assert any("Corridor" in str(payload) for topic, payload in house.sent if "/alarm/config" in topic)


async def test_an_announcement_taken_back_with_another_platforms_entity_is_made_again(house):
    await house.start({**GATE, "id": "x"}, {**HEATING, "id": "x"})

    await house.save({**GATE, "id": "x"})

    assert house.announced("x") == ["cover"]


async def test_a_gate_that_runs_on_keeps_its_pulse_and_reads_its_contact_again(house, monkeypatch):
    from boneio.components.input import binary_sensor

    monkeypatch.setattr(binary_sensor, "GpioInputBinarySensor", SimpleNamespace)
    await house.start({**GATE, "pulse_duration": "50ms"}, HEATING)
    gate = house.templates.gate_manager.get("gate")
    await gate.handle_command("", "OPEN")
    house.manager.inputs._inputs["in_03"] = SimpleNamespace(is_active=False)

    await house.save({**GATE, "pulse_duration": "50ms"}, WARMER)

    assert house.templates.gate_manager.get("gate") is gate and gate.state == "open"
    await until(lambda: house.relay("motor").calls == ["ON", "OFF"])


async def test_an_entry_that_did_not_start_is_started_by_the_next_save(house):
    await house.start(ALARM, HEATING)
    subscribe, house.bus.subscribe_and_listen = house.bus.subscribe_and_listen, AsyncMock(side_effect=RuntimeError("no route"))
    assert "thermostat 'heating': no route" in (await house.save(ALARM, WARMER))["template"]
    assert "thermostat 'heating': no route" in (await house.save(ALARM, WARMER))["template"]
    house.bus.subscribe_and_listen = subscribe

    assert await house.save(ALARM, WARMER) == {}
    assert house.templates.thermostat_manager.get("heating")._cmd_mode_topic in house.bus._listeners


async def test_a_changed_entry_that_failed_is_tried_again_unchanged(house, monkeypatch):
    await house.start(ALARM, HEATING)
    configure = house.templates.thermostat_manager.configure
    monkeypatch.setattr(house.templates.thermostat_manager, "configure", MagicMock(side_effect=RuntimeError("busy")))
    assert await house.save(ALARM, WARMER) == {"template": "thermostat 'heating': busy"}
    assert house.templates.thermostat_manager.get("heating") is None
    monkeypatch.setattr(house.templates.thermostat_manager, "configure", configure)

    assert await house.save(ALARM, WARMER) == {}
    assert house.templates.thermostat_manager.get("heating").target_temperature == 23.0


# ── irrigation ───────────────────────────────────────────────────────────


async def test_watering_goes_on_while_another_template_is_saved(house):
    await house.start(GARDEN, HEATING)
    garden = house.garden
    await garden.start_full_cycle()
    timer, schedules = garden._zone_timer_cancel, list(garden._schedule_tasks)
    assert schedules

    for heating in (WARMER, HEATING):  # two saves, one right after the other
        assert await house.save(GARDEN, heating) == {}

    assert house.garden is garden and garden.state is ControllerState.RUNNING
    assert garden._zone_timer_cancel is timer and garden._schedule_tasks == schedules
    assert not any(task.cancelled() or task.cancelling() for task in schedules)
    assert house.relay("valve_1").calls == ["ON"] and house.relay("pump").calls == ["ON"]
    await house.bus.deliver(garden._cmd_topic(), "OFF")
    assert garden.state is ControllerState.IDLE and house.relay("valve_1").state == "OFF"


async def test_a_reload_in_the_middle_of_a_zone_switch_lets_it_finish(house):
    entry = {**GARDEN, "valve_open_delay": "1s"}
    await house.start(entry, HEATING)
    garden = house.garden
    switched = asyncio.create_task(garden._start_zone(1))
    await until(lambda: house.relay("pump").state == "ON")

    await house.save(entry, WARMER)
    await switched

    assert house.garden is garden and garden.state is ControllerState.RUNNING
    assert house.relay("valve_2").calls == ["ON"]


async def test_changing_an_idle_controller_leaves_the_shared_pump_to_the_running_one(house):
    await house.start(GARDEN, YARD)
    garden, yard = house.garden, house.irrigation.controllers["yard"]
    await garden.start_full_cycle()

    await house.save(GARDEN, {**YARD, "repeat": 2})
    assert house.irrigation.controllers["yard"] is not yard
    await house.save(GARDEN)

    assert list(house.irrigation.controllers) == ["garden"]
    assert house.relay("pump").calls == ["ON"]


async def test_a_running_controller_hears_a_command_while_another_is_stopped(house):
    slow = {**YARD, "water_sources": [{"id": "well", "outputs": ["motor"], "pump_stop_pump_delay": "1s"}]}
    await house.start(slow, GARDEN)
    await house.irrigation.controllers["yard"].start_full_cycle()
    await house.garden.start_full_cycle()
    house.write({**slow, "repeat": 1}, GARDEN)

    reload = asyncio.create_task(house.reload())
    await until(lambda: house.relay("valve_3").state == "OFF")
    await house.bus.deliver(house.garden._cmd_topic(), "OFF")
    assert house.relay("valve_1").state == "OFF" and not reload.done()
    assert await reload == {}


async def test_a_changed_controller_is_built_anew_and_stops(house):
    await house.start(GARDEN)
    garden = house.garden
    await garden.start_full_cycle()

    await house.save({**GARDEN, "repeat": 1})

    assert house.garden is not garden and house.garden.state is ControllerState.IDLE
    assert house.relay("valve_1").state == "OFF" and not garden._schedule_tasks


async def test_a_controller_without_one_valve_is_told_of_and_completed(house):
    entry = {**GARDEN, "zones": [*GARDEN["zones"], {"id": "pots", "valve_id": "valve_9", "run_duration": "5min"}]}
    await house.start(entry, HEATING)
    garden = house.garden
    await garden.start_full_cycle()
    told = {"template": "irrigation 'garden': zone 'pots': valve 'valve_9' not found"}
    assert await house.save(entry, WARMER) == told
    assert house.garden is garden and garden.state is ControllerState.RUNNING

    house.outputs._outputs["valve_9"] = Relay("valve_9")
    assert await house.save(entry, WARMER) == {}
    assert [z.id for z in house.garden.zones] == ["lawn", "beds", "pots"]


async def test_a_watering_time_that_does_not_read_is_told_and_waters_at_no_time(house, caplog):
    entry = {**GARDEN, "schedule": [{"time": "noon"}, {"time": "18:00"}]}
    await house.start(entry)
    assert "schedule 1: time 'noon' is not HH:MM" in caplog.text
    (told,) = house.irrigation.failed_at_start["template", "irrigation"]
    assert told == "irrigation 'garden': schedule 1: time 'noon' is not HH:MM, such as 18:00: this run is left out"
    assert "noon" not in told.for_readers and "'garden': schedule 1" in told.for_readers
    assert len(house.garden._schedule_tasks) == 1
    for _ in range(2):  # told as long as it is there
        assert "schedule 1: time 'noon' is not HH:MM, such as 18:00: this run is left out" in (await house.reload())["template"]
    assert await house.save({**GARDEN, "schedule": [{"time": "06:00"}, {"time": "18:00"}]}) == {}
    assert len(house.garden._schedule_tasks) == 2


async def test_a_watering_time_without_quotes_is_the_time_it_says(house):
    await house.start(GARDEN)
    text = house.file.read_text(encoding="utf-8")
    assert "time: 06:00" in text or "time: '06:00'" in text
    for written, hour in (("18:00", 18), ("6:00", 6), ("7", 7), ("19:30:00", 19)):
        house.file.write_text(text.replace("time: '06:00'", f"time: {written}").replace("time: 06:00", f"time: {written}"),
                              encoding="utf-8")
        assert await house.reload() == {}
        assert read_clock_time(house.garden._schedule[0]["time"])[0] == hour
        started = load_config_from_file(str(house.file))
        assert read_clock_time(started["template"][0]["schedule"][0]["time"])[0] == hour


async def test_a_controller_of_its_own_section_runs_on_and_takes_a_new_area(house):
    entry = {k: v for k, v in GARDEN.items() if k != "platform"}
    areas = [{"id": "out", "name": "Outside"}]
    await house.start(HEATING, irrigation=[entry], areas=areas)
    garden = house.garden
    await garden.start_full_cycle()

    await house.save(HEATING, irrigation=[{**copy.deepcopy(entry), "area": "out"}], areas=areas)

    assert house.garden is garden and garden.state is ControllerState.RUNNING
    assert any("Outside" in str(payload) for topic, payload in house.sent if "/garden/config" in topic)


async def test_a_controller_id_used_twice_waters_on(house):
    twice = (GARDEN, {**GARDEN, "repeat": 1})
    told = {"template": "irrigation 'garden': two controllers have this id; the last one is used"}
    await house.start(*twice)
    garden = house.garden
    await garden.start_full_cycle()

    assert await house.save(*twice, HEATING) == told

    assert house.garden is garden and garden.state is ControllerState.RUNNING


async def test_an_id_two_platforms_share_does_not_stop_the_one_that_no_longer_reads(house):
    # Two managers, so both run; one entry that reads says nothing about the other.
    warm, garden = {**HEATING, "id": "same"}, {**GARDEN, "id": "same"}
    await house.start(warm, garden)
    controller, thermostat = house.irrigation.controllers["same"], house.templates.thermostat_manager.get("same")
    await controller.start_full_cycle()

    why = await house.save(warm, {**garden, "repeat": "many"})
    assert "'same'" in why["template"]
    assert house.irrigation.controllers["same"] is controller and controller.state == ControllerState.RUNNING

    await house.save({**warm, "hysteresis": "many"}, garden)
    assert house.templates.thermostat_manager.get("same") is thermostat
    assert house.irrigation.controllers["same"] is controller and controller.state == ControllerState.RUNNING

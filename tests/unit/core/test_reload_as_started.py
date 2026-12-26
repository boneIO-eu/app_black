"""What a save applies is what the next start would build from the same file.

The real application runs on a config.yaml written as people write it:
durations with a unit or as bare milliseconds, commands in any case, numbers
for names, defaults left out. A reload reads that file without the section
models, so whatever the running objects hold may not depend on them.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from boneio.components.irrigation import IrrigationZone, WaterSource
from boneio.components.template.alarm_panel import AlarmOutput, AlarmPinCode, AlarmZone, ZoneInput
from boneio.core.manager.manager import _plain_actions
from boneio.core.utils import TimePeriod
from tests.unit.core.messaging import test_publish_own
from tests.unit.core.messaging.test_publish_own import broker, running, until  # noqa: F401 - broker is a fixture

HEAD = """
boneio: {name: black, device_type: 32x10a, version: '1.1', serial_override: blk000001, config_version: 12}
areas: [{id: 7, name: Attic}]
location: {latitude: 52.4, longitude: 16.9}
remote_devices: [{id: blk00000a, name: Garage, protocol: mqtt}]
"""
RELAYS = """
  - {id: up, boneio_output: out_03, output_type: cover}
  - {id: down, boneio_output: out_04, output_type: cover}
  - {id: up2, boneio_output: out_05, output_type: cover}
  - {id: down2, boneio_output: out_06, output_type: cover}
  - {id: up3, boneio_output: out_07, output_type: cover}
  - {id: down3, boneio_output: out_08, output_type: cover}
"""
WRITTEN = f"""{HEAD}
output:
  - {{id: 12, boneio_output: OUT_01, output_type: Light, area: '7', momentary_turn_off: 5000}}
  - {{id: fan, boneio_output: out_02, output_type: switch, adjustable_duration: true, duration_default: 90000}}
{RELAYS.strip(chr(10))}
output_group: [{{id: 3, outputs: ['12', fan], output_type: Light}}]
cover:
  - {{id: 5, open_relay: up, close_relay: down, open_time: 1000, close_time: 1s}}
  - {{id: slats, open_relay: up2, close_relay: down2, open_time: 10s, close_time: 11s, platform: venetian, tilt_duration: 2s}}
cover_group: [{{id: 9, covers: ['5', slats]}}]
event:
  - id: btn
    boneio_input: IN_01
    actions:
      single: [{{action: Output, boneio_output: fan, action_output: 'on', delay: 2000}}]
      double: [{{action: COVER, boneio_cover: '5', action_cover: open}}]
      long: [{{action: output, boneio_output: fan, repeat: true}}, {{action: output, boneio_output: '12', min_duration: 3000}}]
  - {{id: slow, boneio_input: in_03, long_press_duration: 700, double_click_duration: 300ms}}
binary_sensor:
  - id: dusk
    boneio_input: in_02
    actions:
      pressed:
        - action: output
          boneio_output: fan
          conditions: {{list: [{{type: sun, after: sunset, after_offset: 30min}}, {{type: sun, phase: night}}]}}
        - {{action: output, boneio_output: fan, condition: {{type: sun, before: sunrise, before_offset: -1h}}}}
virtual_switch: [{{id: 6, name: Away, actions: {{on_turn_on: [{{action: Output, boneio_output: fan, delay: 1min}}]}}}}]
schedule:
  - {{id: eve, name: Eve, on_missed: run, trigger: {{event: sunset, offset: -30min, jitter: 10min}},
      actions: [{{action: Output, boneio_output: fan, action_output: 'on'}}]}}
threshold:
  - {{id: 8, sensor_id: supply, above: 5, actions: {{pressed: [{{action: Output, boneio_output: fan, delay: 1500}}]}}}}
remote_inputs:
  - {{id: garage_btn, remote_source: mqtt, device_id: blk00000a, input_id: in_04, mode: event, mqtt_sequences: {{double_then_long: true}},
      actions: {{single: [{{action: Output, boneio_output: fan, repeat: true}}]}}}}
remote_outputs:
  - {{id: 21, remote_source: mqtt, device_id: blk00000a, output_id: out_01, momentary_turn_off: 5000}}
  - {{id: 22, remote_source: mqtt, device_id: blk00000a, output_id: cover_01, output_type: cover}}
"""
TEMPLATES = """
template:
  - {id: alarm, name: Alarm, platform: alarm_control_panel, codes: [{name: me, code: '1234'}], allow_frontend_control: true,
      arming_time: 20000, delay_time: 30000, trigger_time: 3min, outputs: [{id: fan}],
      zones: [{name: hall, inputs: [dusk], arm_modes: [armed_away]}]}
  - {id: gate, name: '', platform: gate_cover, pulse_output: fan, pulse_duration: 700}
  - {id: heating, platform: thermostat, sensor_id: t1, output_id: fan}
  - {id: garden, platform: irrigation, valve_open_delay: 2000, zones: [{id: lawn, valve_id: fan, run_duration: 300000}],
      water_sources: [{id: well, outputs: ['12'], pump_start_valve_delay: 3000}], schedule: [{time: '06:00'}]}
irrigation: [{id: yard, area: '7', pause_timeout: 600000, zones: [{id: trees, valve_id: fan, run_duration: 120000}]}]
"""
WRITTEN += TEMPLATES
OTHER_TEMPLATES = """
template:
  - {id: alarm, platform: alarm_control_panel, codes: [{name: me, code: '1'}], arming_time: 1s, delay_time: 1s, trigger_time: 1s,
      code_arm_required: true, zones: []}
  - {id: gate, name: Gate, platform: gate_cover, control_mode: open_only, pulse_output: fan, device_class: door, open_sensor: dusk}
  - {id: heating, platform: thermostat, sensor_id: t1, output_id: fan, mode: 'off', target_temperature: 9, hysteresis: 2}
  - {id: garden, platform: irrigation, repeat: 3, reverse: true, zones: [{id: lawn, valve_id: fan, run_duration: 9min}]}
irrigation: [{id: yard, valve_overlap: 5s, zones: [{id: trees, valve_id: fan, run_duration: 9min, run_every_n: 3}]}]
"""
#: The same entries saying everything they can otherwise, and none of what is added.
OTHERWISE = f"""{HEAD}
output:
  - {{id: fan, boneio_output: out_02, output_type: switch, adjustable_duration: true, duration_default: 5s, duration_min: 3s}}
{RELAYS.strip(chr(10))}
cover:
  - {{id: slats, open_relay: up2, close_relay: down2, open_time: 5s, close_time: 5s, platform: venetian, tilt_duration: 1s,
      tilt_restore_after_close: true, endstop_overrun: 50, direction_change_wait_time: 2s, facade_min_elevation: 9}}
event:
  - {{id: btn, boneio_input: in_01, device_class: doorbell, long_press_duration: 2s, double_click_duration: 1s, bounce_time: 90ms,
      sequence_window_duration: 2s, max_long_press_duration: 9s, enable_triple_click: true, sequence_mode: immediate}}
  - {{id: slow, boneio_input: in_03, sequence_mode: immediate}}
binary_sensor: [{{id: dusk, boneio_input: in_02, bounce_time: 90ms, inverted: true}}]
remote_inputs: [{{id: garage_btn, remote_source: mqtt, device_id: blk00000a, input_id: in_04, double_click_duration: 900}}]
""" + OTHER_TEMPLATES
SECTIONS = ["output", "output_group", "cover", "cover_group", "event", "binary_sensor", "virtual_switch", "schedule",
            "threshold", "remote_devices", "remote_inputs", "remote_outputs", "areas", "template", "irrigation"]
#: Attributes that change while the application runs.
LIVE = ("state", "time", "timestamp", "momentary_due", "running", "next_fire", "history", "sent", "heard",
        # A schedule before sunset runs by itself when the tests happen to run at that time of day.
        "last_fire", "last_outcome", "last_duration_ms", "last_error")


#: What templates and irrigation controllers are made of.
PARTS = (AlarmZone, ZoneInput, AlarmOutput, AlarmPinCode, IrrigationZone, WaterSource)


def _plain(value: Any) -> Any:
    """A setting as it can be compared; None for an object."""
    if isinstance(value, TimePeriod):
        return value.total_in_seconds
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_plain(v) for v in value]
    if isinstance(value, PARTS):
        return {name: getattr(v, "id", None) or _plain(v) for name, v in vars(value).items()}
    return value if isinstance(value, (str, int, float)) else None


def settings(manager: Any) -> dict[str, dict[str, Any]]:
    """What each entry's object holds, by entry."""
    found = {}
    for kind, things in (
        ("output", manager.outputs._outputs), ("group", manager.outputs._configured_output_groups),
        ("cover", manager.covers._covers), ("cover group", manager.covers._groups),
        ("input", manager.inputs._inputs), ("flag", manager.virtual_switches._switches),
        ("schedule", {entry.id: entry for entry in manager.scheduler._entries}),
        ("template", {item.id: item for kind in (manager.templates._thermostats, manager.templates._alarms, manager.templates._gates)
                      for item in kind.items}),
        ("irrigation", manager.irrigation.controllers),
    ):
        for key, thing in things.items():
            names = {*getattr(thing, "__dict__", {}), *(n for c in type(thing).__mro__ for n in getattr(c, "__slots__", ()))}
            found[f"{kind} {key!r}"] = {
                name: _plain(_plain_actions(getattr(thing, name))) for name in sorted(names)
                if hasattr(thing, name) and not name.lstrip("_").endswith(LIVE)
            } | {"type": type(thing).__name__, "conditions": conditions(thing), "area name": area_name(manager, thing)}
    return found


def conditions(thing: Any) -> list[str]:
    actions = getattr(thing, "_actions", None) or getattr(thing, "actions", None) or {}
    listed = actions.values() if isinstance(actions, dict) else [actions]
    return [repr(vars(c).get("items", c) if hasattr(c, "__dict__") else getattr(c, "items", c))
            for each in listed for action in each if (c := action.get("_compiled_conditions"))]


def area_name(manager: Any, thing: Any) -> str | None:
    return manager._config_helper.get_area_name(getattr(thing, "area", None))


@pytest.fixture
def application(broker, tmp_path, monkeypatch):  # noqa: F811
    """Starts the application from a configuration, in a directory of its own."""
    count = iter(range(9))

    def start(config: str):
        monkeypatch.setattr(test_publish_own, "CONFIG", config)
        path = tmp_path / str(next(count))
        path.mkdir()
        return running(broker, path, monkeypatch)

    return start


async def save(manager: Any, config: str) -> None:
    path = Path(manager._config_helper._config_file_path)
    path.write_text(f"mqtt: {{host: broker, username: u, password: p}}\n{config}", encoding="utf-8")
    result = await manager.reload_config(SECTIONS)
    assert not result["failed_sections"], result


@pytest.mark.parametrize("before", [WRITTEN, OTHERWISE], ids=["nothing changed", "everything changed"])
async def test_a_save_applies_what_a_start_would(application, before):
    async with application(WRITTEN) as ctl:
        started = settings(ctl.manager)
    assert started["schedule 'eve'"]["catch_up"] == 900 and len(started["input 'dusk'"]["conditions"]) == 2
    assert started["input 'btn'"]["_actions"]["long"][1]["min_duration"] == 3000
    assert started["irrigation 'yard'"]["area_id"] == "7"
    assert started["irrigation 'garden'"]["_zones"][0]["run_duration"] == 300
    assert started["template 'alarm'"]["_delay_time_s"] == 30 and started["template 'alarm'"]["_allow_frontend_control"]
    assert started["input 'garage_btn'"]["_mqtt_sequences"]["double_then_long"] is True

    async with application(before) as ctl:
        await save(ctl.manager, WRITTEN)
        saved = settings(ctl.manager)

    assert saved.keys() == started.keys()
    different = {
        f"{thing}: {name}": (value, saved[thing].get(name))
        for thing, held in started.items() for name, value in held.items() if saved[thing].get(name) != value
    }
    assert different == {}


async def test_a_cover_added_by_a_save_remembers_where_it_is(application):
    async with application(OTHERWISE) as ctl:
        await save(ctl.manager, WRITTEN.replace("open_time: 1000,", "open_time: 1000, restore_state: true,"))
        cover = ctl.manager.covers.get_cover("5")
        await cover.close()
        await until(lambda: cover.state == "closed")
        assert ctl.manager._state_manager.get(attr_type="cover", attr="5")["position"] == 0


async def test_a_save_that_changes_nothing_leaves_a_delayed_step_waiting(application):
    async with application(WRITTEN) as ctl:
        await ctl.manager.virtual_switches.get("6").async_turn_on()
        await asyncio.sleep(0.05)
        waiting = {key: list(tasks) for key, tasks in ctl.manager._pending_delayed_actions.items()}
        assert waiting

        await save(ctl.manager, WRITTEN)

        assert ctl.manager._pending_delayed_actions == waiting


async def test_the_first_save_after_a_start_builds_no_template_anew(application):
    async with application(WRITTEN) as ctl:
        manager = ctl.manager

        def built():
            return [*manager.templates._thermostats.items, *manager.templates._alarms.items, *manager.templates._gates.items,
                    *manager.irrigation.controllers.values()]

        before = built()
        assert len(before) == 5
        await save(manager, WRITTEN)
        assert built() == before
        await save(manager, WRITTEN.replace("run_duration: 300000", "run_duration: 5min").replace("delay_time: 30000", "delay_time: 30s"))
        assert built() == before


async def test_a_template_that_does_not_read_goes_on_as_it_was(application):
    async with application(WRITTEN) as ctl:
        manager = ctl.manager
        alarm, garden, yard = (
            manager.templates.alarm_manager.get("alarm"), manager.irrigation.controllers["garden"], manager.irrigation.controllers["yard"])
        await alarm.handle_command("", "TRIGGER")
        await garden.start_full_cycle()
        broken = (WRITTEN.replace("delay_time: 30000", "delay_time: soon").replace("platform: thermostat", "platform: kettle")
                  .replace("valve_open_delay: 2000", "valve_open_delay: soon").replace("pause_timeout: 600000", "pause_timeout: soon"))
        Path(manager._config_helper._config_file_path).write_text(broken, encoding="utf-8")
        result = await manager.reload_config(["template"])

        why = {failed["section"]: failed["error"] for failed in result["failed_sections"]}
        assert why.keys() == {"template", "irrigation"} and "irrigation 'yard': " in why["irrigation"]
        for entry in ("template 'alarm': ", "template 'heating': ", "template 'garden': "):
            assert entry in why["template"]
        assert "1234" not in str(why)
        assert manager.templates.alarm_manager.get("alarm") is alarm and alarm.state == "triggered"
        assert manager.templates.thermostat_manager.get("heating") is not None
        assert list(manager.irrigation.controllers.values()) == [yard, garden] and garden.state == "RUNNING"
        await manager.message_bus.deliver(garden._cmd_topic(), "OFF")
        assert garden.state == "IDLE"


async def test_a_misspelled_platform_or_a_new_area_stops_no_watering_and_no_thermostat(application):
    async with application(WRITTEN) as ctl:
        manager = ctl.manager
        garden, yard = manager.irrigation.controllers["garden"], manager.irrigation.controllers["yard"]
        await garden.start_full_cycle()
        broken = (WRITTEN.replace("{id: garden, platform: irrigation", "{id: garden, platform: irigation")
                  .replace("{id: heating, platform: thermostat, ", "{id: heating, platform: irrigation, repeat: many, ")
                  .replace("{id: yard, area: '7', ", "{id: yard, area: '8', ").replace("{id: 7, name: Attic}", "{id: 7, name: Attic}, {id: 8, name: Shed}"))
        Path(manager._config_helper._config_file_path).write_text(broken, encoding="utf-8")
        result = await manager.reload_config(["template"])

        why = {failed["section"]: failed["error"] for failed in result["failed_sections"]}
        assert why.keys() == {"template"} and "'garden': " in why["template"] and "'heating': " in why["template"]
        assert manager.irrigation.controllers == {"yard": yard, "garden": garden} and garden.state == "RUNNING"
        assert yard.area_id == "8" and area_name(manager, SimpleNamespace(area=yard.area_id)) == "Shed"
        assert manager.templates.thermostat_manager.get("heating") is not None
        await manager.message_bus.deliver(garden._cmd_topic(), "OFF")


async def test_an_entry_that_does_not_read_leaves_what_it_configured_as_it_was(application):
    """The panel refuses such an entry; a hand in the file does not."""
    async with application(WRITTEN) as ctl:
        manager = ctl.manager
        before = settings(manager)
        group, flag = manager.outputs.get_output_group("3"), manager.virtual_switches.get("6")
        announced = {message["topic"] for message in manager._config_helper.autodiscovery_msgs}
        broken = (WRITTEN.replace("duration_default: 90000", "duration_default: 90000, restore_state: maybe")
                  .replace("open_time: 1000,", "open_time: soon,")
                  .replace("outputs: ['12', fan], output_type: Light", "outputs: ['12', fan], output_type: kettle")
                  .replace("name: Away,", "name: Away, restore_state: maybe,")
                  .replace("boneio_input: IN_01", "boneio_input: IN_01\n    area: elsewhere\n    device_class: kettle"))
        Path(manager._config_helper._config_file_path).write_text(broken, encoding="utf-8")
        result = await manager.reload_config(SECTIONS)
        after = settings(manager)

    why = {failed["section"]: failed["error"] for failed in result["failed_sections"]}
    # Inputs reload as one, and so do outputs and their groups.
    assert why.keys() == {"output", "output_group", "cover", "event", "binary_sensor", "virtual_switch"}
    assert "output_group '3': " in why["output_group"] and "virtual_switch '6': " in why["virtual_switch"]
    assert "output 'fan': " in why["output"] and "cover '5': " in why["cover"] and "event 'btn': " in why["event"]
    assert after == before
    assert manager.outputs.get_output_group("3") is group and manager.virtual_switches.get("6") is flag
    assert {message["topic"] for message in manager._config_helper.autodiscovery_msgs} == announced
    # The group switches the outputs there are now.
    assert group.group_members == [manager.outputs.get_output("12"), manager.outputs.get_output("fan")]


MISTYPED = WRITTEN.replace("{action: Output, boneio_output: fan, action_output: 'on', delay: 2000}",
                           "{action: Output, boneio_ouput: fan, action_output: 'on', delay: 2000}")


async def reload(manager: Any, config: str) -> dict[str, str]:
    """Why each section is not applied, after a hand changed the file."""
    path = Path(manager._config_helper._config_file_path)
    path.write_text(f"mqtt: {{host: broker, username: u, password: p}}\n{config}", encoding="utf-8")
    result = await manager.reload_config(SECTIONS)
    return {failed["section"]: failed["error"] for failed in result["failed_sections"]}


async def test_a_mistyped_action_is_told_by_a_reload_and_the_old_one_goes_on(application):
    async with application(WRITTEN) as ctl:
        before = settings(ctl.manager)
        why = await reload(ctl.manager, MISTYPED)
        assert "event 'btn': " in why["event"] and "boneio_output" in why["event"]
        assert settings(ctl.manager) == before
        assert ["btn" in shown["message"] for shown in ctl.manager.shown_errors] == [True]


async def test_what_1_6_ran_starts_and_goes_on_through_a_reload(application):
    """A schedule that lost its action fires and does nothing; a group and a delay as they ran."""
    old = (WRITTEN
           .replace("output_group: [", "output_group: [{id: 3, outputs: [fan]}, ")
           .replace("action_output: 'on', delay: 2000", "action_output: 'on', delay: -5s")
           .replace("actions: [{action: Output, boneio_output: fan, action_output: 'on'}]}", "actions: [{action: output}]}"))
    async with application(old) as ctl:
        manager = ctl.manager
        shown = {(e["kind"], e["section"], e["id"]) for e in manager.shown_errors}
        assert shown == {("twice", "output_group", "3"), ("delay", "event", "btn"), ("action", "schedule", "eve")}
        single = settings(manager)["input 'btn'"]["_actions"]["single"]
        assert single and "delay" not in single[0]
        assert manager.scheduler.status()[0]["actions"] == 0

        assert {"event", "schedule"} <= (await reload(manager, old)).keys()
        assert {(e["kind"], e["section"], e["id"]) for e in manager.shown_errors} == shown
        assert settings(manager)["input 'btn'"]["_actions"]["single"] == single

        assert await reload(manager, WRITTEN) == {}
        assert manager.shown_errors == []


async def test_a_mistyped_action_left_out_at_a_start_is_shown_until_it_is_put_right(application):
    async with application(MISTYPED) as ctl:
        manager = ctl.manager
        held = settings(manager)["input 'btn'"]["_actions"]
        assert held["single"] == [] and held["double"]
        shown = [(e["section"], e["id"], e["place"]) for e in manager.shown_errors]
        assert shown == [("event", "btn", "actions.single[0]")]

        # The button in Home Assistant reloads what is in memory, which is without the action; the file still has it.
        await manager._reload_by_button("input", manager.inputs.reload_inputs)
        assert [e.get("place") for e in manager.shown_errors] == ["actions.single[0]"] and "input" in manager.failed_reloads

        at_start = manager.failed_reloads["input"].for_readers
        assert "event" in await reload(manager, MISTYPED)
        assert manager.failed_reloads["input"].for_readers == at_start and "it has no 'boneio_output'" in at_start
        # Told once and as the start did: the input runs on without the action.
        assert [(e["section"], e["id"], e["place"]) for e in manager.shown_errors] == shown
        assert settings(manager)["input 'btn'"]["_actions"] == held
        # Another fault beside it, whose words quote what was written, is not for a reader; that there is one is.
        await reload(manager, MISTYPED.replace("id: btn\n", "id: btn\n    bounce_time: hunter2\n", 1))
        told = manager.failed_reloads["input"]
        assert at_start in told.for_readers and "administrator" in told.for_readers
        assert "hunter2" in told and "hunter2" not in told.for_readers

        assert await reload(manager, WRITTEN) == {}
        assert manager.shown_errors == []
        assert settings(manager)["input 'btn'"]["_actions"]["single"]


#: Something of each section a reload builds anew that a start goes on without, beside what works.
FAULTY = (WRITTEN
          .replace("actions: {single: [{action: Output, boneio_output: fan, repeat: true}]}}",
                   "actions: {single: [{action: Output, boneio_output: fan, repeat: true, topic: a/b}, {acton: output}]}}")
          .replace("actions: [{action: Output, boneio_output: fan, action_output: 'on'}]}",
                   "actions: [{action: Output, boneio_output: fan, action_output: 'on', delay: -5s}, {action: output}]}")
          .replace("actions: {pressed: [{action: Output, boneio_output: fan, delay: 1500}]}",
                   "actions: {pressed: [{action: Output, boneio_output: fan, delay: 1500, effect_speed: fast}]}"))
LEFT_OUT = {("value", "remote_inputs", "garage_btn"), ("action", "remote_inputs", "garage_btn"),
         ("action", "schedule", "eve"), ("delay", "schedule", "eve"), ("value", "threshold", "8")}


def shown(manager: Any) -> set[tuple[str, str, str]]:
    return {(error["kind"], error["section"], error["id"]) for error in manager.shown_errors}


@pytest.mark.parametrize("sections", [["remote_devices"], ["remote_inputs"], ["schedule"], ["threshold"], SECTIONS],
                         ids=lambda s: s[0] if len(s) == 1 else "all")
async def test_what_a_start_built_is_there_after_a_reload(application, sections):
    """A reload somebody asked for something else, as saving a device does, takes nothing away."""
    async with application(FAULTY) as ctl:
        manager = ctl.manager
        assert shown(manager) == LEFT_OUT
        started, threshold = settings(manager), manager.inputs._inputs["8"]
        assert len(started["input 'garage_btn'"]["_actions"]["single"]) == 1 and len(started["schedule 'eve'"]["actions"]) == 1
        assert len(threshold._actions["pressed"]) == 1

        for _ in range(2):
            result = await manager.reload_config(sections)
            assert settings(manager) == started
            assert shown(manager) == LEFT_OUT
            named = {failed["section"]: failed["error"] for failed in result["failed_sections"]}
            reloaded = {"remote_inputs"} if sections == ["remote_devices"] else {"remote_inputs", "schedule", "threshold"} & {*sections}
            assert reloaded <= named.keys() and result["status"] != "success"

        assert await reload(manager, WRITTEN) == {}
        assert manager.shown_errors == [] and len(settings(manager)["schedule 'eve'"]["actions"]) == 1
        assert manager.inputs._inputs["garage_btn"]._actions["single"][0]["repeat"] is True


async def test_a_reload_by_a_button_keeps_what_is_left_out_told(application):
    """It takes the configuration in memory, where the start left it out."""
    async with application(FAULTY.replace("action_output: 'on', delay: 2000}]", "action_output: 'on', delay: -5s}]")) as ctl:
        manager = ctl.manager
        parts, started = shown(manager), settings(manager)
        assert ("delay", "event", "btn") in parts
        await manager._reload_by_button("input", manager.inputs.reload_inputs)
        await manager._reload_by_button("output", manager.outputs.reload_outputs)
        assert shown(manager) == parts and settings(manager) == started
        assert "event 'btn', actions.single[0].delay" in manager.failed_reloads["input"]


async def test_a_cover_group_that_does_not_read_goes_on_and_a_new_one_is_built(application):
    groups = "cover_group: [{{id: 9, covers: ['5', slats]{}}}{}]\n"
    old = WRITTEN.replace("cover_group: [{id: 9, covers: ['5', slats]}]\n", groups.format("", ""))
    async with application(old) as ctl:
        manager = ctl.manager
        group = manager.covers.get_cover_group("9")
        why = await reload(manager, WRITTEN.replace(
            "cover_group: [{id: 9, covers: ['5', slats]}]\n", groups.format(", show_in_ha: maybe", ", {id: 10, covers: [slats, '5']}, 7")))
        assert "cover_group '9': " in why["cover_group"] and "show_in_ha" in why["cover_group"]
        assert manager.covers.get_cover_group("9") is group and manager.covers.get_cover_group("10") is not None
        assert await reload(manager, WRITTEN) == {}
        assert manager.covers.get_cover_group("10") is None


async def test_an_entry_new_to_a_reload_is_built_as_by_a_start(application):
    """It did not run before, so there is nothing that could go on as it was."""
    added = "  - {id: new, boneio_input: in_09, actions: {single: [{action: output, boneio_output: fan, delay: -1s}, {acton: x}]}}\n"
    async with application(WRITTEN) as ctl:
        why = await reload(ctl.manager, WRITTEN.replace("binary_sensor:\n", added + "binary_sensor:\n"))
        assert "event 'new', actions.single[0].delay: " in why["event"]
        assert len(settings(ctl.manager)["input 'new'"]["_actions"]["single"]) == 1


async def test_switches_that_would_set_each_other_for_ever_do_not_by_a_reload(application):
    flag = "{{id: {0}, name: {0}, actions: {{on_turn_on: [{2}], on_turn_off: [{2}]}}}}"
    step = "{{action: virtual_switch, boneio_virtual_switch: {0}{1}}}"
    loop = "virtual_switch: [" + ", ".join(
        (flag.format("a", "", step.format("b", ", delay: 5s")), flag.format("b", "", step.format("a", "")))) + "]\n"
    old = WRITTEN[:WRITTEN.index("virtual_switch: [")] + loop + WRITTEN[WRITTEN.index("schedule:\n"):]
    async with application(WRITTEN) as ctl:
        assert "for ever" in (await reload(ctl.manager, old))["virtual_switch"]
        flags = settings(ctl.manager)
        assert flags["flag 'a'"]["_actions"]["on_turn_on"] == [] and flags["flag 'b'"]["_actions"]["on_turn_on"]

"""No siren, heater or gate relay stays on after a save, a command or a removal.

Relays yield, as they do on the controller, so a disarm or a reload lands while
one is coming on.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from boneio.core.manager.manager import Manager
from tests.unit.core.test_irrigation_nothing_stays_open import SlowRelay
from tests.unit.core.test_template_reload_keeps_running import (  # noqa: F401
    ALARM, GATE, HEATING, PIN, WARMER, House, house, until,
)

LOUD = {**ALARM, "arming_time": "0s", "trigger_time": "10min", "outputs": [{"id": "siren"}, {"id": "motor"}]}


async def started(house: House, *entries: dict) -> House:  # noqa: F811
    await house.start(*entries)
    house.outputs._outputs = {name: SlowRelay(name) for name in house.outputs._outputs}
    house.templates.rebind_outputs()
    return house


def on(house: House) -> list[str]:  # noqa: F811
    return [name for name, relay in house.outputs._outputs.items() if relay.state == "ON"]


def let_go(house: House, name: str) -> None:  # noqa: F811
    house.relay(name).held.set()
    house.relay(name).held = None


# ── sirens ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("slow", ["siren", "motor"])
@pytest.mark.parametrize("what", ["disarm", "save", "removal"])
async def test_an_alarm_ended_while_its_siren_comes_on(house, slow, what):  # noqa: F811
    await started(house, LOUD)
    await house.armed()
    alarm = house.alarm
    house.relay(slow).held = asyncio.Event()
    trigger = asyncio.create_task(alarm.handle_command("", "TRIGGER"))
    await until(lambda: "ON" in house.relay(slow).calls)

    if what == "disarm":
        await alarm.handle_command("", PIN % "DISARM")
    elif what == "save":
        await house.save({**LOUD, "name": "New"})
    else:
        await house.save(HEATING)
    let_go(house, slow)
    await trigger

    assert on(house) == [] and alarm._trigger_timer is None


async def test_the_siren_of_a_dropped_alarm_that_another_one_sounds_stays_on(house):  # noqa: F811
    await started(house, LOUD, {**LOUD, "id": "garage"})
    house.relay("siren").held = asyncio.Event()
    dropped = asyncio.create_task(house.alarm.handle_command("", "TRIGGER"))
    await until(lambda: "ON" in house.relay("siren").calls)
    other = asyncio.create_task(house.templates.alarm_manager.get("garage").handle_command("", "TRIGGER"))
    await asyncio.sleep(0.005)
    save = asyncio.create_task(house.save({**LOUD, "id": "garage"}))
    await asyncio.sleep(0.02)
    let_go(house, "siren")
    await asyncio.gather(dropped, other, save)
    assert on(house) == ["siren", "motor"]


async def test_removing_an_alarm_turns_off_a_siren_that_a_restart_brought_back(house):  # noqa: F811
    await started(house, LOUD, HEATING)
    house.relay("siren").state = "ON"
    await house.save(HEATING)
    assert on(house) == []


async def test_a_timer_left_from_a_dropped_alarm_changes_nothing(house):  # noqa: F811
    await started(house, LOUD)
    await house.armed()
    old = house.alarm
    await house.save({**LOUD, "name": "New"})
    told = dict(house.bus._retain_values)
    await house.alarm.handle_command("", "TRIGGER")
    await old._disarm()  # its timer had fired already
    await old._complete_arming()
    assert house.states["alarm_control_panel", "alarm"] == "armed_away"
    assert on(house) == ["siren", "motor"] and house.bus._retain_values[old._state_topic] == "triggered"
    assert told[old._state_topic] == "armed_away"


async def test_arming_a_triggered_alarm_leaves_its_siren_an_end(house):  # noqa: F811
    await started(house, {**LOUD, "trigger_time": "100ms"})
    await house.alarm.handle_command("", "TRIGGER")
    await house.alarm.handle_command("", PIN % "ARM_AWAY")
    await until(lambda: on(house) == [])
    assert house.alarm.state == "disarmed"


async def test_a_disarm_that_is_cancelled_silences_every_siren(house):  # noqa: F811
    await started(house, LOUD)
    await house.alarm.handle_command("", "TRIGGER")
    disarm = asyncio.create_task(house.alarm.handle_command("", PIN % "DISARM"))
    await asyncio.sleep(0)
    disarm.cancel()
    await asyncio.sleep(0.02)
    assert on(house) == [] and house.states["alarm_control_panel", "alarm"] == "disarmed"


async def test_a_trigger_that_is_cancelled_still_ends(house):  # noqa: F811
    await started(house, {**LOUD, "trigger_time": "100ms"})
    house.relay("motor").held = asyncio.Event()
    trigger = asyncio.create_task(house.alarm.handle_command("", "TRIGGER"))
    await until(lambda: "ON" in house.relay("motor").calls)
    trigger.cancel()
    await until(lambda: house.alarm.state == "disarmed" and on(house) == [])


async def test_no_event_reaches_an_alarm_that_waits_for_the_broker_to_stop(house):  # noqa: F811
    await started(house, LOUD, HEATING)
    await house.armed()
    unsubscribe, answer = house.bus.unsubscribe_and_stop_listen, asyncio.Event()

    async def slow(topic, owner):
        await answer.wait()
        await unsubscribe(topic, owner)

    house.bus.unsubscribe_and_stop_listen = slow
    save = asyncio.create_task(house.save(HEATING))
    await asyncio.sleep(0.05)
    assert not house.templates.alarm_manager.input_map
    house.templates.on_input_event("in_01", "released")
    answer.set()
    await save
    await asyncio.sleep(0.01)
    assert on(house) == []


# ── heaters ──────────────────────────────────────────────────────────────


async def heating(house: House, *others: dict):  # noqa: F811
    await started(house, HEATING, *others)
    thermostat = house.templates.thermostat_manager.get("heating")
    thermostat.update_sensor_temperature("t1", 15.0)
    await until(lambda: on(house) == ["heater"])
    return thermostat


def thermostat(house: House):  # noqa: F811
    return house.templates.thermostat_manager.get("heating")


async def test_a_changed_thermostat_goes_on_heating_without_a_click_and_stops_when_warm(house):  # noqa: F811
    old = await heating(house)
    await house.save(WARMER)
    assert thermostat(house) is not old and thermostat(house).action == "heating"
    assert house.relay("heater").calls == ["ON"]
    thermostat(house).update_sensor_temperature("t1", 24.0)
    await until(lambda: on(house) == [])
    assert house.relay("heater").calls == ["ON", "OFF"]


async def test_a_target_lowered_below_the_temperature_stops_the_heating_at_once(house):  # noqa: F811
    await heating(house)
    await house.save({**HEATING, "target_temperature": 10.0})
    await until(lambda: on(house) == [])


@pytest.mark.parametrize("change", [
    {"output_id": "motor"}, {"mode": "off"}, {"sensor_id": "t2"}, {"output_id": "gone"}, {"id": "other"}, None,
], ids=["output", "mode", "sensor", "missing output", "id", "removed"])
async def test_a_heater_nothing_goes_on_controlling_is_turned_off(house, change):  # noqa: F811
    await heating(house, GATE)
    await house.save(*([{**HEATING, **change}] if change else []), GATE)
    assert "heater" not in on(house)
    if change == {"sensor_id": "t2"}:
        assert thermostat(house).action == "idle"
        thermostat(house).update_sensor_temperature("t2", 15.0)
        await until(lambda: on(house) == ["heater"])


async def test_a_heater_that_is_coming_on_is_waited_for(house):  # noqa: F811
    await started(house, HEATING, GATE)
    house.relay("heater").held = asyncio.Event()
    thermostat(house).update_sensor_temperature("t1", 15.0)
    await until(lambda: "ON" in house.relay("heater").calls)
    save = asyncio.create_task(house.save(GATE))
    await asyncio.sleep(0.02)
    let_go(house, "heater")
    await save
    await asyncio.sleep(0.01)
    assert on(house) == []


async def test_a_heater_another_thermostat_heats_with_stays_on(house):  # noqa: F811
    await heating(house, {**HEATING, "id": "bath", "sensor_id": "t2"})
    house.templates.thermostat_manager.get("bath").update_sensor_temperature("t2", 15.0)
    await house.save({**HEATING, "id": "bath", "sensor_id": "t2"})
    assert on(house) == ["heater"]


async def test_off_while_the_heater_is_coming_on_has_the_last_word(house):  # noqa: F811
    await started(house, HEATING)
    house.relay("heater").held = asyncio.Event()
    thermostat(house).update_sensor_temperature("t1", 15.0)
    await until(lambda: "ON" in house.relay("heater").calls)
    off = asyncio.create_task(thermostat(house).handle_mode_command("", "off"))
    await asyncio.sleep(0.01)
    let_go(house, "heater")
    await off
    await asyncio.sleep(0.01)
    assert on(house) == []


async def test_heat_sent_to_one_that_heats_does_not_make_it_forget_that(house):  # noqa: F811
    await heating(house)
    await thermostat(house).handle_mode_command("", "heat")
    thermostat(house).update_sensor_temperature("t1", 21.0)
    thermostat(house).update_sensor_temperature("t1", 24.0)
    await until(lambda: on(house) == [])


async def test_a_heater_a_restart_brought_back_on_is_turned_off_when_warm(house, monkeypatch):  # noqa: F811
    from tests.unit.core import test_template_reload_keeps_running as home

    monkeypatch.setattr(home, "Relay", SlowRelay)
    monkeypatch.setattr(SlowRelay, "__init__", lambda self, i, real=SlowRelay.__init__: (
        real(self, i), setattr(self, "state", "ON" if i == "heater" else "OFF"))[0])
    await house.start(HEATING)
    thermostat(house).update_sensor_temperature("t1", 24.0)
    await until(lambda: on(house) == [])


async def test_a_heater_a_restart_brought_back_on_under_a_thermostat_that_is_off(house):  # noqa: F811
    bath = {**HEATING, "id": "bath", "output_id": "motor"}
    await started(house, {**HEATING, "mode": "off"}, {**bath, "mode": "off"}, {**bath, "id": "hall"})
    house.templates.thermostat_manager.get("hall").update_sensor_temperature("t1", 15.0)
    await until(lambda: on(house) == ["motor"])
    house.relay("heater").state = "ON"
    await house.templates.turn_off_leftovers()
    assert on(house) == ["motor"]  # another thermostat heats with it


# ── gates ────────────────────────────────────────────────────────────────

BOTH = {"id": "gate", "platform": "gate_cover", "control_mode": "separate", "open_output": "motor",
        "close_output": "siren", "pulse_duration": "100ms"}


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("entries", [[{**GATE, "name": "New"}], [HEATING]], ids=["changed", "removed"])
async def test_a_gate_changed_or_removed_during_its_pulse(house, held, entries):  # noqa: F811
    await started(house, GATE)
    gate = house.templates.gate_manager.get("gate")
    if held:
        house.relay("motor").held = asyncio.Event()
    command = asyncio.create_task(gate.handle_command("", "OPEN"))
    await until(lambda: "ON" in house.relay("motor").calls)
    if not held:
        await command
    await house.save(*entries)
    if held:
        let_go(house, "motor")
    await command
    assert on(house) == [] and gate._pulse_off_timer is None


async def test_a_strike_held_until_the_door_opens_is_let_go_with_its_gate(house):  # noqa: F811
    await started(house, {**GATE, "control_mode": "open_only", "open_sensor": "in_04"})
    await house.templates.gate_manager.get("gate").handle_command("", "OPEN")
    assert on(house) == ["motor"]
    await house.save(HEATING)
    assert on(house) == []


async def test_the_other_direction_during_a_pulse_lets_the_first_relay_go(house):  # noqa: F811
    await started(house, BOTH)
    gate = house.templates.gate_manager.get("gate")
    await gate.handle_command("", "OPEN")
    await gate.handle_command("", "CLOSE")
    assert on(house) == ["siren"]
    await until(lambda: on(house) == [])


async def test_a_pulse_repeated_is_one_longer_pulse(house):  # noqa: F811
    await started(house, BOTH)
    gate = house.templates.gate_manager.get("gate")
    await asyncio.gather(gate.handle_command("", "OPEN"), gate.handle_command("", "OPEN"))
    assert on(house) == ["motor"]
    await until(lambda: on(house) == [])
    assert gate._pulse_off_timer is None and gate._pulsed is None


# ── the application stops ────────────────────────────────────────────────


async def test_the_application_leaves_nothing_on_but_what_it_did_not_turn_on(house):  # noqa: F811
    await started(house, {**LOUD, "outputs": [{"id": "siren"}]}, HEATING, GATE,
                  {**LOUD, "id": "porch", "outputs": [{"id": "valve_3", "type": "light"}]})
    house.relay("valve_3").state = "ON"  # by hand, and its alarm never triggered
    await house.alarm.handle_command("", "TRIGGER")
    thermostat(house).update_sensor_temperature("t1", 15.0)
    await house.templates.gate_manager.get("gate").handle_command("", "OPEN")
    await until(lambda: len(on(house)) == 4)

    await Manager.stop(SimpleNamespace(
        templates=house.templates, irrigation=house.irrigation, canopen=None, _pending_delayed_actions={},
        remote_devices=MagicMock(stop_all_connections=house.irrigation.stop)))

    assert on(house) == ["valve_3"]


async def test_a_siren_and_a_gate_relay_a_restart_brought_back_are_turned_off(house):  # noqa: F811
    siren = {"id": "siren"}
    await started(house, {**LOUD, "outputs": [siren, {"id": "valve_3", "type": "light"}]}, GATE)
    for name in ("siren", "motor", "valve_3"):
        house.relay(name).state = "ON"
    await Manager._turn_off_leftovers(SimpleNamespace(templates=house.templates, irrigation=house.irrigation))
    assert on(house) == ["valve_3"]

    await house.alarm.handle_command("", "TRIGGER")
    await house.templates.gate_manager.get("gate").handle_command("", "OPEN")
    await house.templates.turn_off_leftovers()  # in use now
    assert on(house) == ["siren", "motor", "valve_3"]


# ── a null in the file ───────────────────────────────────────────────────


async def test_a_null_is_as_good_as_a_missing_key(house):  # noqa: F811
    await started(house, {k: v for k, v in LOUD.items() if k != "area"})
    alarm = house.alarm
    house.write({**LOUD, "area": None})
    house.helper._stored = None
    assert await house.reload() == {}
    assert house.alarm is alarm

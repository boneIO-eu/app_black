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


# ── a power cut ──────────────────────────────────────────────────────────

SHORT = {**LOUD, "trigger_time": "150ms"}


async def after_a_power_cut(house: House, *entries: dict, stored: dict, on: tuple = ("siren",)) -> None:  # noqa: F811
    """The application starts with the states on disk and the relays as they were."""
    house.states.update({("alarm_control_panel", alarm): state for alarm, state in stored.items() if state})
    await started(house, *entries)
    for name in on:
        house.relay(name).state = "ON"
    await Manager._turn_off_leftovers(SimpleNamespace(templates=house.templates, irrigation=house.irrigation))


@pytest.mark.parametrize("armed", ["armed_away", "armed_home", "armed_night"])
async def test_a_power_cut_does_not_end_a_sounding_alarm(house, armed):  # noqa: F811
    await after_a_power_cut(house, SHORT, stored={"alarm": armed})
    assert house.alarm.state == "triggered" and on(house) == ["siren", "motor"]
    await until(lambda: on(house) == [])
    assert house.alarm.state == armed and house.states["alarm_control_panel", "alarm"] == armed
    assert house.bus._retain_values[house.alarm._state_topic] == armed


async def test_a_disarm_ends_an_alarm_that_went_on_after_a_power_cut(house):  # noqa: F811
    await after_a_power_cut(house, LOUD, stored={"alarm": "armed_away"})
    await house.alarm.handle_command("", PIN % "DISARM")
    assert on(house) == [] and house.alarm.state == "disarmed" and house.alarm._trigger_timer is None
    assert house.states["alarm_control_panel", "alarm"] == "disarmed"


@pytest.mark.parametrize("stored", ["disarmed", None])
async def test_a_siren_of_an_alarm_that_is_not_armed_is_turned_off_after_a_power_cut(house, stored):  # noqa: F811
    await after_a_power_cut(house, LOUD, stored={"alarm": stored})
    assert on(house) == [] and house.alarm.state == "disarmed"


async def test_only_a_siren_tells_that_an_alarm_was_sounding(house):  # noqa: F811
    entry = {**LOUD, "outputs": [{"id": "siren"}, {"id": "motor", "type": "light"}]}
    await after_a_power_cut(house, entry, stored={"alarm": "armed_away"}, on=("motor",))
    assert house.alarm.state == "armed_away" and on(house) == ["motor"]


@pytest.mark.parametrize("order", [("alarm", "garage"), ("garage", "alarm")])
async def test_a_shared_siren_sounds_on_for_the_alarm_that_was_armed(house, order):  # noqa: F811
    await after_a_power_cut(
        house, *({**SHORT, "id": i} for i in order), stored={"alarm": "armed_away", "garage": "disarmed"})
    assert house.alarm.state == "triggered" and house.templates.alarm_manager.get("garage").state == "disarmed"
    assert on(house) == ["siren", "motor"] and "OFF" not in house.relay("siren").calls
    await until(lambda: on(house) == [])


async def test_a_power_cut_while_the_sirens_are_being_turned_off_finds_the_alarm_disarmed(house):  # noqa: F811
    await started(house, LOUD)
    await house.armed()
    await house.alarm.handle_command("", "TRIGGER")
    asyncio.create_task(house.alarm.handle_command("", PIN % "DISARM"))
    await asyncio.sleep(0)
    assert on(house) and house.states["alarm_control_panel", "alarm"] == "disarmed"
    await until(lambda: on(house) == [])


# ── what an alarm did not turn on ────────────────────────────────────────


@pytest.mark.parametrize("entries", [[{**LOUD, "name": "New"}], [HEATING]], ids=["changed", "removed"])
@pytest.mark.parametrize("by_alarm", [False, True])
async def test_a_light_of_an_alarm_goes_off_with_it_only_if_the_alarm_turned_it_on(house, entries, by_alarm):  # noqa: F811
    lit = {**LOUD, "outputs": [{"id": "siren"}, {"id": "motor", "type": "light"}]}
    await started(house, lit)
    if by_alarm:
        await house.alarm.handle_command("", "TRIGGER")
    else:
        house.relay("siren").state = house.relay("motor").state = "ON"
    await house.save(*({**e, "outputs": lit["outputs"]} if e["id"] == "alarm" else e for e in entries))
    assert on(house) == ([] if by_alarm else ["motor"])


@pytest.mark.parametrize("end", ["disarm", "time"])
async def test_a_siren_two_alarms_sound_ends_with_the_last(house, end):  # noqa: F811
    await started(house, SHORT if end == "time" else LOUD, {**LOUD, "id": "garage"})
    garage = house.templates.alarm_manager.get("garage")
    await garage.handle_command("", "TRIGGER")
    await house.alarm.handle_command("", "TRIGGER")
    if end == "disarm":
        await house.alarm.handle_command("", PIN % "DISARM")
    await until(lambda: house.alarm.state == "disarmed")
    await asyncio.sleep(0.02)
    assert on(house) == ["siren", "motor"] and "OFF" not in house.relay("siren").calls
    await garage.handle_command("", PIN % "DISARM")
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


def heater_on_at_start(monkeypatch) -> None:
    from tests.unit.core import test_template_reload_keeps_running as home

    monkeypatch.setattr(home, "Relay", SlowRelay)
    monkeypatch.setattr(SlowRelay, "__init__", lambda self, i, real=SlowRelay.__init__: (
        real(self, i), setattr(self, "state", "ON" if i == "heater" else "OFF"))[0])


async def test_a_heater_a_restart_brought_back_on_is_turned_off_when_warm(house, monkeypatch):  # noqa: F811
    heater_on_at_start(monkeypatch)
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


# ── thermostats that share a heater ──────────────────────────────────────

ROOM_A = {**HEATING, "id": "a", "sensor_id": "ta"}
ROOM_B = {**HEATING, "id": "b", "sensor_id": "tb"}


def warm(house: House, room: str, temperature: float) -> None:  # noqa: F811
    house.templates.thermostat_manager.get(room).update_sensor_temperature(f"t{room}", temperature)


def action(house: House, room: str) -> str:  # noqa: F811
    return house.templates.thermostat_manager.get(room).action


async def both_heat(house: House, *others: dict) -> None:  # noqa: F811
    await started(house, ROOM_A, ROOM_B, *others)
    warm(house, "a", 15.0)
    warm(house, "b", 15.0)
    await asyncio.sleep(0.02)
    assert on(house) == ["heater"]
    house.relay("heater").calls.clear()


@pytest.mark.parametrize("entries", [(ROOM_A, ROOM_B), (ROOM_B, ROOM_A)], ids=["ab", "ba"])
@pytest.mark.parametrize("first", ["a", "b"])
async def test_after_a_restart_the_cold_room_keeps_the_shared_heater_on(house, monkeypatch, entries, first):  # noqa: F811
    heater_on_at_start(monkeypatch)
    await house.start(*entries)
    for room in ("a", "b") if first == "a" else ("b", "a"):
        warm(house, room, 17.0 if room == "a" else 24.0)
        await asyncio.sleep(0.01)
    assert "OFF" not in house.relay("heater").calls and on(house) == ["heater"]
    assert (action(house, "a"), action(house, "b")) == ("heating", "idle")
    warm(house, "a", 24.0)
    await until(lambda: on(house) == [])


async def test_the_last_room_that_gets_warm_turns_the_shared_heater_off(house):  # noqa: F811
    await both_heat(house)
    warm(house, "b", 24.0)
    await asyncio.sleep(0.02)
    assert on(house) == ["heater"] and "OFF" not in house.relay("heater").calls
    assert (action(house, "a"), action(house, "b")) == ("heating", "idle")
    warm(house, "a", 24.0)
    await until(lambda: on(house) == [])


async def test_a_warm_room_added_to_a_heater_that_is_on_leaves_it_on(house):  # noqa: F811
    await started(house, ROOM_A)
    warm(house, "a", 15.0)
    await until(lambda: on(house) == ["heater"])
    await house.save(ROOM_A, ROOM_B)
    warm(house, "b", 24.0)
    await asyncio.sleep(0.02)
    assert house.relay("heater").calls == ["ON"] and action(house, "b") == "idle"
    warm(house, "a", 24.0)
    await until(lambda: on(house) == [])


@pytest.mark.parametrize("entries", [
    [{**ROOM_A, "target_temperature": 10.0}, ROOM_B], [{**ROOM_A, "output_id": "motor"}, ROOM_B],
    [{**ROOM_A, "sensor_id": "tz"}, ROOM_B], [{**ROOM_A, "mode": "off"}, ROOM_B], [ROOM_B],
], ids=["target", "output", "sensor", "mode", "removed"])
async def test_one_of_two_changed_or_removed_leaves_the_heater_to_the_other(house, entries):  # noqa: F811
    await both_heat(house)
    await house.save(*entries)
    await asyncio.sleep(0.02)
    assert "heater" in on(house) and "OFF" not in house.relay("heater").calls
    warm(house, "b", 24.0)
    await until(lambda: "heater" not in on(house))


async def test_off_for_one_of_two_leaves_the_heater_to_the_other(house):  # noqa: F811
    await both_heat(house)
    await house.templates.thermostat_manager.get("a").handle_mode_command("", "off")
    assert on(house) == ["heater"] and action(house, "a") == "off"
    await house.templates.thermostat_manager.get("b").handle_mode_command("", "off")
    assert on(house) == []


async def test_a_call_for_heat_right_after_the_other_ended_wins(house):  # noqa: F811
    await started(house, ROOM_A, ROOM_B)
    warm(house, "a", 15.0)
    await until(lambda: on(house) == ["heater"])
    turn_off = house.relay("heater").async_turn_off

    async def slow(timestamp=None):
        await asyncio.sleep(0.03)
        return await turn_off()

    house.relay("heater").async_turn_off = slow
    warm(house, "a", 24.0)
    await asyncio.sleep(0.01)
    warm(house, "b", 15.0)
    await asyncio.sleep(0.1)
    assert on(house) == ["heater"]


# ── a sensor or a relay that does not answer ─────────────────────────────


async def test_a_heater_found_on_without_a_temperature_in_time_is_turned_off(house, monkeypatch):  # noqa: F811
    monkeypatch.setattr("boneio.components.template.thermostat.FIRST_READING_LIMIT_S", 0.1)
    heater_on_at_start(monkeypatch)
    await house.start(HEATING)
    await asyncio.sleep(0.02)
    assert on(house) == ["heater"] and thermostat(house).action == "idle"
    await until(lambda: on(house) == [])
    thermostat(house).update_sensor_temperature("t1", 15.0)
    await until(lambda: on(house) == ["heater"])


async def test_a_silent_sensor_does_not_take_the_heater_from_the_other_room(house, monkeypatch):  # noqa: F811
    monkeypatch.setattr("boneio.components.template.thermostat.FIRST_READING_LIMIT_S", 0.05)
    heater_on_at_start(monkeypatch)
    await house.start(ROOM_A, ROOM_B)
    warm(house, "a", 17.0)
    await asyncio.sleep(0.1)
    assert on(house) == ["heater"] and not house.templates.thermostat_manager.get("b").calls_for_heat


async def test_a_relay_that_does_not_answer_holds_up_neither_a_command_nor_a_save(house, monkeypatch):  # noqa: F811
    monkeypatch.setattr("boneio.components.template.thermostat.COMMAND_LIMIT_S", 0.03)
    await started(house, HEATING, GATE)
    house.relay("heater").held = asyncio.Event()
    thermostat(house).update_sensor_temperature("t1", 15.0)
    await until(lambda: "ON" in house.relay("heater").calls)
    async with asyncio.timeout(1):
        await thermostat(house).handle_mode_command("", "off")
        await house.save(GATE)
    let_go(house, "heater")  # it comes on after all
    await until(lambda: house.relay("heater").calls[-1] == "OFF" and on(house) == [])
    await asyncio.sleep(0.02)
    assert on(house) == []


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

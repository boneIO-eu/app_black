"""After a power cut or a restart an alarm goes on where it was, and nothing sounds that nobody triggered.

The state file is the real one, copied at the moment of the cut; relays come
back as each test says, since on the controller they are stored separately.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from types import SimpleNamespace

import pytest

from boneio.components.template import alarm_panel
from boneio.core.manager.manager import Manager
from boneio.core.state import StateManager
from tests.unit.core.test_irrigation_nothing_stays_open import a_manager
from tests.unit.core.test_template_nothing_stays_on import LOUD, SHORT, SlowRelay, let_go, on, started
from tests.unit.core.test_template_reload_keeps_running import HEATING, PIN, House, house, until  # noqa: F401

ALARMS = "alarm_control_panel"
PHASE = "alarm_phase"
LIT = {**LOUD, "outputs": [{"id": "siren"}, {"id": "motor", "type": "light"}]}


def stored(house: House) -> dict:  # noqa: F811
    path = house.file.with_name("state.json")
    return json.loads(path.read_text()) if path.exists() else {}


async def on_disk(house: House, phase: str | None) -> None:  # noqa: F811
    """Until the file says that the alarm is in ``phase``."""
    await until(lambda: (stored(house).get(PHASE, {}).get("alarm") or {}).get("phase") == phase)


async def after_the_cut(house: House, *entries: dict, relays: tuple[str, ...] = (), states=None) -> House:  # noqa: F811
    """The application started anew with the state file as it is now and ``relays`` on."""
    path = house.file.parent / "again"
    path.mkdir()
    if states is not None:
        (path / "state.json").write_text(json.dumps(states))
    elif (old := house.file.with_name("state.json")).exists():
        shutil.copy(old, path / "state.json")
    again = await started(House(path), *entries)
    for name in relays:
        again.relay(name).state = "ON"
    await settle(again)
    return again


async def settle(house: House) -> None:  # noqa: F811
    await Manager._turn_off_leftovers(SimpleNamespace(templates=house.templates, irrigation=house.irrigation))


async def sounding(house: House, *entries: dict) -> None:  # noqa: F811
    await started(house, *entries)
    await house.armed()
    await house.alarm.handle_command("", "TRIGGER")
    await on_disk(house, "triggered")


# ── triggered ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("relays", [("siren", "motor"), ()], ids=["relays on", "relays not on yet"])
async def test_a_triggered_alarm_goes_on_and_ends_armed(house, relays):  # noqa: F811
    await sounding(house, SHORT)
    again = await after_the_cut(house, SHORT, relays=relays)
    assert again.alarm.state == "triggered" and on(again) == ["siren", "motor"]
    await until(lambda: on(again) == [])
    assert again.alarm.state == again.states[ALARMS, "alarm"] == "armed_away"
    await on_disk(again, None)


async def test_a_disarm_ends_an_alarm_that_went_on(house):  # noqa: F811
    await sounding(house, LOUD)
    again = await after_the_cut(house, LOUD, relays=("siren",))
    await again.alarm.handle_command("", PIN % "DISARM")
    assert on(again) == [] and again.alarm.state == "disarmed" and again.alarm._trigger_timer is None
    await on_disk(again, None)
    assert stored(again)[ALARMS]["alarm"] == "disarmed"


async def test_a_panic_while_disarmed_goes_on_and_ends_disarmed(house):  # noqa: F811
    await started(house, SHORT)
    await house.alarm.handle_command("", "TRIGGER")
    await on_disk(house, "triggered")
    again = await after_the_cut(house, SHORT)
    assert again.alarm.state == "triggered" and on(again) == ["siren", "motor"]
    await until(lambda: on(again) == [])
    assert again.alarm.state == "disarmed"


async def test_it_is_on_disk_at_once_although_every_other_change_puts_the_save_off(house):  # noqa: F811
    await started(house, LOUD)
    house.relay("siren").held = asyncio.Event()
    trigger = asyncio.create_task(house.alarm.handle_command("", "TRIGGER"))
    async with asyncio.timeout(0.5):
        while not stored(house).get(PHASE):
            house.store.save_attribute("output", "lamp", True)
            await asyncio.sleep(0.005)
    # and no relay waited for it, nor it for a relay
    assert house.relay("siren").calls == ["ON"] and on(house) == []
    assert stored(house)[PHASE]["alarm"] == {"phase": "triggered", "armed": "disarmed", "outputs": ["siren", "motor"]}
    let_go(house, "siren")
    await trigger


async def test_a_cut_before_the_trigger_is_on_disk_leaves_the_alarm_armed_and_silent(house):  # noqa: F811
    await started(house, LOUD)
    await house.armed()
    await house.store.flush()
    before = stored(house)
    await house.alarm.handle_command("", "TRIGGER")
    again = await after_the_cut(house, LOUD, relays=("siren",), states=before)
    assert again.alarm.state == "armed_away" and on(again) == []


async def test_a_cut_right_after_a_disarm_does_not_bring_the_alarm_back(house):  # noqa: F811
    await sounding(house, LIT)
    never = asyncio.Event()  # not before the cut
    for name in ("siren", "motor"):
        house.relay(name).async_turn_off = never.wait
    disarm = asyncio.create_task(house.alarm.handle_command("", PIN % "DISARM"))
    await on_disk(house, None)
    assert on(house) == ["siren", "motor"] and stored(house)[ALARMS]["alarm"] == "disarmed"
    again = await after_the_cut(house, LIT, relays=("siren", "motor"))
    assert again.alarm.state == "disarmed" and on(again) == ["motor"]  # a light may be on for another reason
    never.set()
    await disarm


async def test_the_phase_is_written_only_when_it_changes(house, monkeypatch):  # noqa: F811
    await sounding(house, LOUD)
    writes = []
    monkeypatch.setattr(house.store, "write_now", lambda: writes.append(1))
    await house.alarm.handle_command("", "TRIGGER")
    assert writes == []
    await house.alarm.handle_command("", PIN % "DISARM")
    assert writes  # asked for together, they are one write
    writes.clear()
    await house.alarm.handle_command("", PIN % "DISARM")
    assert writes == []


async def test_the_end_of_the_application_keeps_the_phase(house):  # noqa: F811
    await sounding(house, LOUD)
    house.store.cancel_pending_and_save()
    await house.templates.stop()
    assert on(house) == [] and stored(house)[PHASE]["alarm"]["phase"] == "triggered"
    again = await after_the_cut(house, LOUD)
    assert again.alarm.state == "triggered" and on(again) == ["siren", "motor"]


async def test_arming_and_disarming_are_on_disk_at_once(house):  # noqa: F811
    await started(house, LOUD)
    for command, state in (("ARM_AWAY", "armed_away"), ("DISARM", "disarmed")):
        await house.alarm.handle_command("", PIN % command)
        async with asyncio.timeout(0.5):
            while stored(house).get(ALARMS, {}).get("alarm") != state:
                house.store.save_attribute("output", "lamp", True)  # puts the usual save off
                await asyncio.sleep(0.005)


@pytest.mark.parametrize("what", ["trigger", "removal"])
async def test_a_write_that_fails_is_made_again(house, monkeypatch, what):  # noqa: F811
    await started(house, LOUD, HEATING)
    if what == "removal":
        await house.alarm.handle_command("", "TRIGGER")
        await on_disk(house, "triggered")
        await asyncio.sleep(1.1)  # nothing else is waiting to be saved
    replace = house.store._replace_file
    monkeypatch.setattr(house.store, "_replace_file", lambda _payload: monkeypatch.setattr(house.store, "_replace_file", replace))
    if what == "trigger":
        house.store._state["alarm_control_panel"] = {}
        house.store._state[PHASE] = {"alarm": {"phase": "triggered", "armed": "disarmed", "outputs": []}}
        house.store.write_now()
    else:
        await house.save(HEATING)
    await until(lambda: stored(house).get(PHASE, {}).get("alarm", {}).get("phase") == ("triggered" if what == "trigger" else None)
                and house.store._replace_file is replace)


# ── pending ──────────────────────────────────────────────────────────────


async def test_an_entry_delay_runs_again_in_full_and_can_still_be_disarmed(house):  # noqa: F811
    entry = {**LOUD, "delay_time": "100ms"}
    await started(house, entry)
    await house.armed()
    house.templates.on_input_event("in_02", "released")
    await on_disk(house, "pending")
    again = await after_the_cut(house, entry, relays=("siren",))  # by hand: not of this alarm
    assert again.alarm.state == "pending" and on(again) == []
    await until(lambda: on(again) == ["siren", "motor"])
    assert again.alarm.state == "triggered"

    await again.alarm.handle_command("", PIN % "DISARM")
    await on_disk(again, None)


async def test_arming_anew_during_the_entry_delay_ends_the_stored_phase(house):  # noqa: F811
    await started(house, {**LOUD, "arming_time": "10s"})
    house.states.update({(ALARMS, "alarm"): "armed_away"})
    house.alarm._state = "armed_away"
    house.templates.on_input_event("in_02", "released")
    await on_disk(house, "pending")
    await house.alarm.handle_command("", PIN % "ARM_AWAY")
    assert house.alarm.state == "arming"
    await on_disk(house, None)


# ── nobody triggered it ──────────────────────────────────────────────────


@pytest.mark.parametrize("state", ["armed_away", "disarmed", None])
async def test_a_siren_that_no_alarm_accounts_for_goes_off_and_a_light_stays(house, state):  # noqa: F811
    states = {ALARMS: {"alarm": state}} if state else {}
    again = await after_the_cut(house, LIT, relays=("siren", "motor"), states=states)
    assert again.alarm.state == (state or "disarmed") and on(again) == ["motor"]


async def test_a_phase_that_belongs_to_another_state_is_ignored(house):  # noqa: F811
    """An older application disarmed the alarm in between and knew nothing of the phase."""
    states = {ALARMS: {"alarm": "disarmed"}, PHASE: {"alarm": {"phase": "triggered", "armed": "armed_away", "outputs": ["siren"]}}}
    again = await after_the_cut(house, LOUD, relays=("siren",), states=states)
    assert again.alarm.state == "disarmed" and on(again) == []
    await on_disk(again, None)


@pytest.mark.parametrize("phase", ["triggered", {"phase": "singing", "armed": "disarmed"}, {}, 7])
async def test_a_phase_that_does_not_read_stops_no_start(house, phase):  # noqa: F811
    again = await after_the_cut(house, LOUD, relays=("siren",), states={PHASE: {"alarm": phase}})
    assert again.alarm.state == "disarmed" and on(again) == []


async def test_an_older_application_reads_the_armed_state(house):  # noqa: F811
    await sounding(house, LOUD)
    assert stored(house)[ALARMS] == {"alarm": "armed_away"}


# ── changed, removed, used again ─────────────────────────────────────────


async def test_two_alarms_on_one_siren_each_go_on_as_they_were(house):  # noqa: F811
    both = (LOUD, {**SHORT, "id": "garage"})
    await sounding(house, *both)
    again = await after_the_cut(house, *both, relays=("siren", "motor"))
    garage = again.templates.alarm_manager.get("garage")
    assert (again.alarm.state, garage.state) == ("triggered", "disarmed")
    assert on(again) == ["siren", "motor"] and "OFF" not in again.relay("siren").calls


async def test_a_change_ends_the_phase_before_the_relays_and_a_removed_id_starts_clean(house):  # noqa: F811
    await sounding(house, LOUD)
    turned_off = asyncio.Event()
    house.relay("siren").async_turn_off = turned_off.wait
    save = asyncio.create_task(house.save({**LOUD, "name": "New"}))
    await on_disk(house, None)
    turned_off.set()
    await save
    assert house.alarm.state == "armed_away"

    await house.alarm.handle_command("", "TRIGGER")
    await on_disk(house, "triggered")
    await house.save({**LOUD, "id": "other"})
    await on_disk(house, None)
    await house.save(LOUD)
    assert house.alarm.state != "triggered"


async def test_an_alarm_taken_out_while_the_power_was_off(house):  # noqa: F811
    await sounding(house, LOUD, HEATING)
    again = await after_the_cut(house, HEATING, relays=("siren", "motor"))
    assert on(again) == []
    await on_disk(again, None)


async def test_an_alarm_that_does_not_come_up_keeps_its_phase_and_its_siren_is_not_left_on(house, monkeypatch):  # noqa: F811
    from boneio.core.manager.templates.alarm import AlarmManager

    await sounding(house, LOUD)
    with monkeypatch.context() as patched:
        patched.setattr(AlarmManager, "configure", lambda *_: 1 / 0)
        again = await after_the_cut(house, LOUD, relays=("siren",))
    assert on(again) == [] and again.states[PHASE, "alarm"]["phase"] == "triggered"


async def test_an_output_taken_from_the_alarm_while_the_power_was_off_goes_off(house):  # noqa: F811
    await sounding(house, LOUD)
    again = await after_the_cut(house, {**LOUD, "outputs": [{"id": "siren"}]}, relays=("siren", "motor"))
    assert again.alarm.state == "triggered" and on(again) == ["siren"]


async def test_no_backup_carries_the_phase_and_none_brings_it_back(house, tmp_path):  # noqa: F811
    await sounding(house, LOUD)
    backup, old = tmp_path / "backup.json", tmp_path / "old.json"
    house.store.backup(str(backup))
    assert json.loads(backup.read_text()) == {ALARMS: {"alarm": "armed_away"}}

    old.write_text(json.dumps(house.store.state))
    other = StateManager(str(tmp_path / "other.json"))
    assert other.restore(str(old)) and json.loads((tmp_path / "other.json").read_text()) == {ALARMS: {"alarm": "armed_away"}}


# ── a siren on another device ────────────────────────────────────────────


class RemoteSiren(SlowRelay):
    is_remote = True
    available = False
    reachable = property(lambda self: self.available)

    async def async_turn_on(self, timestamp=None) -> bool:
        return await super().async_turn_on() if self.available else False


async def remote(house: House, monkeypatch, *entries: dict) -> RemoteSiren:  # noqa: F811
    monkeypatch.setattr(alarm_panel, "REMOTE_RETRY_S", 0.01)
    await started(house, *entries)
    siren = house.outputs._outputs["siren"] = RemoteSiren("siren")
    house.templates.rebind_outputs()
    return siren


async def test_a_remote_siren_that_connects_after_the_start_sounds(house, monkeypatch):  # noqa: F811
    house.states.update({(PHASE, "alarm"): {"phase": "triggered", "armed": "disarmed", "outputs": ["siren"]}})
    siren = await remote(house, monkeypatch, LOUD)
    await settle(house)
    await asyncio.sleep(0.03)
    assert house.alarm.state == "triggered" and on(house) == ["motor"]
    siren.available = True
    await until(lambda: on(house) == ["siren", "motor"])
    await house.alarm.handle_command("", PIN % "DISARM")
    await asyncio.sleep(0.03)
    assert on(house) == []


async def test_a_remote_siren_sounds_again_after_its_device_was_away_but_not_when_switched_off(house, monkeypatch):  # noqa: F811
    siren = await remote(house, monkeypatch, LOUD)
    siren.available = True
    await house.alarm.handle_command("", "TRIGGER")
    siren.state = "OFF"  # at the device
    await asyncio.sleep(0.05)
    assert on(house) == ["motor"]
    siren.available = False
    await asyncio.sleep(0.05)
    siren.available = True
    await until(lambda: on(house) == ["siren", "motor"])


async def test_a_siren_out_of_reach_is_told_of_once_and_when_it_is_back(house, monkeypatch, caplog):  # noqa: F811
    caplog.set_level("INFO")
    siren = await remote(house, monkeypatch, LOUD)
    await house.alarm.handle_command("", "TRIGGER")
    await asyncio.sleep(0.05)
    siren.available, turn_on = True, siren.async_turn_on

    async def broken(timestamp=None):
        raise OSError("no answer")

    siren.async_turn_on = broken
    await asyncio.sleep(0.05)
    siren.async_turn_on = turn_on
    await until(lambda: "siren" in on(house))
    await asyncio.sleep(0.02)
    about = [r.getMessage() for r in caplog.records if "output siren" in r.getMessage()]
    assert len(about) == 2 and "trying again" in about[0] and "is back" in about[1]


def test_an_output_is_reachable_as_its_device_tells():
    from boneio.components.output.remote import RemoteOutputBase

    output = RemoteOutputBase(id="s", name="S", device_id="d", output_id="o", remote_source="can", event_bus=None)
    assert not output.reachable  # no device yet
    for device, reachable in (({}, True), ({"is_online": False}, False), ({"is_online": True}, True), ({"connected": False}, False)):
        output._device_manager = SimpleNamespace(**device)
        assert output.reachable is reachable


async def test_a_remote_siren_that_comes_back_after_the_disarm_stays_off(house, monkeypatch):  # noqa: F811
    siren = await remote(house, monkeypatch, LOUD)
    await house.alarm.handle_command("", "TRIGGER")
    siren.available, siren.held = True, asyncio.Event()
    await until(lambda: "ON" in siren.calls)
    await house.alarm.handle_command("", PIN % "DISARM")
    let_go(house, "siren")
    await asyncio.sleep(0.03)
    assert on(house) == []


# ── the rest ─────────────────────────────────────────────────────────────


async def test_a_disarm_of_a_quiet_alarm_leaves_a_light_it_did_not_turn_on(house):  # noqa: F811
    await started(house, LIT)
    house.relay("siren").state = house.relay("motor").state = "ON"
    await house.alarm.handle_command("", PIN % "DISARM")
    assert on(house) == ["motor"]


@pytest.mark.parametrize("states", [{PHASE: {"alarm": {}}}, {}])
async def test_an_alarm_that_was_the_only_template_is_settled_too(monkeypatch, states):
    manager = a_manager(monkeypatch, states=states)
    await asyncio.gather(*manager.get_tasks().values())
    assert manager.templates.turn_off_leftovers.await_count == len(states)

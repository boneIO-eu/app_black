"""Whatever comes while a zone is starting or changing, no valve or pump stays on without a cycle.

Relays and delays yield, as they do on the controller, so a stop, a pause or a
reload lands between any two steps of a start.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from boneio.components.irrigation import controller as controller_module
from boneio.components.irrigation import water_source as water_source_module
from boneio.components.irrigation.controller import ControllerState
from boneio.core.manager.manager import Manager
from tests.unit.core.test_template_reload_keeps_running import GARDEN, YARD, House, Relay, house, until  # noqa: F401

DELAY = 0.05  # what a second of a configured delay takes here
WATER = ("valve_1", "valve_2", "valve_3", "pump", "motor")


class SlowRelay(Relay):
    """A relay that switches some time after it was told to; ``held`` keeps an ON on its way."""

    def __init__(self, relay_id: str) -> None:
        super().__init__(relay_id)
        self.held: asyncio.Event | None = None

    async def async_turn_on(self, timestamp=None) -> bool:
        self.calls.append("ON")
        await asyncio.sleep(0.001)
        if self.held is not None:
            await self.held.wait()
        self.state = "ON"
        await asyncio.sleep(0)
        return True

    async def async_turn_off(self, timestamp=None) -> bool:
        await asyncio.sleep(0.001)
        return await super().async_turn_off()


@pytest.fixture(autouse=True)
def short_delays(monkeypatch):
    real = asyncio.sleep
    quick = SimpleNamespace(**{n: getattr(asyncio, n) for n in dir(asyncio) if not n.startswith("__")})
    quick.sleep = lambda seconds: real(seconds * DELAY)
    monkeypatch.setattr(controller_module, "asyncio", quick)
    monkeypatch.setattr(water_source_module, "asyncio", quick)


def garden(source: dict | None = None, **more) -> dict:
    return {**GARDEN, "schedule": [], "water_sources": [{"id": "well", "outputs": ["motor", "pump"], **(source or {})}], **more}


async def started(house: House, entry: dict, *others: dict) -> House:  # noqa: F811
    await house.start(entry, *others)
    house.outputs._outputs = {name: SlowRelay(name) for name in house.outputs._outputs}
    house.irrigation.rebind_outputs()
    return house


def on(house: House) -> list[str]:  # noqa: F811
    return [name for name in WATER if house.relay(name).state == "ON"]


async def settled() -> None:
    await asyncio.sleep(4 * DELAY)


async def in_a_start(house: House, point: str) -> tuple[dict, asyncio.Task]:  # noqa: F811
    """A cycle stopped short at ``point``: the entry it runs, and what is running it."""
    entry, reached, held = {
        "pump_start_valve_delay": (garden({"pump_start_valve_delay": "2s"}), lambda: on(house) == ["pump", "motor"], None),
        "valve_open_delay": (garden(valve_open_delay="2s"), lambda: on(house) == ["pump", "motor"], None),
        "output_start_delay": (garden({"output_start_delay": "2s"}), lambda: on(house) == ["motor"], None),
        "pump_start_pump_delay": (garden({"pump_start_pump_delay": "2s"}), lambda: on(house) == ["valve_1"], None),
        "valve": (garden(), lambda: "ON" in house.relay("valve_1").calls, "valve_1"),
        "pump": (garden(), lambda: "ON" in house.relay("pump").calls, "pump"),
        "pump after valve": (garden({"pump_start_pump_delay": "1s"}), lambda: "ON" in house.relay("pump").calls, "pump"),
        "valve_overlap": (garden(valve_overlap="2s"), lambda: on(house) == ["valve_1", "valve_2", "pump", "motor"], None),
        "next valve": (garden(valve_overlap="1s"), lambda: "ON" in house.relay("valve_2").calls, "valve_2"),
        "between zones": (garden(valve_open_delay="2s"), lambda: on(house) == ["pump", "motor"], None),
    }[point]
    await started(house, entry)
    if held:
        house.relay(held).held = asyncio.Event()
    if point in ("valve_overlap", "next valve", "between zones"):
        await house.garden.start_full_cycle()
        assert "valve_1" in on(house)
        running = asyncio.create_task(house.garden._zone_timer_callback(None))
    else:
        running = asyncio.create_task(house.garden.start_full_cycle())
    await until(reached)
    return entry, running


POINTS = ("pump_start_valve_delay", "valve_open_delay", "output_start_delay", "pump_start_pump_delay",
          "valve", "pump", "pump after valve", "valve_overlap", "next valve", "between zones")


def release(house: House) -> None:  # noqa: F811
    for name in WATER:
        if house.relay(name).held is not None:
            house.relay(name).held.set()
            house.relay(name).held = None


@pytest.mark.parametrize("point", POINTS)
async def test_off_during_a_start(house, point):  # noqa: F811
    _, running = await in_a_start(house, point)
    await house.garden.handle_main_command("OFF")
    release(house)
    await running
    await settled()
    assert on(house) == [] and house.garden.is_idle


@pytest.mark.parametrize("point", POINTS)
async def test_a_changed_controller_saved_during_a_start(house, point):  # noqa: F811
    entry, running = await in_a_start(house, point)
    old = house.garden
    save = asyncio.create_task(house.save({**entry, "repeat": 1}))
    await asyncio.sleep(DELAY)
    release(house)
    assert await save == {}
    # Closed by the time the new one can be told to start.
    assert on(house) == [] and house.garden is not old
    await running
    await settled()
    assert on(house) == [] and old.is_idle and house.garden.is_idle


@pytest.mark.parametrize("point", POINTS)
async def test_a_pause_during_a_start_turns_all_off_and_resuming_waters(house, point):  # noqa: F811
    _, running = await in_a_start(house, point)
    await house.garden.pause()
    release(house)
    await running
    await settled()
    assert on(house) == [] and house.garden.state is ControllerState.PAUSED

    await house.garden.resume()
    assert [name for name in on(house) if name.startswith("valve")] and "pump" in on(house)
    await house.garden.handle_main_command("OFF")
    assert on(house) == []


@pytest.mark.parametrize("point", POINTS)
async def test_off_and_on_again_during_a_start_waters_and_then_stops(house, point):  # noqa: F811
    _, running = await in_a_start(house, point)
    await house.garden.handle_main_command("OFF")
    again = asyncio.create_task(house.garden.start_full_cycle())
    await asyncio.sleep(0)
    release(house)
    await asyncio.gather(running, again)
    await settled()
    assert on(house) == ["valve_1", "pump", "motor"] and house.garden._zone_timer_cancel
    await house.garden.handle_main_command("OFF")
    assert on(house) == []


async def test_off_while_the_last_stop_is_not_done_keeps_a_new_cycle_from_starting(house):  # noqa: F811
    await started(house, garden({"pump_stop_pump_delay": "1s"}))
    await house.garden.start_full_cycle()
    again = asyncio.create_task(house.garden.start_full_cycle())  # stops the first one before it starts
    await asyncio.sleep(0.01)
    await house.garden.handle_main_command("OFF")
    await again
    await settled()
    assert on(house) == [] and house.garden.is_idle


async def test_two_starts_at_once_leave_one_zone_open(house):  # noqa: F811
    await started(house, garden())
    await asyncio.gather(house.garden.start_single_zone("lawn"), house.garden.start_single_zone("beds"))
    assert len([name for name in on(house) if name.startswith("valve")]) == 1
    await house.garden.handle_main_command("OFF")
    assert on(house) == []


async def test_a_schedule_cancelled_while_its_valve_is_opening(house, monkeypatch):  # noqa: F811
    from datetime import timedelta

    next_run = [1]
    monkeypatch.setattr(
        controller_module, "_next_fire_time", lambda *_: controller_module.utcnow() + timedelta(seconds=next_run[0]))
    entry = {**garden(), "schedule": [{"time": "06:00"}]}
    await started(house, entry)
    house.relay("valve_1").held = asyncio.Event()
    house.garden.start_schedules()
    await until(lambda: "ON" in house.relay("valve_1").calls)
    next_run[0] = 86400
    save = asyncio.create_task(house.save({**entry, "repeat": 1}))
    await asyncio.sleep(0.02)
    release(house)
    await save
    await settled()
    assert on(house) == []


@pytest.mark.parametrize("entry", [garden({"pump_start_valve_delay": "2s"}), garden({"pump_start_pump_delay": "2s"})])
async def test_a_start_that_is_cancelled_or_fails_leaves_nothing_on(house, entry, monkeypatch):  # noqa: F811
    await started(house, entry)
    running = asyncio.create_task(house.garden.start_full_cycle())
    await until(lambda: on(house))
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert on(house) == [] and house.garden.is_idle

    monkeypatch.setattr(house.garden, "_arm_zone_timer", lambda _s: 1 / 0)
    await house.garden.start_full_cycle()
    assert on(house) == [] and house.garden.is_idle


async def test_the_last_zone_is_closed_before_the_cycle_repeats(house):  # noqa: F811
    await started(house, garden(repeat=1))
    await house.garden.start_full_cycle()
    await house.garden._zone_timer_callback(None)
    await house.garden._zone_timer_callback(None)
    assert on(house) == ["valve_1", "pump", "motor"]


async def test_a_repeat_with_no_zone_left_stops_the_pump(house):  # noqa: F811
    await started(house, garden(repeat=1))
    await house.garden.start_full_cycle()
    for zone in ("lawn", "beds"):
        await house.garden.set_zone_enabled(zone, False)
    await house.garden._zone_timer_callback(None)
    assert on(house) == [] and house.garden.is_idle


async def test_a_source_chosen_during_a_cycle_does_not_leave_the_running_one_on(house):  # noqa: F811
    entry = garden()
    entry["water_sources"] = [{"id": "well", "outputs": ["pump"]}, {"id": "city", "outputs": ["motor"]}]
    await started(house, entry)
    await house.garden.start_full_cycle()
    await house.garden.set_water_source("city")
    await house.garden._zone_timer_callback(None)
    assert on(house) == ["valve_2", "pump"]
    await house.garden.handle_main_command("OFF")
    assert on(house) == []


async def test_a_source_output_that_fails_to_turn_off_does_not_keep_the_other_on(house):  # noqa: F811
    await started(house, garden())
    await house.garden.start_full_cycle()

    async def broken(timestamp=None):
        raise OSError("bus")

    house.relay("pump").async_turn_off = broken
    await house.garden.handle_main_command("OFF")
    assert on(house) == ["pump"]


async def test_a_timer_that_fired_just_before_off_does_not_start_the_next_zone(house):  # noqa: F811
    await started(house, garden({"pump_stop_pump_delay": "1s"}))
    await house.garden.start_full_cycle()
    fired = house.garden._zone_timer_callback(None)
    off = asyncio.create_task(house.garden.handle_main_command("OFF"))
    await asyncio.sleep(0.01)
    await fired
    await off
    await settled()
    assert on(house) == [] and house.garden.is_idle


async def test_the_application_stopping_during_a_start(house):  # noqa: F811
    _, running = await in_a_start(house, "valve")
    stop = asyncio.create_task(house.irrigation.stop())
    await asyncio.sleep(0.02)
    release(house)
    await stop
    assert on(house) == []
    await running
    await house.garden.start_full_cycle()  # a command that was on its way
    assert on(house) == []


async def test_what_a_restart_brings_back_on_is_turned_off(house):  # noqa: F811
    await house.start(garden(), YARD)
    for name in ("valve_1", "pump", "valve_3"):
        house.relay(name).state = "ON"
    await Manager._turn_off_leftovers(MagicMock(irrigation=house.irrigation, templates=AsyncMock(failed_at_start={})))
    assert on(house) == []


async def test_a_cycle_that_runs_already_is_no_leftover(house):  # noqa: F811
    await started(house, garden(), YARD)
    await house.garden.start_full_cycle()
    await house.irrigation.turn_off_leftovers()
    assert on(house) == ["valve_1", "pump", "motor"]


async def test_a_cycle_started_while_leftovers_are_turned_off_keeps_its_water(house):  # noqa: F811
    await started(house, garden())
    for name in ("valve_2", "motor", "pump"):
        house.relay(name).state = "ON"
    turn_off, go_on = house.relay("valve_2").async_turn_off, asyncio.Event()

    async def slow(timestamp=None):
        await go_on.wait()
        return await turn_off()

    house.relay("valve_2").async_turn_off = slow
    leftovers = asyncio.create_task(house.irrigation.turn_off_leftovers())
    await asyncio.sleep(0)
    await house.garden.start_full_cycle()
    go_on.set()
    await leftovers
    assert on(house) == ["valve_1", "pump", "motor"]


@pytest.mark.parametrize("command", ["OFF", "PAUSE"])
async def test_a_stop_that_is_cancelled_is_carried_out(house, command):  # noqa: F811
    await started(house, garden({"pump_stop_pump_delay": "1s", "output_stop_delay": "1s"}))
    await house.garden.start_full_cycle()
    stop = asyncio.create_task(house.garden.handle_main_command(command))
    await until(lambda: on(house) == ["pump", "motor"])
    stop.cancel()
    await settled()
    assert on(house) == []


async def test_the_water_stops_before_can_does(house):  # noqa: F811
    await started(house, garden())
    await house.garden.start_full_cycle()
    at_can_stop = []
    await Manager.stop(MagicMock(
        irrigation=house.irrigation, templates=AsyncMock(), _pending_delayed_actions={},
        canopen=AsyncMock(stop=AsyncMock(side_effect=lambda: at_can_stop.append(on(house)))), remote_devices=AsyncMock()))
    assert at_can_stop == [[]]


async def test_removing_an_idle_controller_closes_what_a_restart_left_on_but_not_what_another_uses(house):  # noqa: F811
    await started(house, garden(), YARD)
    await house.irrigation.controllers["yard"].start_full_cycle()
    house.relay("valve_1").state = house.relay("motor").state = "ON"
    await house.save(YARD)
    assert on(house) == ["valve_3", "pump"]


async def test_an_entry_that_cannot_be_compared_costs_no_other(house, monkeypatch):  # noqa: F811
    await house.start(garden(), YARD)
    yard, compare = house.irrigation.controllers["yard"], house.irrigation._runs_as
    monkeypatch.setattr(house.irrigation, "_runs_as", lambda i, cfg: 1 / 0 if i == "garden" else compare(i, cfg))
    assert await house.reload() == {}
    assert house.irrigation.controllers["yard"] is yard


def a_manager(monkeypatch, states: dict | None = None, **config) -> Manager:
    """The real manager with every subsystem a stand-in."""
    import inspect

    from boneio.core.manager import manager as manager_module

    for name, value in list(vars(manager_module).items()):
        if (
            inspect.isclass(value) and value.__module__.startswith("boneio")
            and value is not Manager and not issubclass(value, BaseException)
        ):
            monkeypatch.setattr(manager_module, name, MagicMock(name=name))
    monkeypatch.setattr(Manager, "register_remote_outputs", lambda self: None)
    for owner in (manager_module.IrrigationManager, manager_module.TemplateManager):
        owner.return_value.turn_off_leftovers = AsyncMock()
    return Manager(
        message_bus=MagicMock(), event_bus=MagicMock(), state_manager=MagicMock(state=states or {}),
        config_helper=MagicMock(), config_file_path="/nonexistent/config.yaml", **config)


async def test_the_application_looks_for_leftovers_as_it_starts(monkeypatch):
    """Only that the manager asks, and does not wait for the broker."""
    manager = a_manager(monkeypatch, irrigation=[garden()])
    await asyncio.gather(*manager.get_tasks().values())
    manager.irrigation.turn_off_leftovers.assert_awaited_once()

"""``min_duration`` and ``max_duration`` limit an action by how long a button is held, and never switch one off.

The input, its click detector, the input manager, the event bus and the action
runner are real; what an action sends is counted.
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

SEQUENCES = ("double_then_long", "single_then_long")
HELD = ("long", *SEQUENCES)
OTHERS = ("single", "double", "triple", "double_then_single", "pressed", "released")


def _run(name: str, **more) -> dict:
    return {"action": "mqtt", "topic": "run", "action_mqtt_msg": name, **more}


@pytest.fixture
async def button():
    """``button({click: [actions]})``: an input with them; ``button.ran`` has what the actions sent."""
    manager = Manager.__new__(Manager)
    manager._pending_delayed_actions = {}
    manager.sun, manager.templates, manager._config_helper = None, MagicMock(), MagicMock()
    manager._config_helper.topic_prefix = "boneio/here"
    manager._event_bus = EventBus(asyncio.get_running_loop())
    ran: list[str] = []
    manager.send_message = lambda topic, payload, retain=False: ran.append(payload) if topic == "run" else None
    manager.inputs = InputManager(manager, [], [])
    await manager._event_bus.start()

    def make(actions: dict) -> SimpleNamespace:
        remote = MqttBinarySensorInput(
            id="btn", name="Btn", topic="t", device_id="d", sensor_id="s", event_bus=manager._event_bus, mode="event",
            actions=manager.parse_actions("btn", actions), double_click_duration=60, long_press_duration=100)
        manager.inputs._inputs["btn"] = remote

        async def hold(click: str, *durations: float | None, press: int | None = None, start: float = 0.0) -> None:
            for duration in durations:
                began = None if duration is None or press is not None else start
                remote.press_callback(click_type=click, duration=duration, began=began, press=press)
            await asyncio.sleep(0.02)

        return SimpleNamespace(hold=hold, remote=remote, ran=ran, manager=manager)

    yield make
    await manager._event_bus.stop()


@pytest.mark.parametrize("click", HELD)
async def test_the_limits_hold_where_the_hold_is_reported(button, click):
    b = button({click: [_run("any"), _run("late", min_duration=1000), _run("short", max_duration=500),
                        _run("middle", min_duration=600, max_duration=900), _run("over", max_duration=300)]})
    await b.hold(click, 0.4)
    assert b.ran == ["any", "short"]
    await b.hold("long", 0.6, 0.8)                        # the hold goes on as a long press
    assert b.ran == ["any", "short", "middle"]
    await b.hold("long", 1.0, 1.2, 1.4)
    assert b.ran == ["any", "short", "middle", "late"]


@pytest.mark.parametrize("click", [*HELD, *OTHERS])
async def test_no_limit_applies_where_no_hold_is_reported(button, click):
    b = button({click: [_run("a", min_duration=1000), _run("b", max_duration=100), _run("c", min_duration=5, max_duration=6)]})
    await b.hold(click, None)
    assert b.ran == ["a", "b", "c"]


@pytest.mark.parametrize("click", OTHERS)
async def test_no_limit_applies_to_a_click_that_is_no_hold(button, click):
    b = button({click: [_run("a", min_duration=1000), _run("b", max_duration=100)]})
    await b.hold(click, 0.4)
    assert b.ran == ["a", "b"]


@pytest.mark.parametrize("click", HELD)
async def test_a_limit_of_zero_is_none(button, click):
    b = button({click: [_run("a", max_duration=0), _run("b", min_duration=0, max_duration=0)]})
    await b.hold(click, 0.4)
    assert b.ran == ["a", "b"]


async def test_a_hold_without_its_time_runs_a_limited_action_once(button):
    """As a slave boneIO Black reports it over CAN: with the number of the press."""
    b = button({"long": [_run("late", min_duration=1000)]})
    await b.hold("long", None, None, None, press=7)
    assert b.ran == ["late"]
    await b.hold("long", None, press=8)
    assert b.ran == ["late", "late"]


@pytest.mark.parametrize("then", ["another press", "another click"])
async def test_what_waits_after_a_sequence_goes_with_its_hold(button, then):
    b = button({"double_then_long": [_run("late", min_duration=1000)]})
    await b.hold("double_then_long", 0.4)
    if then == "another click":
        await b.hold("single", None)
        await b.hold("long", 1.2)
    else:
        await b.hold("long", 0.4, 1.2, start=3.0)
    assert b.ran == []


async def test_a_sequence_told_by_another_controller_goes_on_by_its_time(button):
    """Its long presses after the sequence carry another number."""
    b = button({"single_then_long": [_run("late", min_duration=600)]})
    await b.hold("single_then_long", 0.4, press=3)
    await asyncio.sleep(0.3)
    await b.hold("long", 0.7, press=4)
    assert b.ran == ["late"]
    await b.hold("single_then_long", 0.4, press=5)
    await asyncio.sleep(0.9)
    await b.hold("long", 0.7, press=6)                    # let go and held again
    assert b.ran == ["late"]


async def test_a_late_report_of_the_hold_loses_nothing_that_waits(button):
    b = button({"single_then_long": [_run("late", min_duration=1000)]})
    await b.hold("single_then_long", 0.4, press=3)
    await b.hold("long", 0.6, press=4)                    # on time: it is the hold of the sequence
    await asyncio.sleep(1.1)                              # the network stands still
    await b.hold("long", 0.8, press=4)
    assert b.ran == []
    await b.hold("long", 1.0, press=4)
    assert b.ran == ["late"]

    # The first report late, the next ones not.
    await b.hold("single_then_long", 0.4, press=5)
    await asyncio.sleep(0.9)
    await b.hold("long", 0.6, press=6)
    assert b.ran == ["late"]
    await b.hold("long", 1.3, press=6)
    assert b.ran == ["late", "late"]


async def test_another_hold_after_that_of_a_sequence_runs_nothing_of_it(button):
    b = button({"single_then_long": [_run("late", min_duration=1000)]})
    await b.hold("single_then_long", 0.4, press=3)
    await b.hold("long", 0.6, press=4)
    await asyncio.sleep(0.8)
    await b.hold("long", 0.5, press=5)
    await asyncio.sleep(0.6)
    await b.hold("long", 1.1, press=5)
    assert b.ran == []


async def test_a_sequence_detected_here_waits_for_its_hold(button):
    b = button({"single_then_long": [_run("now"), _run("late", min_duration=350)], "long": [_run("plain", min_duration=350)]})

    async def tell(state: str, wait: float) -> None:
        await b.remote.on_mqtt_message("t", state)
        await asyncio.sleep(wait)

    await tell("pressed", 0.02)
    await tell("released", 0.1)
    await tell("pressed", 0.2)
    assert b.ran == ["now"]
    await asyncio.sleep(0.45)
    await tell("released", 0.05)
    assert b.ran.count("late") == 1 and b.ran[0] == "now"


async def test_the_time_of_a_sequence_is_taken_from_the_topic(button):
    b = button({"double_then_long": [_run("now"), _run("late", min_duration=1000)]})
    await b.remote.on_mqtt_message("t", json.dumps({"event_type": "double_then_long", "duration": 0.4}))
    await asyncio.sleep(0.02)
    assert b.ran == ["now"]


async def test_a_schedule_and_a_flag_know_no_hold(button):
    b = button({})
    actions = b.manager.parse_actions("x", {"fire": [_run("a", min_duration=1000, max_duration=1)]})["fire"]
    await b.manager.execute_actions(actions)
    await b.manager.execute_actions(actions, input_id="virtual_switch:x")
    assert b.ran == ["a", "a"]

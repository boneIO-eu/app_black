"""Inputs of another boneIO Black, from its button to this controller's actions.

The neighbour is the real application on the loopback (see
``test_boneio_api_device``) with a real ``InputManager`` over its bus, so its
events carry what a controller's carry. Here the registrar, ``InputManager``,
event bus, action parser and runner are real; what an action sends is counted.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from boneio.components.input import GpioEventButton
from boneio.components.input.detectors import MultiClickDetector
from boneio.components.input.remote.base import RemoteInputBase
from boneio.components.input.remote.boneio_api import BoneioApiInput
from boneio.const import INPUT
from boneio.core import cause
from boneio.core.events import EventBus
from boneio.core.manager.inputs import InputManager
from boneio.core.manager.remote_input_registrar import RemoteInputRegistrar
from boneio.core.manager.templates import TemplateManager
from boneio.core.manager.usage_history import UsageHistory
from boneio.core.remote import boneio_api
from boneio.core.remote.boneio_api import LinkState
from boneio.core.remote.mqtt import MQTTRemoteDevice
from boneio.integration.homeassistant import ha_binary_sensor_availabilty_message
from boneio.models import events as panel_events
from boneio.models.control import InputEvent, InputState
from boneio.webui.routes import learn, mcp
from boneio.webui.routes import native_api as route
from tests.unit.core.remote.test_boneio_api_device import (  # noqa: F401
    P,
    bus,
    ca_pem,
    clocks,
    held,
    helper,
    native_client,
    peer,
    quick,
    relay,
    renewing,
    serving,
    until,
)
from tests.unit.core.test_remote_output_boneio_api import _break, _controller, _device, _entry
from tests.unit.native_api.test_causes import Button, _inputs, _manager

RUN = "run"


def _run(name: str, **more) -> dict:
    return {"action": "mqtt", "topic": RUN, "action_mqtt_msg": name, **more}


def _input(input_id: str = "in1", mode: str = "event", **more) -> dict:
    return {"id": "door", "name": "Door", "remote_source": "boneio_api", "device_id": "cellar",
            "input_id": input_id, "mode": mode, **more}


@pytest.fixture
async def here(peer):  # noqa: F811
    """``await here(config, port)``: this controller, started; ``ran`` has what its actions sent, in order."""
    made = []

    async def start(inputs: list[dict], port: int, **more):
        config = {"remote_devices": [_device(port)], "remote_outputs": [], "remote_inputs": inputs, **more}
        manager = _controller(config, peer.store)
        manager._reload_reasons = {}
        manager._config_helper.native_api_enabled = False
        manager._config_helper.topic_prefix = "boneio/blk_here"
        manager.virtual_switches = MagicMock()
        manager.templates = MagicMock()
        manager._event_bus = EventBus(asyncio.get_running_loop())
        manager.inputs = InputManager(manager, [], [])
        await manager._event_bus.start()
        made.append(manager)
        sent = []
        manager.send_message = lambda topic, payload, retain=False: sent.append((topic, payload))
        manager.sent = sent
        await manager.remote_devices.initialize()
        await manager.register_remote_inputs(early_ids=set(), remaining=False)
        return SimpleNamespace(manager=manager, config=config, sent=sent,
                               device=manager.remote_devices.get_device("cellar"),
                               ran=lambda: [payload for topic, payload in sent if topic == RUN],
                               told=lambda: [payload for topic, payload in sent if topic.endswith("/input/door")],
                               door=lambda: manager.inputs.get_input("door"))

    yield start
    for manager in made:
        await manager.remote_devices.stop_all_connections()
        for key in list(manager._pending_delayed_actions):
            manager.cancel_delayed_actions(key)
        await manager._event_bus.stop()


@pytest.fixture
def button(peer):  # noqa: F811
    """``await button("single")``: a press of the neighbour's in1, told as its own input manager tells it."""
    there = Button({})
    there.long_press_mqtt_mode = "periodic"
    there.should_publish_sequence_to_mqtt = lambda kind: True
    inputs = _inputs(_manager(peer.bus, MagicMock()), there)

    async def press(click: str | None, duration: float | None = None, publish_only: bool = False):
        state = InputState(name="Hall button", state=click or "long", type=INPUT, pin="P8_30", timestamp=0.0,
                           boneio_input="in1")
        await inputs.handle_input_event(InputEvent(entity_id="in1", click_type=click, duration=duration, state=state,
                                                   publish_only=publish_only))

    press.input = there
    return press


def _switch(peer, state: str) -> None:  # noqa: F811
    """The neighbour's in2, a binary sensor."""
    peer.publish(f"{P}/input/in2", state, retain=True)


def _up(controller):
    return until(lambda: controller.device.link is LinkState.CONNECTED)


async def _quiet(seconds: float = 0.08) -> None:
    await asyncio.sleep(seconds)


# ── presses the neighbour detected ───────────────────────────────────────


async def test_each_press_runs_its_own_actions_once(peer, here, button):  # noqa: F811
    clicks = ["single", "double", "triple", "long", "double_then_long", "single_then_long", "double_then_single"]
    async with serving(peer.app) as port:
        # Triple click and inversion are the neighbour's business: its press is a press.
        b = await here([_input(actions={click: [_run(click)] for click in clicks}, inverted=True)], port)
        await _up(b)
        assert b.ran() == []
        for click in ("single", "double", "long"):
            await button(click, 0.4 if click == "long" else None)
        await until(lambda: len(b.ran()) == 3)
        # What this entity of the neighbour does not announce, straight at the input.
        for click in ("triple", "double_then_long", "single_then_long", "double_then_single"):
            b.door().on_event(click, None, 1)
        await until(lambda: len(b.ran()) == 7)
        await _quiet()
        assert b.ran() == ["single", "double", "long", "triple", "double_then_long", "single_then_long",
                           "double_then_single"]
        assert json.loads(b.told()[2]) == {"event_type": "long", "duration": 0.4}


async def test_a_press_without_actions_or_unknown_does_nothing(peer, here, button, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG, "boneio.components.input.remote.boneio_api")
    async with serving(peer.app) as port:
        b = await here([_input(actions={"double": [_run("double")]})], port)
        await _up(b)
        await button("single")
        b.door().on_event("quadruple", None, 7)
        await _quiet()
        assert b.ran() == [] and len(b.told()) == 1
        assert "quadruple" in caplog.text
        assert not [r for r in caplog.records if r.levelno > logging.INFO and r.name.endswith(".boneio_api")]


async def test_a_press_told_to_a_binary_sensor_entry_is_warned_of_once(peer, here, button, caplog):  # noqa: F811
    async with serving(peer.app) as port:
        b = await here([_input(mode="binary_sensor", actions={"pressed": [_run("on")]})], port)
        await _up(b)
        await button("single")
        await button("single")
        await _quiet()
        assert b.ran() == []
        warned = [r.getMessage() for r in caplog.records if "mode: event" in r.getMessage()]
        assert len(warned) == 1 and "Door" in warned[0]


# ── presses told late ────────────────────────────────────────────────────


async def test_a_press_told_long_after_it_was_made_runs_nothing(peer, here, button, clocks, caplog):  # noqa: F811
    actions = {click: [_run(click)] for click in ("single", "double")}
    async with serving(peer.app) as port, relay(port) as link:
        b = await here([_input(actions=actions)], link.port)
        await _up(b)
        link.flowing.clear()
        await button("single")
        clocks.go_on(5)
        link.flowing.set()
        await button("double")
        await until(lambda: "double" in b.ran())
        assert b.ran() == ["double"]


async def test_a_late_press_is_warned_of_once_with_its_input_and_age(peer, here, button, clocks, caplog):  # noqa: F811
    async with serving(peer.app) as port, relay(port) as link:
        b = await here([_input(actions={"long": [_run("gate")], "single": [_run("light")]})], link.port)
        await _up(b)
        link.flowing.clear()
        await _hold(button, 0.4, 0.6, 0.8)
        clocks.go_on(5)
        link.flowing.set()
        await button("single")
        await until(b.ran)
        (warned,) = [r.getMessage() for r in caplog.records if "late" in r.getMessage() and r.levelno == logging.WARNING]
        assert "'long'" in warned and "'in1'" in warned and "Cellar" in warned and "5.0 s" in warned


async def test_a_hold_whose_beginning_was_late_runs_nothing_to_its_end(peer, here, button, clocks):  # noqa: F811
    """Its later reports come in time, through a reload and a new connection too; the next hold runs."""
    actions = {"long": [_run("gate"), _run("much later", min_duration=6000)]}
    async with serving(peer.app) as port, relay(port) as link:
        b = await here([_input(actions=actions)], link.port)
        await _up(b)
        link.flowing.clear()
        await _hold(button, 0.4, 0.6)
        clocks.go_on(5)
        link.flowing.set()
        await _hold(button, 5.4)
        await b.manager._reload_remote_inputs()
        await _hold(button, 5.6)
        await _quiet()
        _break(peer)
        await until(lambda: b.device.link is not LinkState.CONNECTED)
        await _up(b)
        await _hold(button, 7.0)
        await _quiet()
        assert b.ran() == [] and b.told() == []
        await _hold(button, 0.4)
        await until(lambda: b.ran() == ["gate"])


async def test_a_hold_that_began_in_time_goes_on_after_a_stall(peer, here, button, clocks):  # noqa: F811
    actions = {"long": [_run("gate"), _run("much later", min_duration=6000)]}
    async with serving(peer.app) as port, relay(port) as link:
        b = await here([_input(actions=actions)], link.port)
        await _up(b)
        await _hold(button, 0.4)
        await until(lambda: b.ran() == ["gate"])
        link.flowing.clear()
        await _hold(button, 0.6, 0.8)
        clocks.go_on(5)
        link.flowing.set()
        await _hold(button, 5.8, 6.0)
        await until(lambda: len(b.ran()) == 2)
        await _quiet()
        assert b.ran() == ["gate", "much later"]
        assert len(b.told()) == 1                         # one hold, for who listens too


async def test_a_number_dropped_long_ago_is_another_press(peer, here, button, clocks, monkeypatch):  # noqa: F811
    """The neighbour restarted since, and counts from 1 again."""
    async with serving(peer.app) as port, relay(port) as link:
        b = await here([_input(actions={"single": [_run("light")]})], link.port)
        await _up(b)
        for late in (True, False):
            monkeypatch.setattr(cause, "_sequence", itertools.count(1))
            link.flowing.clear()
            await button("single")
            clocks.go_on(5 if late else 0)
            link.flowing.set()
            await _quiet()
            assert b.ran() == ([] if late else ["light"])
            monkeypatch.setattr(boneio_api, "HOLD_SECONDS", 0.05)


# ── what follows an input's state, told late ─────────────────────────────


def _follow(b, wiring="normally_open") -> SimpleNamespace:
    """An alarm, armed, with the door in its zone, and a gate whose closed contact the door is."""
    b.manager._state_manager = MagicMock()
    b.manager._state_manager.get.side_effect = lambda *_, default_value=None, **__: default_value
    b.manager.outputs.get_output("siren").async_turn_on = siren = AsyncMock()
    b.manager.templates = templates = TemplateManager(b.manager, [
        {"platform": "alarm_control_panel", "id": "alarm", "arming_time": 0, "outputs": [{"id": "siren"}], "zones": [
            {"name": "hall", "inputs": [{"id": "door", "type": wiring, "source": "remote"}]}]},
        {"platform": "gate_cover", "id": "gate", "pulse_output": "siren", "closed_sensor": "door"},
    ])
    (alarm,), (gate,) = templates.alarm_manager.items, templates.gate_manager.items
    alarm._state = "armed_away"
    return SimpleNamespace(alarm=alarm, gate=gate, siren=siren)


async def _late(peer, link, clocks, tell):  # noqa: F811
    link.flowing.clear()
    await tell()
    await _quiet(0.02)
    clocks.go_on(3)
    link.flowing.set()


@pytest.mark.parametrize("inverted", [False, True])
async def test_a_change_told_late_reaches_the_alarm_and_the_gate(peer, here, clocks, inverted):  # noqa: F811
    actions = {"pressed": [_run("on")], "released": [_run("off")]}
    down, up = ("released", "pressed") if inverted else ("pressed", "released")
    _switch(peer, up)
    async with serving(peer.app) as port, relay(port) as link:
        b = await here([_input("in2", "binary_sensor", actions=actions, inverted=inverted)], link.port,
                       remote_outputs=[_entry("siren", "out1")])
        await until(lambda: b.told() == ["released"])
        house = _follow(b)
        house.gate._state = "open"

        async def tell(state):
            _switch(peer, state)

        await _late(peer, link, clocks, lambda: tell(down))
        await until(lambda: house.alarm.state == "triggered")
        await until(lambda: house.siren.await_count == 1)
        assert house.gate.state == "closed" and b.told() == ["released", "pressed"]
        await _late(peer, link, clocks, lambda: tell(up))
        await until(lambda: house.gate.state == "open")
        assert b.told() == ["released", "pressed", "released"] and b.ran() == []


async def test_a_change_learnt_from_a_snapshot_reaches_neither(peer, here, monkeypatch):  # noqa: F811
    async with serving(peer.app) as port:
        b = await here([_input("in2", "binary_sensor")], port, remote_outputs=[_entry("siren", "out1")])
        await until(lambda: b.told() == ["released"])
        house = _follow(b)
        house.gate._state = "open"
        limit = route.MAX_CLIENTS
        monkeypatch.setattr(route, "MAX_CLIENTS", 0)
        _break(peer)
        await until(lambda: b.device.link is not LinkState.CONNECTED)
        _switch(peer, "pressed")
        monkeypatch.setattr(route, "MAX_CLIENTS", limit)
        await until(lambda: b.told() == ["released", "pressed"])
        await _quiet()
        assert (house.alarm.state, house.gate.state) == ("armed_away", "open")


async def test_a_press_told_late_is_heard_by_the_alarm_alone(
        peer, here, button, clocks, tmp_path, monkeypatch):  # noqa: F811
    actions = {"long": [_run("gate")], "single": [_run("light")]}
    async with serving(peer.app) as port, relay(port) as link:
        b = await here([_input(actions=actions)], link.port, remote_outputs=[_entry("siren", "out1")])
        await _up(b)
        house = _follow(b)
        history = UsageHistory(b.manager, tmp_path / "usage.json")
        history.enabled = True
        b.manager._event_bus.add_event_listener("input", "", "usage", history._on_event)
        monkeypatch.setattr(learn, "_manager", lambda: b.manager)
        learn._recent.clear()
        b.manager._event_bus.add_event_listener("input", "", "learn", learn._record)
        await _late(peer, link, clocks, lambda: _hold(button, 0.4, 0.6))
        await until(lambda: house.alarm.state == "triggered")
        house.alarm._state = "armed_away"                 # armed again while it is still held: as any hold, it is heard
        await _hold(button, 3.6)
        await until(lambda: house.alarm.state == "triggered")
        assert b.ran() == b.told() == [] and not history._data and not learn._presses(0)
        await button("single")
        await until(lambda: b.ran() == ["light"])
        assert house.alarm.state == "triggered" and history._data and len(learn._presses(0)) == 1


async def test_an_agent_waiting_for_a_press_learns_of_the_neighbours_button(peer, here, button, monkeypatch):  # noqa: F811
    async with serving(peer.app) as port:
        b = await here([_input()], port)
        await _up(b)
        monkeypatch.setattr(learn, "_manager", lambda: b.manager)
        monkeypatch.setattr(learn, "SETTLE_SECONDS", 0.05)
        learn._recent.clear()
        request = SimpleNamespace(state=SimpleNamespace(api_key=SimpleNamespace(id="k")))
        wait = asyncio.create_task(mcp._wait_for_press(request, {"timeout": 5}))
        await until(lambda: learn._waiters)
        await button("double")
        told = await wait
        assert told["pressed"] is True
        [door] = told["inputs"]
        assert (door["id"], door["name"], door["section"], door["clicks"]) == ("door", "Door", "remote_inputs", ["double"])


@pytest.mark.parametrize("told_late", ["press", "release"])
async def test_a_click_that_cannot_be_told_any_more_is_heard_by_the_alarm(peer, here, clocks, told_late):  # noqa: F811
    async with serving(peer.app) as port, relay(port) as link:
        b = await here([_input("in2", long_press_duration=5000, actions=DETECTED)], link.port,
                       remote_outputs=[_entry("siren", "out1")])
        await _up(b)
        house = _follow(b)

        async def tell(state):
            _switch(peer, state)

        if told_late == "release":
            _switch(peer, "pressed")
            await until(lambda: b.door()._detector._state.long_press_timer)
            assert house.alarm.state == "armed_away"
        await _late(peer, link, clocks, lambda: tell("released" if told_late == "release" else "pressed"))
        await until(lambda: house.alarm.state == "triggered")
        await _quiet(0.3)
        assert b.ran() == b.told() == []


async def test_a_hold_the_alarm_heard_is_not_heard_again_when_its_release_is_late(peer, here, clocks):  # noqa: F811
    async with serving(peer.app) as port, relay(port) as link:
        b = await here([_input("in2", long_press_duration=60, actions=DETECTED)], link.port,
                       remote_outputs=[_entry("siren", "out1")])
        await _up(b)
        house = _follow(b)
        _switch(peer, "pressed")
        await until(lambda: house.alarm.state == "triggered")

        async def release():
            _switch(peer, "released")

        await _late(peer, link, clocks, release)
        await until(lambda: b.door()._detector._state.long_hold_periodic_timer is None)
        house.alarm._state = "armed_away"
        await _quiet()
        assert house.alarm.state == "armed_away"


async def test_a_muted_input_told_late_is_shown_and_reaches_nothing(peer, here, clocks):  # noqa: F811
    async with serving(peer.app) as port, relay(port) as link:
        b = await here([_input("in2", "binary_sensor")], link.port, remote_outputs=[_entry("siren", "out1")])
        await until(lambda: b.told() == ["released"])
        house = _follow(b)
        b.manager.inputs.mute("door", 30)

        async def press():
            _switch(peer, "pressed")

        await _late(peer, link, clocks, press)
        await until(lambda: b.told() == ["released", "pressed"])
        await _quiet()
        assert house.alarm.state == "armed_away"


# ── a hold ───────────────────────────────────────────────────────────────


async def _hold(button, *durations):
    for duration in durations:
        await button("long", duration)


async def test_a_periodic_hold_runs_a_plain_action_once_and_each_threshold_once(peer, here, button):  # noqa: F811
    actions = {"long": [_run("gate"), _run("late", min_duration=1000)]}
    async with serving(peer.app) as port:
        b = await here([_input(actions=actions)], port)
        await _up(b)
        await _hold(button, 0.4, 0.6, 0.8, 1.0, 1.2, 1.2001)
        await until(lambda: "late" in b.ran())
        await _quiet()
        assert b.ran() == ["gate", "late"]
        await _hold(button, 0.4, 0.6)
        await until(lambda: len(b.ran()) == 3)
        await _quiet()
        assert b.ran() == ["gate", "late", "gate"]


async def test_two_holds_are_two_whatever_their_durations(peer, here, button):  # noqa: F811
    """A neighbour that tells each hold once tells nearly the same duration each time."""
    button.input.long_press_mqtt_mode = "single"
    async with serving(peer.app) as port:
        b = await here([_input(actions={"long": [_run("gate")]})], port)
        await _up(b)
        for duration in (0.4, 0.401, 0.401, 0.402):
            await _hold(button, duration, duration + 0.2)
        await until(lambda: len(b.ran()) == 4)
        await _quiet()
        assert b.ran() == ["gate"] * 4
        assert [json.loads(told)["duration"] for told in b.told()] == [0.4, 0.401, 0.401, 0.402]


async def test_two_holds_without_a_number_are_told_apart_by_their_duration(peer, here):  # noqa: F811
    async with serving(peer.app) as port:
        b = await here([_input(actions={"long": [_run("gate")]})], port)
        await _up(b)
        for duration in (0.4, 0.6, 0.8, 0.4, 0.6):
            peer.publish(f"{P}/input/in1", {"event_type": "long", "duration": duration})
        await until(lambda: len(b.ran()) == 2)
        await _quiet()
        assert b.ran() == ["gate", "gate"]


async def test_holding_dims_and_letting_go_ends_it(peer, here, button):  # noqa: F811
    """Every step is driven by one report, so with the reports the dimming ends."""
    dim = {"action": "output", "boneio_output": "strip", "action_output": "BRIGHTNESS_UP", "brightness_step": 10,
           "repeat": True, "repeat_interval": 200}
    async with serving(peer.app) as port:
        b = await here([_input(actions={"long": [dim]})], port, remote_outputs=[_entry("strip", "out3", "light")])
        await until(lambda: b.manager.outputs.get_output("strip").available)
        await _hold(button, 0.4, 0.6, 0.8, 1.0)
        await until(lambda: len(peer.commands) == 4)
        await asyncio.sleep(0.5)
        assert len(peer.commands) == 4
        levels = [int(payload) // 257 for _, payload in peer.commands]
        assert levels == sorted(set(levels))
        await _hold(button, 0.4)
        await until(lambda: len(peer.commands) == 5)


async def test_a_hold_is_one_through_a_reload_a_lost_link_and_a_state_sync(peer, here, button):  # noqa: F811
    async with serving(peer.app) as port:
        b = await here([_input(actions={"long": [_run("gate")]})], port)
        await _up(b)
        await _hold(button, 0.4, 0.6)
        await until(lambda: len(b.told()) == 1 and b.ran())
        await b.manager._reload_remote_inputs()
        await _hold(button, 0.8)
        await button(None)                                # the neighbour reloads its inputs
        await _hold(button, 1.0)
        await _quiet()
        _break(peer)
        await until(lambda: b.device.link is not LinkState.CONNECTED)
        await _up(b)
        await _hold(button, 1.2)
        await b.manager._reload_remote_devices()
        await _hold(button, 1.4)
        await _quiet()
        assert b.ran() == ["gate"]
        await _hold(button, 0.4)
        await until(lambda: len(b.ran()) == 2)


@pytest.mark.parametrize(("later", "runs"), [(45, 1), (61, 2)])
async def test_a_number_heard_again_is_the_same_hold_only_while_one_can_last(peer, here, later, runs):  # noqa: F811
    """A stalled report is of the old hold; after a minute the neighbour has restarted and counts anew."""
    async with serving(peer.app) as port:
        b = await here([_input(actions={"long": [_run("gate")]})], port)
        for made in (0, later):
            state = InputState(name="Door", state="long", type=INPUT, pin="x", timestamp=0.0, boneio_input="")
            await b.manager.inputs.handle_input_event(InputEvent(
                entity_id="door", click_type="long", duration=0.4, state=state, press=7, made=1000.0 + made))
        assert b.ran() == ["gate"] * runs


async def test_the_first_hold_after_the_neighbour_restarted_runs(peer, here, button, monkeypatch):  # noqa: F811
    """It counts its presses from 1 again; one that is still starting has restarted since it was ready."""
    async with serving(peer.app) as port:
        b = await here([_input(actions={"long": [_run("gate")]})], port)
        await _up(b)
        for restarts in range(1, 4):
            monkeypatch.setattr(cause, "_sequence", itertools.count(1))
            await _hold(button, 0.4)
            await until(lambda restarts=restarts: len(b.ran()) == restarts)
            peer.bus.native.ready = False
            _break(peer)
            await until(lambda: b.device.link is not LinkState.CONNECTED)
            await _up(b)
            peer.bus.native.mark_ready()
        # The same run of the neighbour, another device object here: the numbers go on.
        await _hold(button, 0.4)
        await until(lambda: len(b.ran()) == 4)
        b.config["remote_devices"] = [_device(port) | {
            "boneio_api": {"host": "localhost", "port": port, "serial": b.device._serial}}]
        await b.manager._reload_remote_devices()
        await until(lambda: b.manager.remote_devices.get_device("cellar").link is LinkState.CONNECTED)
        await _hold(button, 0.8)
        await _quiet()
        assert len(b.ran()) == 4


async def test_a_local_hold_after_a_reload_that_made_it_longer_is_a_new_one(peer, here):  # noqa: F811
    events = EventBus(asyncio.get_running_loop())
    with patch("boneio.components.input.event.get_gpio_manager"):
        local = GpioEventButton(pin="P8_34", name="Hall button", id="in1", input_type=INPUT, event_bus=events,
                                bounce_time="1ms", long_press_duration=60, actions={
                                    "long": [{"action": "mqtt", "action_topic": "x", "action_mqtt_msg": "late",
                                              "delay": 5, "delay_cancel_on": ["long"]}]})
    there = _manager(peer.bus, MagicMock())
    cancelled = []
    there.cancel_delayed_actions = lambda key: cancelled.append(key)
    inputs = _inputs(there, local)
    causes = []
    handle = inputs._handle_input_event

    async def handled(event, **kw):
        causes.append(cause.current()["seq"]) if event.click_type else None
        await handle(event, **kw)

    inputs._handle_input_event = handled
    events.add_event_listener("input", "", "input_manager", inputs.handle_input_event)
    await events.start()
    try:
        async with serving(peer.app) as port:
            b = await here([_input(actions={"long": [_run("gate")]})], port)
            await _up(b)
            local._detector.handle_raw_state(True)
            await until(b.ran)
            local.update_timings(long_press_duration=300)
            inputs._broadcast_all_input_states()
            await _quiet(0.02)
            local._detector.handle_raw_state(False)
            await _quiet()
            assert len(set(causes)) == 1 and cancelled == []
            local._detector.handle_raw_state(True)
            await until(lambda: len(b.ran()) == 2)
            local._detector.handle_raw_state(False)
            await _quiet()
            assert len(set(causes)) == 2 and cancelled == ["in1"] and len(b.ran()) == 2
    finally:
        for task in there._pending_delayed_actions.get("in1", []):
            task.cancel()
        await events.stop()


async def test_a_delayed_action_of_a_hold_is_scheduled_once(peer, here, button):  # noqa: F811
    async with serving(peer.app) as port:
        b = await here([_input(actions={"long": [_run("gate", delay=0.05)]})], port)
        await _up(b)
        await _hold(button, 0.4, 0.6, 0.8)
        await until(b.ran)
        await _quiet(0.15)
        assert b.ran() == ["gate"]


# ── states ───────────────────────────────────────────────────────────────


async def test_a_state_seen_changing_runs_actions_and_a_learnt_one_only_shows(peer, here, monkeypatch):  # noqa: F811
    actions = {"pressed": [_run("on")], "released": [_run("off")]}
    _switch(peer, "pressed")
    async with serving(peer.app) as port:
        b = await here([_input("in2", "binary_sensor", actions=actions)], port)
        await until(lambda: b.told() == ["pressed"])
        assert b.ran() == [] and b.door().is_active
        _switch(peer, "released")
        await until(lambda: b.ran() == ["off"])
        limit = route.MAX_CLIENTS
        monkeypatch.setattr(route, "MAX_CLIENTS", 0)
        _break(peer)
        await until(lambda: b.device.link is not LinkState.CONNECTED)
        _switch(peer, "pressed")
        monkeypatch.setattr(route, "MAX_CLIENTS", limit)
        await until(lambda: b.told() == ["pressed", "released", "pressed"])
        await _quiet()
        assert b.ran() == ["off"] and b.door().last_state == "pressed"
        _switch(peer, "released")
        await until(lambda: b.ran() == ["off", "off"])


async def test_inversion_turns_the_state_round(peer, here):  # noqa: F811
    async with serving(peer.app) as port:
        b = await here([_input("in2", "binary_sensor", inverted=True,
                               actions={"pressed": [_run("on")], "released": [_run("off")]})], port)
        await until(lambda: b.told() == ["pressed"])
        _switch(peer, "pressed")
        await until(lambda: b.ran() == ["off"])
        _switch(peer, "released")
        await until(lambda: b.ran() == ["off", "on"])


@pytest.mark.parametrize("inverted", [False, True])
async def test_a_change_told_late_is_shown_and_runs_nothing(peer, here, clocks, inverted, caplog):  # noqa: F811
    caplog.set_level(logging.INFO, "boneio.core.remote.boneio_api")
    actions = {"pressed": [_run("on")], "released": [_run("off")]}
    first, second = ("pressed", "released") if inverted else ("released", "pressed")
    _switch(peer, first)
    async with serving(peer.app) as port, relay(port) as link:
        b = await here([_input("in2", "binary_sensor", actions=actions, inverted=inverted)], link.port)
        await until(lambda: b.told() == ["released"])
        link.flowing.clear()
        _switch(peer, second)
        await _quiet(0.02)                                # sent: a state that waits is replaced by the next
        clocks.go_on(5)
        link.flowing.set()
        await until(lambda: b.told() == ["released", "pressed"])
        assert b.door().is_active
        (said,) = [r.getMessage() for r in caplog.records if "s late" in r.getMessage()]
        assert "'in2'" in said and "Cellar" in said and "5.0 s" in said
        _switch(peer, first)                              # and this one in time
        await until(lambda: b.ran() == ["off"])


HOLD_OPEN = {"pressed": [_run("gate", delay=0.3, delay_cancel_on=["released"])],
             "released": [_run("light off", delay=0.3, delay_cancel_on=["pressed"])]}


async def test_a_press_that_has_to_last_does_not_run_once_the_link_is_lost(peer, here):  # noqa: F811
    async with serving(peer.app) as port:
        b = await here([_input("in2", "binary_sensor", actions=HOLD_OPEN)], port)
        await until(lambda: b.told())
        _switch(peer, "pressed")
        await until(lambda: b.manager._pending_delayed_actions)
        _break(peer)
        await until(lambda: b.device.link is not LinkState.CONNECTED)
        await _up(b)
        await _quiet(0.4)
        assert b.ran() == []


async def test_a_press_that_has_to_last_does_not_run_once_the_connection_is_replaced(peer, here):  # noqa: F811
    async with serving(peer.app) as port:
        b = await here([_input("in2", "binary_sensor", actions=HOLD_OPEN)], port)
        await until(lambda: b.told())
        _switch(peer, "pressed")
        await until(lambda: b.manager._pending_delayed_actions)
        b.config["remote_devices"] = [_device(port) | {
            "boneio_api": {"host": "localhost", "port": port, "serial": b.device._serial}}]
        await b.manager._reload_remote_devices()
        assert b.manager.remote_devices.get_device("cellar") is not b.device
        await _quiet(0.4)
        assert b.ran() == []


async def test_an_action_a_release_scheduled_still_runs_without_the_link(peer, here):  # noqa: F811
    _switch(peer, "pressed")
    async with serving(peer.app) as port:
        b = await here([_input("in2", "binary_sensor", actions=HOLD_OPEN)], port)
        await until(lambda: b.told())
        _switch(peer, "released")
        await until(lambda: b.manager._pending_delayed_actions)
        _break(peer)
        await until(lambda: b.ran() == ["light off"])


@pytest.mark.parametrize("inverted", [False, True])
async def test_a_release_told_late_cancels_what_a_press_that_had_to_last_scheduled(
        peer, here, clocks, inverted):  # noqa: F811
    down, up = ("released", "pressed") if inverted else ("pressed", "released")
    _switch(peer, up)
    actions = {**HOLD_OPEN, "released": [_run("light off")]}
    async with serving(peer.app) as port, relay(port) as link:
        b = await here([_input("in2", "binary_sensor", actions=actions, inverted=inverted)], link.port)
        await until(lambda: b.told() == ["released"])
        _switch(peer, down)
        await until(lambda: b.manager._pending_delayed_actions)
        link.flowing.clear()
        _switch(peer, up)
        await _quiet(0.02)
        clocks.go_on(5)
        link.flowing.set()
        await until(lambda: not b.manager._pending_delayed_actions)
        await _quiet(0.4)
        assert b.ran() == [] and b.told() == ["released", "pressed", "released"]


async def test_a_press_told_late_cancels_what_the_release_before_it_scheduled(peer, here, clocks):  # noqa: F811
    _switch(peer, "pressed")
    async with serving(peer.app) as port, relay(port) as link:
        b = await here([_input("in2", "binary_sensor", actions=HOLD_OPEN)], link.port)
        await until(lambda: b.told() == ["pressed"])
        _switch(peer, "released")
        await until(lambda: b.manager._pending_delayed_actions)

        async def press():
            _switch(peer, "pressed")

        await _late(peer, link, clocks, press)
        await until(lambda: not b.manager._pending_delayed_actions)
        await _quiet(0.4)
        assert b.ran() == [] and b.told() == ["pressed", "released", "pressed"]


async def test_a_late_press_cancels_what_an_earlier_one_scheduled_and_schedules_nothing(
        peer, here, button, clocks):  # noqa: F811
    actions = {"single": [_run("gate", delay=0.3, delay_cancel_on=["double"])], "double": [_run("double")]}
    async with serving(peer.app) as port, relay(port) as link:
        b = await here([_input(actions=actions)], link.port)
        await _up(b)
        await button("single")
        await until(lambda: b.manager._pending_delayed_actions)
        await _late(peer, link, clocks, lambda: button("double"))
        await until(lambda: not b.manager._pending_delayed_actions)
        await _quiet(0.4)
        assert b.ran() == []


async def test_late_reports_of_a_hold_leave_what_it_scheduled(peer, here, button, clocks):  # noqa: F811
    actions = {"long": [_run("gate", delay=0.3, delay_cancel_on=["long"])]}
    async with serving(peer.app) as port, relay(port) as link:
        b = await here([_input(actions=actions)], link.port)
        await _up(b)
        await _hold(button, 0.4)
        await until(lambda: b.manager._pending_delayed_actions)
        await _late(peer, link, clocks, lambda: _hold(button, 0.6, 0.8))
        await _hold(button, 3.6)
        await until(b.ran)
        await _quiet(0.4)
        assert b.ran() == ["gate"]


def test_the_panel_is_not_told_that_an_event_was_late():
    state = InputState(name="Door", state="pressed", type=INPUT, pin="x", timestamp=0.0, boneio_input="")
    told = panel_events.InputEvent.model_validate(
        InputEvent(entity_id="door", state=state, late="pressed"), from_attributes=True).model_dump()
    assert "late" not in told and told["click_type"] is None and told["state"]["state"] == "pressed"


# ── presses detected here, from the neighbour's state ────────────────────

DETECTED = {click: [_run(click)] for click in ("single", "double", "triple", "long")}


async def _detecting(peer, here, port, **more):  # noqa: F811
    repeat = {"long": [_run("long", repeat=True, repeat_interval=100)]}
    b = await here([_input("in2", double_click_duration=60, long_press_duration=150, enable_triple_click=True,
                           actions=DETECTED | repeat, **more)], port)
    await _up(b)
    return b


async def _click(peer, times=1):  # noqa: F811
    for _ in range(times):
        _switch(peer, "pressed")
        await asyncio.sleep(0.025)
        _switch(peer, "released")
        await asyncio.sleep(0.025)


async def test_presses_are_detected_with_the_entry_s_own_settings(peer, here):  # noqa: F811
    async with serving(peer.app) as port:
        b = await _detecting(peer, here, port)
        for times, click in enumerate(("single", "double", "triple"), start=1):
            await _click(peer, times)
            await until(lambda click=click: b.ran()[-1:] == [click])
        _switch(peer, "pressed")
        await until(lambda: b.ran().count("long") == 2)
        _switch(peer, "released")
        await _quiet(0.05)
        count = len(b.ran())
        await asyncio.sleep(0.45)
        assert len(b.ran()) == count
        assert set(b.ran()[3:]) == {"long"}


@pytest.mark.parametrize("held_for", ["short", "long"])
async def test_a_lost_link_ends_a_hold_without_a_press(peer, here, held_for, monkeypatch):  # noqa: F811
    async with serving(peer.app) as port:
        b = await _detecting(peer, here, port)
        _switch(peer, "pressed")
        if held_for == "long":
            await until(lambda: b.ran())
        else:
            await until(lambda: b.door()._detector._state.long_press_timer)
        limit = route.MAX_CLIENTS
        monkeypatch.setattr(route, "MAX_CLIENTS", 0)
        _break(peer)
        await until(lambda: b.device.link is not LinkState.CONNECTED)
        await _quiet(0.02)                                # what was on its way already
        before = b.ran()
        await asyncio.sleep(0.5)
        assert b.ran() == before
        monkeypatch.setattr(route, "MAX_CLIENTS", limit)
        await _up(b)
        _switch(peer, "released")                         # held all the while: neither a press nor its end
        await asyncio.sleep(0.25)
        assert b.ran() == before
        await _click(peer)
        await until(lambda: b.ran() == [*before, "single"])


@pytest.mark.parametrize("inverted", [False, True])
async def test_a_release_told_late_ends_a_hold_without_a_press(peer, here, clocks, inverted):  # noqa: F811
    down, up = ("released", "pressed") if inverted else ("pressed", "released")
    _switch(peer, up)
    async with serving(peer.app) as port, relay(port) as link:
        b = await _detecting(peer, here, link.port, inverted=inverted)
        _switch(peer, down)
        await until(lambda: len(b.ran()) >= 2)            # it repeats
        link.flowing.clear()
        _switch(peer, up)
        await _quiet(0.02)
        clocks.go_on(5)
        link.flowing.set()
        await until(lambda: b.door()._detector._state.long_hold_periodic_timer is None)
        await _quiet(0.02)
        before = b.ran()
        await asyncio.sleep(0.45)
        assert b.ran() == before and set(before) == {"long"}
        # Pressed late and let go in time: neither is a click.
        link.flowing.clear()
        _switch(peer, down)
        await _quiet(0.02)
        clocks.go_on(5)
        link.flowing.set()
        await _quiet(0.3)
        _switch(peer, up)
        await _quiet(0.2)
        assert b.ran() == before


async def test_a_state_that_becomes_unknown_ends_a_hold(peer, here):  # noqa: F811
    async with serving(peer.app) as port:
        b = await _detecting(peer, here, port)
        _switch(peer, "pressed")
        await until(b.ran)
        _switch(peer, "?")
        await _quiet(0.02)
        before = b.ran()
        await asyncio.sleep(0.5)
        assert b.ran() == before and b.device.link is LinkState.CONNECTED
        _switch(peer, "released")
        await _quiet(0.02)
        await _click(peer)
        await until(lambda: b.ran() == [*before, "single"])


async def test_stopping_this_controller_ends_a_hold(peer, here):  # noqa: F811
    async with serving(peer.app) as port:
        b = await _detecting(peer, here, port)
        _switch(peer, "pressed")
        await until(b.ran)
        await b.manager.remote_devices.stop_all_connections()
        await _quiet(0.02)
        before = b.ran()
        await asyncio.sleep(0.5)
        assert b.ran() == before


async def test_a_state_read_during_a_hold_ends_it():
    """Between the two states something was not heard."""
    events = MagicMock()
    door = BoneioApiInput(device_id="cellar", sensor_id="in2", id="door", name="Door", event_bus=events, actions={},
                          mode="event", double_click_duration=20, long_press_duration=30)
    for on in (True, False):
        door.on_state(True, False)
        door.on_state(on, True)
        await asyncio.sleep(0.08)
    assert not events.trigger_event.called


async def test_a_press_and_its_release_heard_together_are_a_click():
    """After a stall both come at once, however long the press was."""
    events = MagicMock()
    door = BoneioApiInput(device_id="cellar", sensor_id="in2", id="door", name="Door", event_bus=events, actions={},
                          mode="event", double_click_duration=20, long_press_duration=30)
    door.on_state(True, False)
    door.on_state(False, False)
    await asyncio.sleep(0.1)
    assert [call.args[0].click_type for call in events.trigger_event.call_args_list] == ["single"]


@pytest.mark.parametrize("ends", ["lost link", "reload"])
async def test_a_report_on_its_way_when_a_hold_ends_runs_nothing_again(peer, here, ends):  # noqa: F811
    async with serving(peer.app) as port:
        b = await here([_input("in2", long_press_duration=60, actions={"long": [_run("gate")]})], port)
        await _up(b)
        _switch(peer, "pressed")
        await until(b.ran)
        door = b.door()
        door._on_click_detected("long", 0.6)
        if ends == "lost link":
            door.on_link(False)
        else:
            await b.manager._reload_remote_inputs()
        await _quiet()
        assert b.ran() == ["gate"]
        _switch(peer, "released")
        await _quiet()
        _switch(peer, "pressed")
        await until(lambda: b.ran() == ["gate", "gate"])


async def test_an_input_found_pressed_is_no_press(peer, here):  # noqa: F811
    _switch(peer, "pressed")
    async with serving(peer.app) as port:
        b = await _detecting(peer, here, port)
        await asyncio.sleep(0.3)
        _switch(peer, "released")
        await asyncio.sleep(0.2)
        assert b.ran() == []


async def test_a_hold_does_not_go_on_while_the_key_is_renewed(peer, here, renewing, held, monkeypatch):  # noqa: F811
    """The release may be in the gap, so the hold ends with the connection, not with the next one."""
    loop, states = asyncio.get_running_loop(), []
    on_state = BoneioApiInput.on_state
    monkeypatch.setattr(BoneioApiInput, "on_state", lambda self, *told: (states.append(told), on_state(self, *told)))

    def press():                                          # in the store's thread; the old connection is still up
        loop.call_soon_threadsafe(_switch, peer, "pressed")
        time.sleep(0.08)

    renewing.then = press
    async with serving(held.app) as port:
        b = await here([_input("in2", long_press_duration=150, actions=DETECTED)], port)
        await until(lambda: renewing.stored and b.device.link is LinkState.CONNECTING)
        assert states == [(False, True, False), (True, False, False)] and b.ran() == []
        await asyncio.sleep(0.3)
        assert b.ran() == []
        _switch(peer, "released")
        held.release.set()
        await _up(b)
        await asyncio.sleep(0.25)
        assert b.ran() == [] and states[2:] == [(False, True, False)]


async def test_a_reload_during_a_hold_ends_it(peer, here):  # noqa: F811
    async with serving(peer.app) as port:
        b = await _detecting(peer, here, port)
        old = b.door()
        _switch(peer, "pressed")
        await until(lambda: b.ran())
        await b.manager._reload_remote_inputs()
        await _quiet(0.02)
        before = b.ran()
        await asyncio.sleep(0.5)
        assert b.door() is not old and b.ran() == before


# ── registration ─────────────────────────────────────────────────────────


async def test_a_reload_does_not_double_the_actions_and_a_removed_entry_is_deaf(peer, here, button):  # noqa: F811
    entry = _input(actions={"single": [_run("old")]})
    async with serving(peer.app) as port:
        b = await here([entry], port)
        await _up(b)
        b.config["remote_inputs"] = [_input(actions={"single": [_run("new")]})]
        await b.manager._reload_remote_inputs()
        await b.manager._reload_remote_inputs()
        await button("single")
        await until(b.ran)
        await _quiet()
        assert b.ran() == ["new"]
        b.config["remote_inputs"] = []
        await b.manager._reload_remote_inputs()
        heard = []
        b.manager._event_bus.add_event_listener("input", "", "test", heard.append)
        await button("single")
        await _quiet()
        assert b.ran() == ["new"] and b.door() is None and len(b.told()) == 1 and heard == []


async def test_a_press_while_the_link_is_down_is_never_run(peer, here, button, monkeypatch):  # noqa: F811
    async with serving(peer.app) as port:
        b = await here([_input(actions={"single": [_run("gate")]})], port)
        await _up(b)
        await button("single")
        await until(b.ran)
        limit = route.MAX_CLIENTS
        monkeypatch.setattr(route, "MAX_CLIENTS", 0)
        _break(peer)
        await until(lambda: b.device.link is not LinkState.CONNECTED)
        await button("single")
        monkeypatch.setattr(route, "MAX_CLIENTS", limit)
        await _up(b)
        await _quiet(0.2)
        assert b.ran() == ["gate"]
        await button("single")
        await until(lambda: b.ran() == ["gate", "gate"])


async def test_an_input_entered_before_the_device_works_once_that_is_there(peer, here, button, caplog):  # noqa: F811
    async with serving(peer.app) as port:
        b = await here([_input(actions={"single": [_run("gate")]})], port, remote_devices=[])
        assert b.door() is None and "unknown device 'cellar'" in caplog.text
        b.config["remote_devices"] = [_device(port)]
        await b.manager._reload_remote_devices()
        await until(lambda: b.manager.remote_devices.get_device("cellar").link is LinkState.CONNECTED)
        await button("single")
        await until(lambda: b.ran() == ["gate"])


async def test_two_entries_on_one_input_are_refused(peer, here, button, caplog):  # noqa: F811
    async with serving(peer.app) as port:
        b = await here([_input(actions={"single": [_run("gate")]}),
                        _input(actions={"single": [_run("other")]}) | {"id": "second"}], port)
        await _up(b)
        await button("single")
        await until(b.ran)
        assert b.ran() == ["gate"] and b.manager.inputs.get_input("second") is None
        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert len(errors) == 1 and "second" in errors[0] and "door" in errors[0]


async def test_a_device_of_another_protocol_is_refused(caplog):
    inputs = {}
    devices = SimpleNamespace(get_device=lambda _: MQTTRemoteDevice(id="cellar", name="Cellar"))
    RemoteInputRegistrar(MagicMock()).register_all(inputs, devices, [_input()])
    assert inputs == {} and "boneio_api" in caplog.text


async def test_an_input_the_neighbour_lacks_is_named_once_and_works_when_it_appears(peer, here, caplog):  # noqa: F811
    def warnings():
        return [r.getMessage() for r in caplog.records if "no input" in r.getMessage()]

    peer.bus.native.ready = False
    async with serving(peer.app) as port:
        b = await here([_input("in9", "binary_sensor", actions={"pressed": [_run("on")]})], port)
        await _up(b)
        await _quiet()
        assert warnings() == []                           # it is still starting: the list may grow
        peer.bus.native.mark_ready()
        await until(warnings)
        await b.manager._reload_remote_inputs()
        assert len(warnings()) == 1 and "in9" in warnings()[0] and "Cellar" in warnings()[0]
        _break(peer)
        await until(lambda: len(warnings()) == 2)         # a new connection, told again

        _announce_input(peer, "in9")
        peer.publish(f"{P}/input/in9", "released", retain=True)
        await until(lambda: b.told() == ["released"])
        peer.publish(f"{P}/input/in9", "pressed", retain=True)
        await until(lambda: b.ran() == ["on"])
        assert len(warnings()) == 2


def _announce_input(peer, input_id):  # noqa: F811
    payload = ha_binary_sensor_availabilty_message(
        id=input_id, name=input_id, config_helper=peer.bus.manager.config_helper)
    peer.publish(f"homeassistant/binary_sensor/blk_test01/{input_id}/config", payload, retain=True)


# ── what else follows inputs ─────────────────────────────────────────────


async def test_it_is_shown_learnt_and_counted_as_any_remote_input(peer, here, button, monkeypatch, tmp_path):  # noqa: F811
    announced = []
    async with serving(peer.app) as port:
        monkeypatch.setattr(InputManager, "_publish_input_ha_discovery", lambda self, **kw: announced.append(kw))
        entry = _input(actions={"single": [_run("gate")]}, show_in_ha=True, device_class="button", area="hall",
                       enable_triple_click=True)
        b = await here([entry], port)
        assert isinstance(b.door(), RemoteInputBase)
        assert len(announced) == 1
        assert announced[0] | {"ha_type": "event", "input_id": "door", "name": "Door", "device_class": "button",
                               "area": "hall", "enable_triple_click": True, "remote_device": "cellar",
                               "remote_source": "boneio_api"} == announced[0]

        monkeypatch.setattr(learn, "_manager", lambda: SimpleNamespace(inputs=b.manager.inputs,
                                                                       event_bus=b.manager._event_bus))
        learn._recent.clear()
        learn.install()
        history = UsageHistory.__new__(UsageHistory)
        counted = []
        history.enabled, history.kinds, history._names = True, {"input"}, {}
        history._count = lambda key, what: counted.append((key, what))
        b.manager._event_bus.add_event_listener("input", "", "usage", history._on_event)
        await _up(b)
        b.manager.inputs.mute("door", 5)
        await button("single")
        await until(lambda: counted)
        assert counted == [("input:door", "single")] and b.ran() == []
        _, kind, seen = learn._recent[-1]
        assert (kind, seen["id"], seen["click"], seen["section"], seen["area"], seen["muted"]) == (
            "input", "door", "single", "remote_inputs", "hall", True)
        b.manager.inputs.mute("door", 0)
        await button("single")
        await until(lambda: b.ran() == ["gate"])


# ── the detector ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("state", ["pressed", "clicked", "holding", "pending"])
async def test_an_aborted_detector_tells_nothing_and_starts_clean(state):
    told = []
    detector = MultiClickDetector(
        asyncio.get_running_loop(), lambda click, duration: told.append(click), debounce_ms=0,
        multiclick_window_ms=30, hold_threshold_ms=60, sequence_window_ms=100, sequence_mode="exclusive",
        enabled_sequences={"single_then_long"})
    detector.handle_raw_state(True)
    if state in ("clicked", "pending"):
        detector.handle_raw_state(False)
    await asyncio.sleep({"holding": 0.08, "pending": 0.05}.get(state, 0))
    before = list(told)
    assert before == (["long"] if state == "holding" else [])
    old = detector._state
    detector.abort()
    detector.handle_raw_state(False)
    await asyncio.sleep(0.35)
    assert told == before
    assert not any(isinstance(value, asyncio.TimerHandle) and not value.cancelled() and value.when() >
                   asyncio.get_running_loop().time() for value in vars(old).values())
    detector.handle_raw_state(True)
    detector.handle_raw_state(False)
    await asyncio.sleep(0.2)
    assert told == [*before, "single"]


def test_the_input_needs_no_client_library():
    code = ("import sys\nfrom unittest.mock import MagicMock\n"
            "sys.modules['gpiod'] = sys.modules['gpiod.line'] = MagicMock()\n"
            "import boneio.core.manager.remote_input_registrar\nimport boneio.components.input.remote.boneio_api\n"
            "assert 'aioboneio' not in sys.modules")
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)



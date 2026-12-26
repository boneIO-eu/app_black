"""``melody`` on an output action: read, refused and run alike wherever an output action is allowed."""

from __future__ import annotations

import asyncio
import logging
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml

from boneio.components.output import buzzer as buzzer_module
from boneio.components.output.buzzer import BuzzerOutput
from boneio.components.output.remote import RemoteOutputBase
from boneio.const import MELODIES, OFF
from boneio.core.config import models
from boneio.core.config.yaml_util import load_config_from_file, load_config_from_string, validate_section
from boneio.core.manager.manager import Manager
from boneio.core.manager.scheduler import Scheduler
from boneio.exceptions import ConfigurationException
from boneio.webui.action_validation import melody_errors, validate_section_actions

HEAD = {"boneio": {"name": "black", "device_type": "32x10a", "version": "1.1", "config_version": 12}}
PLAY = {"action": "output", "boneio_output": "buzzer", "melody": "sos"}

#: An entry of each section with actions, and where its one action is.
ENTRIES = {
    "event": ({"id": "e", "boneio_input": "in_01"}, "single"),
    "binary_sensor": ({"id": "e", "boneio_input": "in_01"}, "pressed"),
    "remote_inputs": ({"id": "e", "remote_source": "mqtt", "device_id": "d", "input_id": "i", "mode": "event"}, "single"),
    "virtual_switch": ({"id": "e", "name": "E"}, "on_turn_on"),
    "threshold": ({"id": "e", "sensor_id": "s", "above": 1}, "pressed"),
    "schedule": ({"id": "e", "name": "E", "trigger": {"type": "time", "at": "20:00"}}, None),
}
everywhere = pytest.mark.parametrize("section", ENTRIES)


def _section(section: str, *actions: dict) -> list[dict]:
    entry, click = ENTRIES[section]
    return [{**entry, "actions": {click: list(actions)} if click else list(actions)}]


def _where(section: str) -> str:
    return f"actions.{ENTRIES[section][1]}[0]" if ENTRIES[section][1] else "actions[0]"


def _actions(config: dict, section: str) -> list[dict]:
    actions, click = config[section][0]["actions"], ENTRIES[section][1]
    return actions[click] if click else actions


# ------------------------------------------------------------------- what is read


@everywhere
@pytest.mark.parametrize("name", MELODIES)
def test_every_melody_is_read_and_means_on(section, name):
    """None given is no toggle: what the panel gets has to be what it may send back."""
    data = _section(section, {**PLAY, "melody": name}, {**PLAY, "melody": name, "action_output": "on"})
    assert validate_section(section, data, HEAD["boneio"]) == []
    read = _actions(load_config_from_string(yaml.safe_dump({**HEAD, section: data})), section)
    assert [(a["melody"], a["action_output"]) for a in read] == [(name, "ON")] * 2
    again = models.read(section, models.load(section, data))
    assert again[1] == []


@everywhere
@pytest.mark.parametrize("wrong", [
    {"melody": "tada"}, {"melody": 5}, {"melody": ["sos"]}, {"melody": None}, {"melody": ""},
    {"action_output": "ON", "melody": ""}, {"action_output": "OFF"}, {"action_output": "TOGGLE"}])
def test_a_save_refuses_it_and_a_start_goes_on_without_the_action(tmp_path, section, wrong):
    """Without the melody alone the action would leave the buzzer on."""
    good = {"action": "output", "boneio_output": "lamp", "action_output": "OFF"}
    data = _section(section, {**PLAY, **wrong}, good)
    errors = validate_section(section, data, HEAD["boneio"])
    assert errors and all("melody" in error for error in errors)
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({**HEAD, section: data}))
    with pytest.raises(ConfigurationException):
        load_config_from_file(str(path))

    told: list[dict] = []
    config = load_config_from_file(str(path), left_out=told)
    assert [a["boneio_output"] for a in _actions(config, section)] == ["lamp"]
    assert [(t["kind"], t["section"], t["place"], t["missing"]) for t in told] == [
        ("wrong_action", section, _where(section), "melody")]


# -------------------------------------------------------------- what a save refuses


def _is_buzzer(output_id: str) -> bool | None:
    return {"buzzer": True, "lamp": False}.get(output_id)


@everywhere
def test_a_melody_on_another_output_is_refused_unless_it_was_stored(section):
    data = _section(section, {**PLAY, "boneio_output": "lamp"})
    (error,) = melody_errors(section, data, [], _is_buzzer)
    assert error.startswith(f"{section}[0].{_where(section)}.melody: ") and "'lamp'" in error
    assert melody_errors(section, data, data, _is_buzzer) == []
    # Another melody on it is another action, but no other mistake.
    assert melody_errors(section, _section(section, PLAY), [], _is_buzzer) == []
    # One that is not there is not told of twice.
    assert melody_errors(section, _section(section, {**PLAY, "boneio_output": "gone"}), [], _is_buzzer) == []


def test_the_melody_is_no_stray_field_of_an_output_action_but_is_of_another():
    data = _section("event", dict(PLAY), {"action": "mqtt", "topic": "t", "action_mqtt_msg": "m", "melody": "sos"})
    assert validate_section_actions("event", data) == []
    assert [a.get("melody") for a in data[0]["actions"]["single"]] == ["sos", None]


# --------------------------------------------------------------------- what it does


@pytest.fixture
async def house(tmp_path):
    """A manager with a real buzzer, a lamp, a group and a remote output."""
    pin = tmp_path / "brightness"
    buzzer = BuzzerOutput(sysfs_path=str(pin), id="buzzer", event_bus=MagicMock(), topic_prefix="b", message_bus=MagicMock())
    others = {"lamp": MagicMock(), "far": MagicMock(spec=RemoteOutputBase)}
    outputs = {"buzzer": buzzer, **others}
    group = MagicMock()
    manager = Manager.__new__(Manager)
    manager._pending_delayed_actions = {}
    manager.sun = None
    manager.outputs = SimpleNamespace(get_output=outputs.get, get_output_group={"all": group}.get)
    played: list[str] = []
    play = buzzer.play_melody
    buzzer.play_melody = lambda name: played.append(name) or play(name)
    yield SimpleNamespace(manager=manager, buzzer=buzzer, played=played, pin=pin, others=[*others.values(), group], outputs=outputs)
    buzzer.stop_melody()


async def _run(house, action: dict, **how) -> None:
    await house.manager.execute_actions(house.manager.parse_actions("p", {"single": [action]})["single"], **how)


async def test_the_action_plays_and_leaves_the_output_as_it_was(house):
    await _run(house, {**PLAY, "action_output": "ON"})
    assert house.played == ["sos"]
    assert house.buzzer.state == OFF and not house.buzzer.is_active
    await asyncio.sleep(0)
    house.buzzer._event_bus.trigger_event.assert_not_called()
    house.buzzer._message_bus.send_message.assert_not_called()


@pytest.mark.parametrize("wrong", [
    {"boneio_output": "lamp"}, {"boneio_output": "all"}, {"boneio_output": "far"}, {"boneio_output": "gone"},
    {"melody": "tada"}, {"action_output": "OFF"}, {"action_output": "TOGGLE"}])
async def test_a_melody_that_cannot_play_switches_nothing_and_says_so(house, caplog, wrong):
    with caplog.at_level(logging.WARNING):
        await _run(house, {**PLAY, **wrong})
    assert house.played == [] and house.pin.read_text() == "0" and house.buzzer.state == OFF
    assert all(not other.async_turn_on.called and not other.async_toggle.called for other in house.others)
    assert "p" in caplog.text and str({**PLAY, **wrong}["boneio_output"]) in caplog.text


async def test_a_buzzer_replaced_by_a_relay_after_the_actions_were_read_is_not_switched(house):
    parsed = house.manager.parse_actions("p", {"single": [PLAY]})["single"]
    house.outputs["buzzer"] = relay = MagicMock()
    await house.manager.execute_actions(parsed)
    relay.async_turn_on.assert_not_called()


async def test_a_delay_a_draw_a_condition_and_a_repeat_hold_for_it(house, monkeypatch):
    monkeypatch.setitem(buzzer_module.MELODIES, "sos", ((1, 0),))
    began = time.monotonic()
    await _run(house, {**PLAY, "delay": "100ms"}, input_id="i")
    assert house.played == []
    while not house.played:
        assert time.monotonic() - began < 3
        await asyncio.sleep(0.01)
    assert time.monotonic() - began >= 0.1

    house.played.clear()
    await _run(house, {**PLAY, "probability": 0})
    state = {"type": "state", "entity": "output", "entity_id": "buzzer", "state": "is_on"}
    await _run(house, {**PLAY, "condition": state})
    assert house.played == []
    await _run(house, {**PLAY, "condition": {**state, "state": "is_off"}})
    assert house.played == ["sos"]

    house.played.clear()
    repeating = house.manager.parse_actions("p", {"long": [{**PLAY, "repeat": True, "repeat_interval": "500ms"}]})["long"]
    done: set[int] = set()
    last: dict[int, float] = {}
    for held in (0.4, 0.6, 0.9, 1.4):
        done = await house.manager.execute_actions(repeating, held, done, last)
    assert house.played == ["sos"] * 3


async def test_a_schedule_plays_it(house):
    house.manager.sun = SimpleNamespace(configured=False, clock_ready=lambda *_a: True)
    scheduler = Scheduler(house.manager, _section("schedule", PLAY))
    (entry,) = scheduler._entries
    assert [action["melody"] for action in entry.actions] == ["sos"]

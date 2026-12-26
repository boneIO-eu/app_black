"""``probability`` on an action: it runs in that share of the firings, wherever actions run."""

from __future__ import annotations

import random
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests.unit.core.test_hold_times import _run, button  # noqa: F401 - a fixture

from boneio.core.manager import manager as manager_module
from boneio.core.manager.scheduler import Scheduler


@pytest.fixture(autouse=True)
def seeded(monkeypatch):
    monkeypatch.setattr(manager_module, "random", random.Random(17))


async def test_an_input_runs_it_in_its_share_of_the_presses(button):  # noqa: F811
    b = button({"single": [_run("always"), _run("some", probability=0.7), _run("never", probability=0)]})
    for _ in range(200):
        b.remote.press_callback(click_type="single", duration=None)
    await b.hold("single")
    for _ in range(100):
        if b.ran.count("always") == 200:
            break
        await b.hold("single")
    assert b.ran.count("always") == 200 and 120 < b.ran.count("some") < 160 and "never" not in b.ran


async def test_a_schedule_runs_it_in_its_share_of_the_evenings(button, monkeypatch):  # noqa: F811
    b = button({})
    b.manager.sun = SimpleNamespace(configured=False, clock_ready=lambda *_a: True)
    evening = {"id": "eve", "trigger": {"type": "time", "at": "20:00"},
               "actions": [_run("lamp", probability=0.7), _run("all off")]}
    scheduler = Scheduler(b.manager, [evening])
    for _ in range(200):
        await b.manager.execute_actions(scheduler._entries[0].actions)
    assert b.ran.count("all off") == 200 and 120 < b.ran.count("lamp") < 160


@pytest.mark.parametrize("click", ["long", "single_then_long"])
async def test_a_hold_draws_once_however_often_it_is_reported(button, click):  # noqa: F811
    b = button({click: [_run("some", probability=0.3, min_duration=500)]})
    for press in range(60):
        # A long press is told by its number, that of a sequence by when it began.
        which = {"press": press + 1} if click == "long" else {"start": press * 100.0}
        await b.hold(click, 0.4, **which)
        await b.hold("long", *(0.6 + 0.2 * step for step in range(10)), **which)
    # Drawn at every report it would have run in nearly every hold.
    assert 8 < len(b.ran) < 30


async def test_a_repeating_action_draws_once_a_repetition(button):  # noqa: F811
    b = button({"long": [_run("some", probability=0.5, repeat=True, repeat_interval=1000)]})
    await b.hold("long", *(0.4 + 0.2 * step for step in range(400)), press=1)
    assert 25 < len(b.ran) < 55  # of about 80


async def test_the_test_button_always_runs_it(button):  # noqa: F811
    from boneio.webui.routes.tools import TestActionRequest, test_action

    b = button({})
    for _ in range(20):
        await test_action(TestActionRequest(action=_run("some", probability=0.05)), b.manager)
    assert b.ran == ["some"] * 20


@pytest.mark.parametrize(("section", "click"), [("event", "single"), ("binary_sensor", "pressed"), ("threshold", "pressed")])
async def test_a_save_of_the_section_keeps_it(tmp_path, monkeypatch, section, click):
    import yaml

    from boneio.webui.routes import config_core

    file = tmp_path / "config.yaml"
    file.write_text("output: [{id: lamp, kind: gpio, pin: P9_11, output_type: switch}]\n", encoding="utf-8")
    state = MagicMock(yaml_config_file=str(file))
    config = {"output": [{"id": "lamp"}]}
    state.manager.config_helper.get_config.return_value = config
    monkeypatch.setattr(config_core, "_app_state", state)
    monkeypatch.setitem(config_core._config_cache, "data", config)
    action = {"action": "output", "boneio_output": "lamp", "action_output": "ON", "probability": 0.3}
    where = {"sensor_id": "t1", "above": 5} if section == "threshold" else {"pin": "P8_7"}
    await config_core.update_section_content(section, [{"id": "x", **where, "actions": {click: [action]}}])
    (saved,) = yaml.safe_load(file.read_text(encoding="utf-8"))[section]
    assert saved["actions"][click][0]["probability"] == 0.3

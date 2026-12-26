"""Melodies of the buzzer on every way into the configuration, and the button that plays one."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from boneio.components.output.buzzer import BuzzerOutput
from boneio.const import MELODIES, ON
from boneio.core.config.yaml_util import validate_section
from boneio.core.manager.manager import Manager
from boneio.integration.interlock import SoftwareInterlockManager
from boneio.webui.routes import config_core, config_entries, mcp, outputs, tools
from tests.unit.webui.test_config_yaml_import import config_file, no_cache_rebuild  # noqa: F401 - fixtures
from tests.unit.webui.test_config_yaml_import import _load, _preview
from tests.unit.webui.test_quick_action_routes import _entry, config_actions, run, store  # noqa: F401 - a fixture

PLAY = {"action": "output", "boneio_output": "buzzer", "melody": "confirm"}
ON_A_LAMP = {**PLAY, "boneio_output": "lamp"}


@pytest.fixture
def house(tmp_path):
    """The outputs of a controller: a real buzzer, a lamp that is on, and nothing else."""
    interlock = SoftwareInterlockManager()

    async def make():
        return BuzzerOutput(sysfs_path=str(tmp_path / "brightness"), id="buzzer", event_bus=MagicMock(), topic_prefix="b",
                            message_bus=MagicMock(), interlock_manager=interlock, interlock_groups=["g"])

    buzzer = run(make())
    lamp = MagicMock(state=ON, id="lamp")
    found = {"buzzer": buzzer, "lamp": lamp}
    outputs_ = SimpleNamespace(get_output=found.get, get_output_group=lambda _id: None)
    yield SimpleNamespace(buzzer=buzzer, lamp=lamp, interlock=interlock, manager=SimpleNamespace(outputs=outputs_))
    buzzer.stop_melody()


# -------------------------------------------------------------------- the button


@pytest.fixture
def client(house):
    app = FastAPI()
    app.include_router(outputs.router)
    app.dependency_overrides[outputs.get_manager] = lambda: house.manager
    return TestClient(app)


def test_the_button_plays_a_melody_and_the_output_stays_off(client, house):
    answer = client.post("/api/outputs/buzzer/melody", json={"melody": "confirm"})
    assert (answer.status_code, answer.json()) == (200, {"status": "ok"})
    assert house.buzzer.state == "OFF" and not house.buzzer.is_active


@pytest.mark.parametrize("output, body, status", [
    ("gone", {"melody": "sos"}, 404), ("lamp", {"melody": "sos"}, 422), ("buzzer", {"melody": "tada"}, 422), ("buzzer", {}, 422)])
def test_the_button_refuses_what_cannot_play(client, house, output, body, status):
    assert client.post(f"/api/outputs/{output}/melody", json=body).status_code == status
    house.lamp.async_turn_on.assert_not_called()


def test_the_button_says_why_it_does_not_play_now(client, house):
    house.buzzer.turn_on(1.0)
    answer = client.post("/api/outputs/buzzer/melody", json={"melody": "sos"})
    assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "on")
    house.buzzer.turn_off(1.0)
    house.interlock.register(house.lamp, ["g"])
    answer = client.post("/api/outputs/buzzer/melody", json={"melody": "sos"})
    assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "interlock")


@pytest.mark.parametrize("why", ["on", "interlock", None])
async def test_the_test_of_an_action_says_so_too(house, why):
    manager = Manager.__new__(Manager)
    manager._pending_delayed_actions, manager.sun, manager.outputs = {}, None, house.manager.outputs
    if why == "on":
        house.buzzer.turn_on(1.0)
    elif why:
        house.interlock.register(house.lamp, ["g"])
    asked = tools.TestActionRequest(action=PLAY)
    if why is None:
        assert await tools.test_action(asked, manager=manager) == {"status": "success"}
        return
    with pytest.raises(HTTPException) as err:
        await tools.test_action(asked, manager=manager)
    with pytest.raises(HTTPException) as played:
        await outputs.play_melody("buzzer", outputs.Melody(melody="sos"), manager=manager)
    assert (err.value.status_code, err.value.detail) == (played.value.status_code, played.value.detail)
    assert err.value.detail["code"] == why


# --------------------------------------------------------------------- the saves


@pytest.mark.parametrize("section, entry", [
    ("event", {"id": "e", "boneio_input": "in_01", "actions": {"single": [0]}}),
    ("binary_sensor", {"id": "e", "boneio_input": "in_01", "actions": {"released": [0]}}),
    ("remote_inputs", {"id": "e", "remote_source": "mqtt", "device_id": "d", "input_id": "i", "actions": {"pressed": [0]}}),
    ("virtual_switch", {"id": "e", "name": "E", "actions": {"on_turn_off": [0]}}),
    ("threshold", {"id": "e", "sensor_id": "s", "above": 1, "actions": {"pressed": [0]}}),
    ("schedule", {"id": "e", "name": "E", "trigger": {"type": "time", "at": "20:00"}, "actions": [0]}),
])
async def test_a_save_of_any_section_takes_it_for_a_buzzer_only(monkeypatch, house, section, entry):
    def with_action(action: dict) -> list[dict]:
        actions = entry["actions"]
        return [{**entry, "actions": [dict(action)] if isinstance(actions, list) else {k: [dict(action)] for k in actions}}]

    stored: list[dict] = []
    monkeypatch.setattr(config_core, "_stored_section", AsyncMock(side_effect=lambda _name: stored))
    monkeypatch.setattr(config_core, "known_config", AsyncMock(return_value=({}, None)))
    monkeypatch.setattr(config_core, "_get_app_state", lambda: SimpleNamespace(manager=house.manager))

    data = with_action(PLAY)
    assert await config_core._section_errors(section, data) == []
    assert data == with_action(PLAY), "nothing of it is cleaned away"
    (error,) = await config_core._section_errors(section, with_action(ON_A_LAMP))
    assert error.startswith(f"{section}[0].actions") and error.endswith(".melody: only a buzzer plays a melody, "
                                                                        "'lamp' is another output")
    stored[:] = with_action(ON_A_LAMP)
    assert await config_core._section_errors(section, with_action(ON_A_LAMP)) == []


def test_a_quick_action_keeps_the_melody_and_is_refused_for_a_lamp(store, house):  # noqa: F811
    store["app_state"].manager.outputs = house.manager.outputs
    add = {"entity_id": "in_01", "click_type": "double"}
    run(config_actions.add_quick_action({**add, "action_def": {**PLAY, "action_output": "ON"}}))
    (action,) = _entry(store, "event", "IN_01")["actions"]["double"]
    assert action == {**PLAY, "action_output": "ON"}
    with pytest.raises(HTTPException) as err:
        run(config_actions.add_quick_action({**add, "action_def": ON_A_LAMP}))
    assert err.value.status_code == 422 and "only a buzzer" in str(err.value.detail)


@pytest.mark.parametrize("empty", ["", None])
def test_a_quick_action_with_an_empty_melody_does_not_turn_the_buzzer_on(store, house, empty):  # noqa: F811
    store["app_state"].manager.outputs = house.manager.outputs
    with pytest.raises(HTTPException) as err:
        run(config_actions.add_quick_action({"entity_id": "in_01", "click_type": "double",
                                             "action_def": {**PLAY, "action_output": "ON", "melody": empty}}))
    assert err.value.status_code == 422 and "melody" in str(err.value.detail)


@pytest.mark.parametrize("empty", ["", None])
def test_a_change_of_one_entry_keeps_an_empty_melody_for_the_checks_to_refuse(empty):
    action = {**PLAY, "action_output": "ON", "melody": empty}
    stored = [{"id": "e", "boneio_input": "in_01"}]
    edit = config_entries.apply_ops("event", stored, [{"id": "e", "set": {"actions": {"single": [action]}}}], {})
    (error,) = validate_section("event", edit.data, {"name": "x", "device_type": "32x10a", "version": "1.1"})
    assert "melody" in error


async def test_entries_added_at_the_end_are_checked_too(config_file, house, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config_core, "_get_app_state",
                        lambda: SimpleNamespace(manager=house.manager, yaml_config_file=str(config_file)))
    entry = {"id": "r", "remote_source": "mqtt", "device_id": "d", "input_id": "i", "actions": {"pressed": [ON_A_LAMP]}}
    before = config_file.read_bytes()
    with pytest.raises(HTTPException) as err:
        await config_core.append_section_entries("remote_inputs", [entry])
    assert err.value.status_code == 422 and "only a buzzer" in str(err.value.detail)
    assert config_file.read_bytes() == before


def _text(target: str) -> str:
    return yaml.safe_dump({
        "output": [{"name": "Siren", "id": "siren", "boneio_output": "Buzzer", "output_type": "switch"},
                   {"name": "Lamp", "boneio_output": "OUT_17", "output_type": "light"}],
        "schedule": [{"id": "s", "name": "S", "trigger": {"type": "time", "at": "20:00"},
                      "actions": [{**PLAY, "boneio_output": target}]}],
    })


async def test_a_text_may_bring_the_buzzer_with_its_melody(config_file):  # noqa: F811
    assert (await _preview(_text("siren")))["valid"]
    assert "schedule" in (await _load(_text("siren")))["saved"]


async def test_a_text_with_a_melody_for_a_lamp_is_refused(config_file):  # noqa: F811
    report = await _preview(_text("OUT_17"))
    assert not report["valid"]
    assert [entry["errors"] for entry in report["sections"] if entry["section"] == "schedule"] == [
        ["schedule[0].actions[0].melody: only a buzzer plays a melody, 'OUT_17' is another output"]]


@pytest.mark.parametrize("section", ["event", "binary_sensor", "remote_inputs", "virtual_switch", "threshold", "schedule"])
def test_an_agent_reads_of_the_melodies_in_the_schema(section):
    def fields(node):
        if isinstance(node, dict):
            yield from [node["melody"]] if "melody" in node else []
        for inner in node.values() if isinstance(node, dict) else node if isinstance(node, list) else []:
            yield from fields(inner)

    (field, *_) = fields(mcp._schema(section))
    assert field["enum"] == list(MELODIES)
    assert "action_output ON" in field["markdownDescription"]

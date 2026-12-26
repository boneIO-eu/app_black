"""``action_output: on`` without quotes, which YAML reads as true, is the command ON; ``off`` is OFF."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from boneio.core.config.yaml_util import load_config_from_file, load_yaml_file, normalize_section, validate_section
from boneio.core.manager.manager import Manager
from boneio.webui.routes import config_core

BONEIO = {"name": "x", "device_type": "32x10a", "version": "1.1"}
HEAD = "boneio: {name: x, device_type: 32x10a, version: '1.1', config_version: 12}\n"
SECTIONS = {
    "event": "[{id: e, boneio_input: in_05, actions: {single: %s}}]",
    "binary_sensor": "[{id: e, boneio_input: in_05, actions: {pressed: %s}}]",
    "remote_inputs": "[{id: e, remote_source: mqtt, device_id: d, input_id: i, actions: {pressed: %s}}]",
    "virtual_switch": "[{id: e, name: E, actions: {on_turn_on: %s}}, {id: away, name: A}]",
    "threshold": "[{id: e, sensor_id: s, above: 1, actions: {pressed: %s}}]",
    "schedule": "[{id: e, name: E, trigger: {event: sunset}, actions: %s}]",
}
ACTIONS = ("[{action: output, boneio_output: lamp, action_output: on}, {action: output, boneio_output: lamp, action_output: Off},"
           " {action: virtual_switch, boneio_virtual_switch: away, action_output: yes},"
           " {action: virtual_switch, boneio_virtual_switch: away, action_output: false}]")
MEANT = ["ON", "OFF", "ON", "OFF"]


def _commands(section: list[dict]) -> list:
    actions = section[0]["actions"]
    return [a["action_output"] for a in (actions if isinstance(actions, list) else next(iter(actions.values())))]


@pytest.fixture
def path(tmp_path, request):
    file = tmp_path / "config.yaml"
    switch = "" if request.param == "virtual_switch" else "virtual_switch: [{id: away, name: A}]\n"
    file.write_text(f"{HEAD}{switch}{request.param}: {SECTIONS[request.param] % ACTIONS}\n")
    return file


@pytest.mark.parametrize(("path", "section"), [(s, s) for s in SECTIONS], indirect=["path"])
def test_a_start_a_reload_and_a_save_read_it_and_leave_the_file(path, section):
    before = path.read_bytes()
    for start in (1, 2):  # the second one from the cache
        told: list[dict] = []
        assert _commands(load_config_from_file(str(path), left_out=told)[section]) == MEANT, start
        assert told == []
    raw = load_yaml_file(str(path))[section]
    assert _commands(raw) == [True, False, True, False]
    errors: list[str] = []
    assert _commands(normalize_section(section, raw, errors)) == MEANT and errors == []
    assert validate_section(section, raw, BONEIO) == []
    assert path.read_bytes() == before
    # The panel would show false as no command given, which is a toggle.
    assert _commands(config_core.api_shape({section: raw})[section]) == MEANT


def test_a_cover_has_no_such_command():
    action = {"action": "cover", "boneio_cover": "c", "action_cover": True}
    (error,) = validate_section("event", [{"id": "e", "boneio_input": "in_05", "actions": {"single": [action]}}], BONEIO)
    assert "action_cover" in error


@pytest.mark.parametrize(("written", "runs"), [
    (True, "async_turn_on"), (False, "async_turn_off"), ("on", "async_turn_on"), (None, "async_toggle"), ("", "async_toggle")])
@pytest.mark.parametrize("kind", ["output", "virtual_switch"])
def test_actions_taken_from_the_file_as_it_is_run_it_too(kind, written, runs):
    """As after a quick action: another action of the input is changed, and this one is read again."""
    manager = Manager.__new__(Manager)
    manager.sun = None
    manager.outputs = SimpleNamespace(get_output={"x": MagicMock()}.get, get_output_group=lambda _id: None)
    manager.virtual_switches = {"x": MagicMock()}
    parsed = manager.parse_actions("p", {"single": [{"action": kind, f"boneio_{kind}": "x", "action_output": written}]})
    assert [action["action_to_execute"] for action in parsed["single"]] == [runs]


def test_a_melody_goes_with_it():
    action = {"action": "output", "boneio_output": "buzzer", "action_output": True, "melody": "sos"}
    entry = {"id": "e", "boneio_input": "in_05", "actions": {"single": [action]}}
    assert validate_section("event", [entry], BONEIO) == []
    action["action_output"] = False
    (error,) = validate_section("event", [entry], BONEIO)
    assert "melody goes with action_output ON only, not OFF" in error

"""An action with a misspelt key does not stop a start, and nobody loses it without being told."""

from __future__ import annotations

import json
import traceback
from types import SimpleNamespace

import pytest
import yaml

from boneio.core.config.at_start import still_left_out
from boneio.core.config.config_helper import ConfigHelper
from boneio.core.config.migrations import taken_out_of
from boneio.core.config.yaml_util import load_config_from_file, normalize_section
from boneio.exceptions import ConfigurationException
from boneio.core.auth.models import Role
from boneio.webui.routes import system

HEAD = """boneio: {name: x, device_type: 32x10a, version: '1.1', config_version: 12%s}
output: [{id: lamp, boneio_output: out_01, output_type: light}]
modbus: [{id: rs485, port: uart4}]
"""
GOOD = "{action: output, boneio_output: lamp}"
CONFIG = HEAD % "" + "event: [{id: btn, boneio_input: in_01, actions: {single: [%s, %s]}}]\n"
MISTYPED = {
    "boneio_output": "{action: output, boneio_ouput: lamp}",
    "action": "{acton: output, boneio_output: lamp}",
}


@pytest.fixture
def written(tmp_path):
    def write(text: str) -> str:
        (tmp_path / "config.yaml").write_text(text, encoding="utf-8")
        return str(tmp_path / "config.yaml")

    return write


async def _check(path: str, monkeypatch) -> dict:
    monkeypatch.setattr(system, "_app_state", SimpleNamespace(yaml_config_file=path))
    return await system.check_configuration(SimpleNamespace(state=SimpleNamespace(role=Role.ADMIN)))


@pytest.mark.parametrize("missing", MISTYPED)
async def test_a_start_goes_on_without_the_action_and_says_so(written, caplog, monkeypatch, missing):
    path = written(text := CONFIG % (GOOD, MISTYPED[missing]))

    for _ in range(2):  # the second one from the cache
        left_out: list[dict] = []
        config = load_config_from_file(path, left_out=left_out)
        assert [action["boneio_output"] for action in config["event"][0]["actions"]["single"]] == ["lamp"]
        said = [(e["type"], e["kind"], e["section"], e["id"], e["place"], e["missing"]) for e in left_out]
        assert said == [("config", "action", "event", "btn", "actions.single[1]", missing)]

    assert open(path, encoding="utf-8").read() == text
    told = [r.getMessage() for r in caplog.records if "actions.single[1]" in r.getMessage()]
    assert len(told) == 1 and "event 'btn'" in told[0]

    # The check of the file reads it for itself, whatever the start kept.
    answer = await _check(path, monkeypatch)
    assert answer["status"] == "error" and "event[0].actions.single[1]" in answer["message"]


async def test_an_interval_a_start_raises_is_told_too_and_a_pin_too_many_is_nothing(written, monkeypatch):
    path = written(
        HEAD % "" + "event: [{boneio_input: in_01, pin: P8_37}]\n"
        "modbus_devices: [{id: meter, address: 1, model: sdm120, update_interval: 500ms}]\n"
        f"schedule: [{{id: eve, name: Eve, trigger: {{event: sunset}}, actions: [{GOOD}, {MISTYPED['action']}]}}]\n")
    left_out: list[dict] = []
    config = load_config_from_file(path, left_out=left_out)
    assert len(config["schedule"][0]["actions"]) == 1 and config["modbus_devices"][0]["update_interval"].total_seconds == 1
    assert [(e["kind"], e["section"], e["id"], e["place"]) for e in left_out] == [
        ("action", "schedule", "eve", "actions[1]"), ("interval", "modbus_devices", "meter", "update_interval")]
    answer = await _check(path, monkeypatch)
    assert answer["status"] == "error" and "schedule[0].actions[1]" in answer["message"] and "update_interval" in answer["message"]


def test_whoever_reads_the_file_sees_it_as_written(written):
    """The panel saves what it was served."""
    path = written(CONFIG % (GOOD, MISTYPED["action"]))
    helper = ConfigHelper(config_file_path=path)
    assert len(helper.get_config()["event"][0]["actions"]["single"]) == 1
    assert [e["id"] for e in helper.left_out] == ["btn"]
    for read in (lambda: helper.get_config(as_stored=True), helper.reload_config):
        assert read()["event"][0]["actions"]["single"][1] == {"acton": "output", "boneio_output": "lamp"}


async def test_what_an_upgrade_has_still_to_take_out_is_no_mistake(written, monkeypatch):
    """It never ran, and is not a person's to put right before the upgrade can write it."""
    path = written((HEAD % ", migrations_left: [8]") + "event: [{id: btn, boneio_input: in_01, actions: {single: [%s, %s]}}]\n"
                   % (GOOD, "{action: output}"))
    left_out: list[dict] = []
    assert len(load_config_from_file(path, left_out=left_out)["event"][0]["actions"]["single"]) == 1
    assert left_out == [] and (await _check(path, monkeypatch))["status"] == "success"


UPDATED = """boneio: {name: x, device_type: 32x10a, version: '1.0', config_version: 7}
output: [{id: lamp, boneio_output: out_01, output_type: light}]
event: !include parts/event.yaml
binary_sensor:
- boneio_input: in_02
  actions:
    pressed:
    - {action: output, boneio_output: lamp}
    - {action: output}
schedule:
- id: eve
  name: Eve
  trigger: {event: sunset}
  actions:
  - action: output
    boneio_output: lamp
  - action: remote_output
    remote_device: gone
    output_id: x
"""


@pytest.mark.parametrize("no_copies", [False, True])
async def test_what_the_update_took_out_is_listed_until_the_next_restart(written, tmp_path, no_copies):
    """Nothing of it ever ran, and it is no fault any more: it is told, and where the original is."""
    from boneio.core.manager.manager import Manager

    (tmp_path / "parts").mkdir()
    (tmp_path / "parts" / "event.yaml").write_text(
        "- id: btn\n  boneio_input: in_01\n  actions:\n    single:\n    - acton: output\n", encoding="utf-8")
    if no_copies:
        (tmp_path / "backups").write_text("a file")
    path = written(UPDATED)
    assert load_config_from_file(path, left_out=[]) and "acton" not in (tmp_path / "parts" / "event.yaml").read_text()

    left_out: list[dict] = []
    load_config_from_file(path, left_out=left_out)  # as the manager reads it, a moment later
    assert left_out == []
    manager = Manager.__new__(Manager)
    manager._hardware_errors, manager._reload_reasons = [], {}
    manager._taken_out = taken_out_of(path)
    kind = "taken_out_no_copy" if no_copies else "taken_out"
    assert [(e["type"], e["kind"], e["section"], e["id"], e["place"], e["missing"]) for e in manager.shown_errors] == [
        ("config", kind, section, name, place, "" if no_copies else copy) for section, name, place, copy in (
            ("event", "btn", "actions.single[0]", "parts__event.yaml.pre-v8"),
            ("binary_sensor", "in_02", "actions.pressed[1]", "config.yaml.pre-v8"),
            ("schedule", "eve", "actions[1]", "config.yaml.pre-v11"))]
    for error in manager.shown_errors if not no_copies else ():
        assert (tmp_path / "backups" / error["missing"]).is_file() and f"backups/{error['missing']}" in error["message"]
    assert manager.failed_reloads == {}
    assert taken_out_of(path) == []  # once


@pytest.mark.parametrize(("section", "entry"), [
    ("event", {"id": "a", "boneio_input": "in_01", "actions": {"long": [
        {"action": "output", "boneio_output": "lamp", "min_duration": None, "max_duration": None}]}}),
    ("remote_inputs", {"id": "a", "name": "A", "remote_source": "mqtt", "device_id": "b", "input_id": "in_01", "value_key": None,
                       "mqtt_sequences": None, "actions": {"single": [{
                           "action": "output", "boneio_output": "lamp", "delay": None, "condition": None, "transition": None}]}}),
    ("template", {"id": "a", "platform": "gate_cover", "pulse_output": "lamp", "allow_frontend_control": None, "area": None}),
    ("cover", {"id": "a", "open_relay": "lamp", "close_relay": "b", "open_time": "1s", "close_time": "1s", "facade_azimuth": None}),
    ("binary_sensor", {"id": "a", "boneio_input": "in_01", "name": None}),
    ("threshold", {"id": "a", "sensor_id": "t", "above": 5, "below": None, "name": None}),
])
def test_a_null_is_nothing_written_and_nobody_is_told(written, caplog, section, entry):
    """Older panels wrote one for every field left empty."""
    text = HEAD % "" + yaml.safe_dump({section: [entry]}, sort_keys=False)
    left_out: list[dict] = []
    (read,) = load_config_from_file(written(text), left_out=left_out)[section]
    assert left_out == [] and "left out" not in caplog.text
    if "actions" in entry:
        (action,) = next(actions for actions in read["actions"].values() if actions)
        assert action["boneio_output"] == "lamp" and not action.get("min_duration") and not action.get("delay")
    told: list[str] = []
    assert len(normalize_section(section, [entry], told)) == 1 and told == []
    # Nor by the reload of a section whose entries go on as they were when they do not read.
    assert len(normalize_section(section, [entry], told, running=lambda _entry: True)) == 1 and told == []
    assert still_left_out(section, [entry]) == []


def test_a_single_modbus_section_is_read_everywhere(written):
    path = written("boneio: {name: x, config_version: 12}\nmodbus: {uart: uart4}\n")
    assert load_config_from_file(path)["modbus"][0]["port"] == "uart4"


def test_a_start_still_refuses_what_only_a_person_can_put_right(written):
    path = written(CONFIG % (GOOD, "{action: output, boneio_output: lamp, delay: soon}"))
    with pytest.raises(ConfigurationException) as err:
        load_config_from_file(path, left_out=[])
    assert "delay" in err.value.reason
    assert "delay" in "".join(traceback.format_exception(err.value))  # what the log gets


async def test_a_person_reads_in_full_why_a_configuration_is_refused(written, monkeypatch):
    from boneio.core.recovery import describe_config_error
    from boneio.webui.routes import config_core, config_discovery

    path = written(CONFIG % (GOOD, "{action: output, boneio_output: lamp, delay: soon}"))
    with pytest.raises(ConfigurationException) as err:
        load_config_from_file(path)
    assert "delay" in describe_config_error(err.value, path).message
    assert "delay" in (await _check(path, monkeypatch))["message"]

    state = SimpleNamespace(manager=SimpleNamespace(config_helper=SimpleNamespace(serial_number="x")))
    monkeypatch.setattr(config_core, "_app_state", state)
    monkeypatch.setattr("boneio.integration.lox_template.generate_lox_summary", lambda _manager: load_config_from_file(path))
    with pytest.raises(config_core.ReasonError) as err:
        await config_discovery.get_lox_commands()
    for role, told in ((Role.ADMIN, True), (Role.VIEWER, False)):
        request = SimpleNamespace(state=SimpleNamespace(role=role, api_key=None))
        body = json.loads((await config_core.tell_reason(request, err.value)).body)
        assert ("delay" in body["detail"]) is told


def test_the_application_itself_starts_so(written, monkeypatch):
    from boneio import bonecli, runner
    from boneio.core.utils import logger
    from boneio.hardware.display import early_oled
    from boneio.webui import recovery

    monkeypatch.setattr(recovery, "run_recovery", lambda *_args: "recovery")
    monkeypatch.setattr(early_oled, "init_early_oled", lambda: None)
    for name in ("setup_logging", "configure_logger"):
        monkeypatch.setattr(logger, name, lambda **_kwargs: None)
    started: list[dict] = []

    async def async_run(config, **_kwargs) -> int:
        started.append(config)
        return 0

    monkeypatch.setattr(runner, "async_run", async_run)
    assert bonecli.run(written(CONFIG % (GOOD, MISTYPED["action"])), debug=0) == 0
    assert len(started[0]["event"][0]["actions"]["single"]) == 1

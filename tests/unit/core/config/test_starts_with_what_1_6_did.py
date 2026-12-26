"""A controller that ran 1.6 runs after the update, whatever stands in its config.yaml.

Each case was found by loading the same mutated configurations with the
loaders of 1.6.7 and of this version, one after the other: 1.6.7 started
with it and this version refused it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from boneio.core.config import at_start
from boneio.core.config.yaml_util import load_config_from_file, load_yaml_file
from boneio.exceptions import ConfigurationException

BONEIO = "boneio:\n  name: x\n  device_type: 32x10a\n  version: '1.1'\n"
REST = """output:
- {id: lamp, boneio_output: out_01, output_type: light}
- {id: fan, boneio_output: out_02, output_type: switch}
- {id: up, boneio_output: out_03, output_type: cover}
- {id: down, boneio_output: out_04, output_type: cover}
remote_devices:
- {id: esp, name: Esp, protocol: esphome_api, esphome_api: {host: 10.0.0.5}}
"""
GOOD = {"action": "output", "boneio_output": "fan"}


def _start(path: Path) -> tuple[dict, list[dict]]:
    told: list[dict] = []
    return load_config_from_file(str(path), left_out=told), told


def _said(told: list[dict]) -> list[tuple]:
    return [(t["kind"], t["section"], t["id"], t["place"]) for t in told]


# ------------------------------------------------------- a schedule that loses its action

LOST: dict[str, tuple[dict, str]] = {
    "device gone": ({"action": "remote_output", "remote_device": "gone", "output_id": "p", "action_output": "ON"}, "target"),
    "cover of a device gone": ({"action": "remote_cover", "remote_device": "gone", "cover_id": "c", "action_cover": "OPEN"},
                               "target"),
    "no device": ({"action": "remote_output", "output_id": "p"}, "target"),
    "no output of the device": ({"action": "remote_output", "remote_device": "esp"}, "target"),
    "no boneio_id": ({"action": "output_over_mqtt", "boneio_output": "o"}, "target"),
    "no target": ({"action": "output"}, "action"),
    "empty target": ({"action": "output", "boneio_output": ""}, "action"),
    "misspelt target": ({"action": "output", "boneio_ouput": "fan"}, "action"),
    "misspelt action": ({"acton": "output", "boneio_output": "fan"}, "action"),
    "no message": ({"action": "mqtt", "topic": "a/b"}, "action"),
}


@pytest.mark.parametrize("lost", LOST)
@pytest.mark.parametrize("version", range(8))
@pytest.mark.parametrize("block", [True, False], ids=["on lines", "in braces"])
def test_a_schedule_that_lost_its_action_is_kept_and_told_of(tmp_path, version, lost, block):
    action, kind = LOST[lost]
    schedules = [{"name": "Eve", "trigger": {"event": "sunset"}, "actions": [action]},
                 {"name": "Both", "trigger": {"event": "sunset"}, "actions": [GOOD, action]}]
    path = tmp_path / "config.yaml"
    path.write_text(f"{BONEIO}  config_version: {version}\n{REST}schedule:\n"
                    + (yaml.safe_dump(schedules, sort_keys=False) if block else f"  {json.dumps(schedules)}\n"))

    for start in range(3):
        config, told = _start(path)
        assert [entry["actions"] for entry in config["schedule"]][0] == []
        assert [a["boneio_output"] for a in config["schedule"][1]["actions"]] == ["fan"]
        assert (kind, "schedule", "Eve", "actions[0]") in _said(told), start

    # What the person wrote is there to be corrected, and is no list that no version starts with.
    assert load_yaml_file(str(path))["schedule"][0]["actions"] == [action]
    with pytest.raises(ConfigurationException, match=r"schedule\[0\]"):
        load_config_from_file(str(path))


def test_a_schedule_an_earlier_update_left_empty_does_not_stop_a_start(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(f"{BONEIO}  config_version: 12\n{REST}"
                    "schedule: [{name: Eve, trigger: {event: sunset}, actions: []}]\n")
    config, told = _start(path)
    assert config["schedule"][0]["name"] == "Eve" and _said(told) == [("schedule", "schedule", "Eve", "")]
    with pytest.raises(ConfigurationException, match="no actions"):
        load_config_from_file(str(path))


# ------------------------------------------------------------------- the rest that was found


def _event(*actions: dict) -> dict:
    return {"event": [{"id": "e", "boneio_input": "in_05", "actions": {"single": list(actions)}}]}


def _remote(*actions: Any, **slots: Any) -> dict:
    return {"remote_inputs": [{"id": "r", "remote_source": "esphome_api", "device_id": "esp", "input_id": "b",
                               "actions": {"single": list(actions), **slots}}]}


def _flag(name: str, on: str, delay: str | None = None) -> dict:
    step = {"action": "virtual_switch", "boneio_virtual_switch": on, **({"delay": delay} if delay else {})}
    return {"id": name, "name": name, "actions": {"on_turn_on": [step], "on_turn_off": [step]}}


E, R = "actions.single[0]", "actions.single[1]"
COVER = {"id": "c", "open_relay": "up", "close_relay": "down", "open_time": "30s", "close_time": "30s"}
WRONG_CONDITION = {**GOOD, "condition": {"type": "Time", "after": "05:00"}}
CASES: dict[str, tuple[dict, list[tuple]]] = {
    "delay below 0": (_event({**GOOD, "delay": "-5s"}), [("delay", "event", "e", f"{E}.delay")]),
    "repeat with a delay": (_event({**GOOD, "repeat": True, "delay": "5s"}), [("repeat", "event", "e", f"{E}.repeat")]),
    "probability nan": (_event(GOOD, {**GOOD, "probability": float("nan")}), [("wrong_action", "event", "e", R)]),
    "effect null": (_event({**GOOD, "effect": None}), [("value", "event", "e", f"{E}.effect")]),
    "effect_speed as text": (_event({**GOOD, "effect_speed": "5", "palette": 1.5}),
                             [("value", "event", "e", f"{E}.effect_speed"), ("value", "event", "e", f"{E}.palette")]),
    "tilt_step": (_event({"action": "cover", "boneio_cover": "c", "data": {"tilt_step": 0}}),
                  [("value", "event", "e", f"{E}.data.tilt_step")]),
    "true for a number": (_event({**GOOD, "brightness": True}), [("number", "event", "e", f"{E}.brightness")]),
    "true for a port": ({"mqtt": {"host": "h", "username": "u", "password": "p", "port": True}}, [("number", "mqtt", "", "port")]),
    "true for an address": ({"modbus_devices": [{"id": "m", "address": True, "model": "sdm120"}]},
                            [("number", "modbus_devices", "m", "address")]),
    "true for a temperature": ({"template": [{"id": "t", "platform": "thermostat", "name": "T", "output_id": "fan",
                                              "target_temperature": True}]}, [("number", "template", "t", "target_temperature")]),
    "a UART that is not there": ({"modbus": {"uart": "uart2"}}, [("port", "modbus", "rs485", "")]),
    "port and id beside uart": ({"modbus": {"uart": "uart4", "port": 5, "id": None}}, []),
    "two groups of one id": ({"output_group": [{"id": "g", "outputs": ["lamp"]}, {"id": "g", "outputs": ["fan"]}]},
                             [("twice", "output_group", "g", "")]),
    "switches that set each other": ({"virtual_switch": [_flag("a", "b", "5s"), _flag("b", "a")]},
                                     [("loop", "virtual_switch", "a", "actions.on_turn_on[0]"),
                                      ("loop", "virtual_switch", "a", "actions.on_turn_off[0]")]),
    "a CAN input": ({"remote_inputs": [{"id": "r", "remote_source": "can", "device_id": "5", "input_id": "in_01"}]},
                    [("can", "remote_inputs", "r", "")]),
    "a sensor's name": ({"binary_sensor": [{"id": "b", "boneio_input": "in_06", "name": None}]},
                        [("value", "binary_sensor", "b", "name")]),
    "a cover's facade": ({"cover": [{**COVER, "facade_azimuth": 1000, "facade_min_elevation": "x"}]},
                         [("value", "cover", "c", "facade_azimuth"), ("value", "cover", "c", "facade_min_elevation")]),
    "a device's bus": ({"modbus_devices": [{"id": "m", "address": 1, "model": "sdm120", "bus": 7, "read_only": "x",
                                            "entity_visibility": {"a": 5}}]},
                       [("value", "modbus_devices", "m", "bus"), ("read_only", "modbus_devices", "m", "read_only"),
                        ("value", "modbus_devices", "m", "entity_visibility")]),
    "a block of another protocol": (
        {"remote_devices": [{"id": "esp", "name": "E", "protocol": "mqtt", "zigbee2mqtt": {}, "can": {}, "boneio_api": 5}]},
        [("value", "remote_devices", "esp", f) for f in ("can", "zigbee2mqtt", "boneio_api")]),
    "a schedule's cover": ({"schedule": [{"name": "s", "trigger": {"event": "sunset", "cover": "c"}, "actions": [GOOD]}]}, []),
    "what 1.6 knew nothing of": ({"can": {"own_network": "x"}, "mqtt": {"host": "h", "username": "u", "publish_own": 1},
                                  "output_group": [{"id": "g", "outputs": ["lamp"], "area": 5}]},
                                 [("value", "can", "", "own_network"), ("value", "mqtt", "", "publish_own"),
                                  ("value", "output_group", "g", "area")]),
    "sections of 1.7": ({"mcp": None, "native_api": "x", "cover_group": [5], "threshold": [{"id": "t"}],
                         "usage_history": {"enabled": "maybe"}},
                        [("value", "native_api", "", ""), ("value", "cover_group", "0", ""), ("value", "threshold", "t", ""),
                         ("off", "usage_history", "", "enabled")]),
    # The actions of a remote input went unchecked in 1.6.
    "a remote input's other fields": (
        _remote({**GOOD, "topic": "a", "brightness": "5", "transition": None, "delay": "soon"}),
        [("value", "remote_inputs", "r", f"{E}.{f}") for f in ("topic", "transition", "brightness", "delay")]),
    "a remote input's unknown action": (_remote(GOOD, {"action": "dance"}, "x"),
                                        [("wrong_action", "remote_inputs", "r", R),
                                         ("wrong_action", "remote_inputs", "r", "actions.single[2]")]),
    "a remote input's command": (_remote(GOOD, {**GOOD, "action_output": "BLINK"}), [("wrong_action", "remote_inputs", "r", R)]),
    "a remote input's condition": (_remote(GOOD, WRONG_CONDITION), [("wrong_action", "remote_inputs", "r", R)]),
    "a remote input's list": (_remote(GOOD, long="x"), [("value", "remote_inputs", "r", "actions.long")]),
}


@pytest.mark.parametrize("name", CASES)
def test_what_1_6_started_with(tmp_path, name):
    changed, expected = CASES[name]
    path = tmp_path / "config.yaml"
    path.write_text(f"{BONEIO}  config_version: 7\n" + yaml.safe_dump({**yaml.safe_load(REST), "cover": [COVER], **changed}))

    for start in range(3):
        config, told = _start(path)
        assert sorted(_said(told)) == sorted(expected), start
    for section in changed:
        actions = (config.get(section) or [{}])[0].get("actions") if isinstance(config.get(section), list) else None
        if section in ("event", "remote_inputs") and actions:
            assert len(actions["single"]) == 1, "the good action, or the only one without what does not read"

    if expected:
        with pytest.raises(ConfigurationException):
            load_config_from_file(str(path))


def test_what_does_not_read_is_left_out_whole_where_less_would_do_more(tmp_path):
    """An action without its condition would run where 1.6 did not run it."""
    path = tmp_path / "config.yaml"
    path.write_text(f"{BONEIO}  config_version: 7\n{REST}" + yaml.safe_dump(_remote(WRONG_CONDITION)))
    assert _start(path)[0]["remote_inputs"][0]["actions"]["single"] == []


def test_what_does_not_read_is_taken_on_the_careful_side(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(f"{BONEIO}  config_version: 7\n{REST}usage_history: {{enabled: 'no', inputs: 'no'}}\n"
                    "modbus_devices: [{id: m, address: 1, model: sdm120, read_only: 'yes'}]\n")
    config = _start(path)[0]
    assert config["modbus_devices"][0]["read_only"] is True
    assert (config["usage_history"]["enabled"], config["usage_history"]["inputs"]) == (False, False)


# ----------------------------------------------------------------- what reads, but otherwise


@pytest.mark.parametrize("written, meant", [
    ("120", 120), ('"120"', 120), ("0.5", 0.5), ("1e2", 100), ("0", 0), ("500ms", 0.5), ("2min", 120), ("'5 s'", 5)])
@pytest.mark.parametrize("form", ["{{action: output, boneio_output: fan, {field}: {value}}}",
                                  "action: output\n        boneio_output: fan\n        {field}: {value}  # tyle"])
@pytest.mark.parametrize("field", ["delay", "transition"])
def test_a_bare_delay_of_a_remote_input_stays_seconds(tmp_path, field, form, written, meant):
    """1.6 gave it to what runs the action as it was, where it is seconds; elsewhere a bare number is milliseconds."""
    path = tmp_path / "config.yaml"
    action = form.format(field=field, value=written)
    head = "id: r, remote_source: esphome_api, device_id: esp, input_id: b"
    text = (f"{BONEIO}  config_version: 7\n{REST}remote_inputs:\n  - " + head.replace(", ", "\n    ")
            + f"\n    actions:\n      single:\n      - {action}\n")
    path.write_text(text)
    for start in range(2):
        action = _start(path)[0]["remote_inputs"][0]["actions"]["single"][0]
        assert action[field].total_in_seconds == meant, start
    assert load_yaml_file(str(path))["boneio"] == {"name": "x", "device_type": "32x10a", "version": "1.1", "config_version": 12}
    assert load_config_from_file(str(path))["remote_inputs"][0]["actions"]["single"][0][field].total_in_seconds == meant

    # A file a development build of 1.7 has moved past it holds milliseconds, as the panel says.
    path.write_text(text.replace("config_version: 7", "config_version: 12"))
    if written in ("120", '"120"'):
        assert _start(path)[0]["remote_inputs"][0]["actions"]["single"][0][field].total_in_seconds == 0.12


def test_a_bare_delay_of_an_input_stays_milliseconds(tmp_path):
    """1.6 read these by its schema."""
    path = tmp_path / "config.yaml"
    path.write_text(f"{BONEIO}  config_version: 7\n" + yaml.safe_dump({**yaml.safe_load(REST), **_event({**GOOD, "delay": 500})}))
    assert _start(path)[0]["event"][0]["actions"]["single"][0]["delay"].total_in_seconds == 0.5


@pytest.mark.parametrize("version", [0, 7, 12])
def test_an_action_that_names_its_target_by_pin_goes_on(tmp_path, version):
    """As configs from before 1.0 do; 1.6 ran them."""
    path = tmp_path / "config.yaml"
    path.write_text(f"""{BONEIO}  config_version: {version}
{REST}cover: [{{id: c, open_relay: up, close_relay: down, open_time: 30s, close_time: 30s}}]
event:
- id: e
  boneio_input: in_05
  pin: P8_1
  actions:
    single:
    - action: output
      pin: fan  # lampa
    - {{action: Cover, pin: "c", action_cover: OPEN}}
    - {{action: output, pin: other, boneio_output: lamp}}
""")
    for start in range(2):
        config, told = _start(path)
        actions = config["event"][0]["actions"]["single"]
        assert [a.get("boneio_output") or a.get("boneio_cover") for a in actions] == ["fan", "c", "lamp"] and told == [], start
    if version < 12:
        assert "      boneio_output: fan  # lampa\n" in path.read_text()


@pytest.mark.parametrize("pin", ["12", "[fan]", "{a: 1}", "true"])
@pytest.mark.parametrize("version", [7, 12])
def test_a_pin_that_is_no_text_is_no_target(tmp_path, version, pin):
    """1.6 stopped at it; the action is left out like any other that names no output."""
    path = tmp_path / "config.yaml"
    path.write_text(f"{BONEIO}  config_version: {version}\n{REST}"
                    f"event: [{{id: e, boneio_input: in_05, actions: {{single: [{{action: output, pin: {pin}}}]}}}}]\n")
    config, told = _start(path)
    assert config["event"][0]["actions"]["single"] == []
    # The update takes out what never ran and says so in the log; later it is a mistake.
    assert _said(told) == ([] if version < 8 else [("action", "event", "e", E)])


def test_a_file_without_a_version_is_rewritten_for_a_pin_alone(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(f"{BONEIO}{REST}event:\n- id: e\n  boneio_input: in_05\n  actions:\n    single:\n"
                    "    - action: output\n      pin: fan\n")
    assert _start(path)[0]["event"][0]["actions"]["single"][0]["boneio_output"] == "fan"
    text = path.read_text()
    assert "pin: fan" not in text and "      boneio_output: fan\n" in text and "config_version: 12" in text


@pytest.mark.parametrize("line", ["5: x", "on: x", "~: x", "5: x\nabc: y", "logger: {logs: {5: debug}}"])
def test_a_key_that_is_no_text(tmp_path, line):
    path = tmp_path / "config.yaml"
    path.write_text(f"{BONEIO}  config_version: 7\n{REST}{line}\n")
    assert _start(path) and load_config_from_file(str(path))["output"]


@pytest.mark.parametrize("changed", [
    _event({**GOOD, "delay": "soon"}), _event({**GOOD, "brightness": 300}), {"cover": [{**COVER, "open_time": "soon"}]},
    {"virtual_switch": [_flag("a", "a")]}, {"client_permissions": {"boneio_black": {"control": "no"}}},
])
def test_what_1_6_refused_is_refused(tmp_path, changed):
    """And so are permissions that do not read, though 1.6 did not know them: the default may allow more."""
    path = tmp_path / "config.yaml"
    path.write_text(f"{BONEIO}  config_version: 7\n" + yaml.safe_dump({**yaml.safe_load(REST), **changed}))
    with pytest.raises(ConfigurationException):
        _start(path)


def test_the_panel_has_words_for_every_kind():
    for language in ("en", "pl"):
        texts = Path(__file__).parents[4] / f"frontend/src/locales/{language}/common.json"
        assert json.loads(texts.read_text(encoding="utf-8"))["system_update"]["config_left_out"].keys() == at_start._SAID.keys()


def test_a_section_with_something_left_out_keeps_its_secrets_out_of_the_cache(tmp_path):
    (tmp_path / "secrets.yaml").write_text("broker: hunter2\n")
    path = tmp_path / "config.yaml"
    path.write_text(f"{BONEIO}  config_version: 12\n{REST}mqtt: {{host: h, username: u, password: !secret broker, port: true}}\n")
    assert [_start(path)[0]["mqtt"]["password"] for _ in range(2)] == ["hunter2"] * 2
    caches = [file for file in tmp_path.iterdir() if "cache" in file.name]
    assert caches and all(b"hunter2" not in file.read_bytes() for file in caches)

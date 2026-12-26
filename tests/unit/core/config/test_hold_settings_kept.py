"""What the panel sets for a long press is there after a start too, not only until one."""

from __future__ import annotations

import pytest
import yaml

from boneio.core.config.config_helper import ConfigHelper
from boneio.core.config.yaml_util import (
    load_config_from_file,
    load_config_from_string,
    section_as_started,
    validate_section,
)

HEAD = "boneio: {name: black, device_type: 32x10a, version: '1.1', config_version: 12}\n"
LONG = "{action: output, boneio_output: lamp, min_duration: %s, max_duration: 6000}"


@pytest.mark.parametrize("written", ["3000", "3s"])
@pytest.mark.parametrize(("section", "entry"), [
    ("event", "{id: btn, boneio_input: in_01, actions: {long: [%s]}}"),
    ("remote_inputs", "{id: btn, remote_source: mqtt, device_id: peer, input_id: in_01, mode: event, actions: {long: [%s]}}"),
])
def test_a_hold_time_of_an_action_is_kept(section, entry, written):
    config = load_config_from_string(f"{HEAD}{section}: [{entry % (LONG % written)}]")
    (action,) = config[section][0]["actions"]["long"]
    assert (action["min_duration"], action["max_duration"]) == (3000, 6000)


def test_the_sequences_a_remote_input_sends_are_kept():
    config = load_config_from_string(
        f"{HEAD}remote_inputs: [{{id: btn, remote_source: mqtt, device_id: peer, input_id: in_01, mode: event, "
        "mqtt_sequences: {double_then_long: true}}]"
    )
    assert config["remote_inputs"][0]["mqtt_sequences"]["double_then_long"] is True


#: What a file may hold there from before these fields were read, and a start went over.
HOLD_JUNK = [None, "abc", "1,5s", True, {"seconds": 3}, [], -5, "-1s", float("nan"), float("inf")]
SEQUENCE_JUNK = [None, [], True, {"double_then_long": "true"}, {"double_then_long": 1}]

REMOTE = {"id": "btn", "remote_source": "mqtt", "device_id": "peer", "input_id": "in_01", "mode": "event"}


def _held(field: str, value) -> list[tuple[str, dict, str]]:
    """(section, its entry, where the value is) for each section with actions."""
    action = {"action": "mqtt", "topic": "t", "action_mqtt_msg": "m", field: value}
    trigger = {"type": "time", "at": "23:00"}
    return [
        ("event", {"id": "btn", "boneio_input": "in_01", "actions": {"long": [dict(action)]}}, f"actions.long[0].{field}"),
        ("binary_sensor", {"id": "btn", "boneio_input": "in_01", "actions": {"pressed": [dict(action)]}},
         f"actions.pressed[0].{field}"),
        ("remote_inputs", {**REMOTE, "actions": {"long": [dict(action)]}}, f"actions.long[0].{field}"),
        ("virtual_switch", {"id": "btn", "name": "B", "actions": {"on_turn_on": [dict(action)]}},
         f"actions.on_turn_on[0].{field}"),
        ("threshold", {"id": "btn", "sensor_id": "s", "above": 1, "actions": {"pressed": [dict(action)]}},
         f"actions.pressed[0].{field}"),
        ("schedule", {"id": "btn", "name": "B", "trigger": trigger, "actions": [dict(action)]}, f"actions[0].{field}"),
    ]


CASES = [
    *[case for field in ("min_duration", "max_duration") for value in HOLD_JUNK for case in _held(field, value)],
    *[("remote_inputs", {**REMOTE, "mqtt_sequences": value}, "mqtt_sequences") for value in SEQUENCE_JUNK],
]


def _find(value, field: str):
    """Every value of ``field`` anywhere in ``value``."""
    if isinstance(value, dict):
        yield from (v for k, v in value.items() if k == field)
    for inner in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
        yield from _find(inner, field)


@pytest.mark.parametrize(("section", "entry", "where"), CASES, ids=lambda v: repr(v)[:60])
def test_a_value_that_cannot_be_read_does_not_stop_a_start(tmp_path, caplog, section, entry, where):
    path = tmp_path / "config.yaml"
    path.write_text(HEAD + yaml.safe_dump({section: [entry]}), encoding="utf-8")
    field = where.rpartition(".")[2]

    (started,) = load_config_from_file(str(path))[section]
    assert started["id"] == "btn" and all(v in (None, {}) or v == {
        "double_then_long": False, "single_then_long": False, "double_then_single": False} for v in _find(started, field))
    (warned,) = [r.getMessage() for r in caplog.records if "left out" in r.getMessage()]
    assert f"{section} 'btn'" in warned and where in warned

    # As the reload of a saved section reads it.
    caplog.clear()
    helper = ConfigHelper(name="b", serial_override="blk0001", config_file_path=str(path))
    problems: list[str] = []
    (again,) = section_as_started(helper.reload_config(), section, problems)
    (problem,) = problems
    assert where in problem and again == started
    assert len([r for r in caplog.records if "left out" in r.getMessage()]) == 1


@pytest.mark.parametrize(("section", "entry", "where"), CASES, ids=lambda v: repr(v)[:60])
def test_a_save_refuses_what_it_cannot_read_and_takes_a_null_for_nothing(section, entry, where):
    field = where.rpartition(".")[2]
    (value,) = _find(entry, field)
    errors = validate_section(section, [entry], {"name": "b", "device_type": "32x10a", "version": "1.1"})
    if value is None:
        assert errors == []
    else:
        assert errors and field in " ".join(errors)

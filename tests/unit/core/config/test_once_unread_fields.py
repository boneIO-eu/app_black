"""Fields that nothing read for a while: a file may hold anything there, and a start goes over it."""

from __future__ import annotations

import pytest
import yaml

from boneio.core.config.config_helper import ConfigHelper
from boneio.core.config.yaml_util import load_config_from_file, section_as_started, validate_section

BOARD = {"name": "black", "device_type": "32x10a", "version": "1.1"}
ALARM = {"id": "home", "platform": "alarm_control_panel"}
GARDEN = {"id": "yard", "zones": [{"id": "z", "valve_id": "v", "run_duration": "5min"}]}
JUNK = [
    *[("template", {**ALARM, "allow_frontend_control": value}) for value in ("true", 1, 0, "off", [], {"a": 1})],
    *[(section, {**entry, "area": value}) for section, entry in (("irrigation", GARDEN), ("template", ALARM))
      for value in (7, True, [], {"a": 1})],
]


def _read(tmp_path, section: str, entry: dict) -> tuple[dict, dict, list[str]]:
    """The entry as a start and as a reload read it, and what the reload reports."""
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"boneio": {**BOARD, "config_version": 12}, section: [entry]}), encoding="utf-8")
    (started,) = load_config_from_file(str(path))[section]
    problems: list[str] = []
    helper = ConfigHelper(name="b", serial_override="blk0001", config_file_path=str(path))
    (again,) = section_as_started(helper.reload_config(), section, problems)
    return started, again, problems


@pytest.mark.parametrize(("section", "entry"), JUNK, ids=repr)
def test_an_odd_value_stops_neither_a_start_nor_a_reload_and_a_save_refuses_it(tmp_path, caplog, section, entry):
    started, again, problems = _read(tmp_path, section, entry)
    said = f"{section} '{entry['id']}', {list(entry)[-1]}: it does not read and is left out"
    assert started == again and problems == [said]
    assert started.get("allow_frontend_control", False) is False and started.get("area") is None
    field = list(entry)[-1]
    warned = [r.getMessage() for r in caplog.records if "left out" in r.getMessage()]
    assert warned == [f"config.yaml: {said}"] * 2  # the start's and the reload's
    assert field in " ".join(validate_section(section, [entry], BOARD))


@pytest.mark.parametrize(("section", "entry", "field", "value"), [
    ("template", {**ALARM, "allow_frontend_control": True}, "allow_frontend_control", True),
    ("irrigation", {**GARDEN, "area": "garden"}, "area", "garden"),
    ("irrigation", {**GARDEN, "area": None}, "area", None),
    ("template", {**ALARM, "area": "hall"}, "area", "hall"),
    ("template", {**ALARM, "area": None}, "area", None),
])
def test_what_reads_is_there_after_a_start_and_a_save(tmp_path, caplog, section, entry, field, value):
    started, again, problems = _read(tmp_path, section, entry)
    assert started.get(field) == again.get(field) == value and problems == []
    assert "left out" not in caplog.text and validate_section(section, [entry], BOARD) == []

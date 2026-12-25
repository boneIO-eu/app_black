"""Editing single entries of a section leaves every other byte of the file alone."""

from __future__ import annotations

import pytest

from boneio.core.config.yaml_patch import YamlPatchError, edit_entries
from boneio.core.config.yaml_util import edit_section_entries, load_yaml_file, read_section

FILE = """\
# Dom, zażółć gęślą jaźń
boneio:
  name: test   # the name

output:
  # Parter
  - id: lamp   # ąę
    name: "Żarówka"  # quoted by hand
    # why this one is short
    momentary_turn_on: 4h
    boneio_output: OUT_01

  # Pump, do not touch
  - {id: pump, name: 'Pompa', boneio_output: OUT_02}  # z
  -
    id: heater
    boneio_output: OUT_03
    name: !secret heater_name
    note: |
      # not a comment
      text

  # after the last one

# Areas
areas: !include areas.yaml
event: []
location:
  latitude: !secret lat
  longitude: 21.0  # east
"""
AREAS = "# rooms\n- id: kitchen\n  name: Kuchnia\n# upstairs\n- id: hall\n  name: Hol"


@pytest.fixture
def config(tmp_path):
    (tmp_path / "areas.yaml").write_bytes(AREAS.encode())
    (tmp_path / "secrets.yaml").write_text('heater_name: Piec\nlat: "52.1"\n', encoding="utf-8")
    path = tmp_path / "config.yaml"
    path.write_bytes(FILE.encode())
    return path


def _read(path) -> str:
    return path.read_bytes().decode("utf-8")


@pytest.mark.parametrize(("index", "fields", "old", "new"), [
    # A scalar keeps the comment beside it and its neighbours.
    (0, {"name": "Lampa"}, 'name: "Żarówka"  # quoted by hand', "name: Lampa  # quoted by hand"),
    (0, {"momentary_turn_on": None}, "    momentary_turn_on: 4h\n", ""),
    (0, {"boneio_output": None}, "    boneio_output: OUT_01\n", ""),
    # The first field of an entry, which stands behind the dash.
    (0, {"id": None}, '- id: lamp   # ąę\n    name: "Ż', '- name: "Ż'),
    (0, {"area": "hall"}, "    boneio_output: OUT_01\n", "    boneio_output: OUT_01\n    area: hall\n"),
    (0, {"boneio_output": "OUT_09", "area": "ON"}, "    boneio_output: OUT_01\n",
     "    boneio_output: OUT_09\n    area: 'ON'\n"),
    (0, {"momentary_turn_on": {"a": ["x", {"b": 1}]}}, "momentary_turn_on: 4h",
     "momentary_turn_on:\n      a:\n      - x\n      - b: 1"),
    # An entry written on one line stays on one line.
    (1, {"name": "Pompa, nowa", "area": "hall"}, "{id: pump, name: 'Pompa', boneio_output: OUT_02}",
     "{id: pump, name: 'Pompa, nowa', boneio_output: OUT_02, area: hall}"),
    (1, {"name": None}, ", name: 'Pompa'", ""),
    (2, {"note": "short"}, "note: |\n      # not a comment\n      text\n", "note: short\n"),
    (2, {"area": "hall"}, "      text\n", "      text\n    area: hall\n"),
])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_a_field_is_changed_and_nothing_else(config, index, fields, old, new, newline):
    assert FILE.count(old) == 1
    config.write_bytes(FILE.replace("\n", newline).encode())
    edit_entries(config, "output", {index: fields}, set(), [])
    assert _read(config) == FILE.replace(old, new).replace("\n", newline)


def test_an_entry_goes_with_the_comment_right_above_it(config):
    edit_entries(config, "output", {}, {1}, [])
    assert _read(config) == FILE.replace(
        "  # Pump, do not touch\n  - {id: pump, name: 'Pompa', boneio_output: OUT_02}  # z\n", "")


def test_a_comment_of_the_entry_before_stays(config):
    text = FILE.replace("  # Pump, do not touch\n", "    # still about the lamp\n")
    config.write_text(text, encoding="utf-8")
    edit_entries(config, "output", {}, {1}, [])
    assert _read(config) == text.replace("  - {id: pump, name: 'Pompa', boneio_output: OUT_02}  # z\n", "")


def test_new_entries_go_after_the_last_one(config):
    edit_entries(config, "output", {}, set(), [{"id": "a", "name": "Ą"}, {"id": "b"}])
    assert _read(config) == FILE.replace("      text\n", "      text\n  - id: a\n    name: Ą\n  - id: b\n")


def test_everything_in_one_go(config):
    edit_entries(config, "output", {0: {"name": "L"}}, {1, 2}, [{"id": "new"}])
    assert load_yaml_file(str(config))["output"] == [
        {"id": "lamp", "name": "L", "momentary_turn_on": "4h", "boneio_output": "OUT_01"}, {"id": "new"}]
    assert "# after the last one\n\n# Areas\n" in _read(config)


def test_an_included_section_changes_in_its_own_file(config):
    areas = config.parent / "areas.yaml"
    edit_entries(config, "areas", {1: {"name": "Korytarz"}}, set(), [{"id": "attic", "name": "Strych"}])
    assert _read(config) == FILE
    assert _read(areas) == AREAS.replace("Hol", "Korytarz") + "\n- id: attic\n  name: Strych"
    edit_entries(config, "areas", {}, {0, 1, 2}, [])
    assert load_yaml_file(str(config))["areas"] == [] and _read(config) == FILE


@pytest.mark.parametrize("was", ["event: []", "event:", "event:  # none yet", "event: []  # none yet"])
def test_an_empty_section_gets_its_first_entry_and_loses_its_last(config, was):
    config.write_text(FILE.replace("event: []", was), encoding="utf-8")
    edit_entries(config, "event", {}, set(), [{"id": "in1", "pin": "P8_1"}])
    assert load_yaml_file(str(config))["event"] == [{"id": "in1", "pin": "P8_1"}]
    assert ("# none yet" in was) == ("# none yet" in _read(config))
    edit_entries(config, "event", {}, {0}, [])
    # A bare "event:" would read as null, not as an empty list.
    assert load_yaml_file(str(config))["event"] == []
    assert "\n# Areas\n" in _read(config) and "longitude: 21.0  # east\n" in _read(config)


def test_a_missing_section_is_added_at_the_end(config):
    config.write_text(FILE.rstrip("\n"), encoding="utf-8")
    edit_entries(config, "cover", {}, set(), [{"id": "c1"}])
    assert _read(config).startswith(FILE) and load_yaml_file(str(config))["cover"] == [{"id": "c1"}]
    edit_entries(config, "oled", {None: {"enabled": True}}, set(), [])
    assert load_yaml_file(str(config))["oled"] == {"enabled": True}


def test_a_single_block_section(config):
    edit_entries(config, "location", {None: {"longitude": 20.5, "elevation": 90}}, set(), [])
    assert _read(config) == FILE.replace("longitude: 21.0  # east\n", "longitude: 20.5  # east\n  elevation: 90\n")
    edit_entries(config, "location", {None: {"longitude": None, "elevation": None, "latitude": None}}, set(), [])
    assert load_yaml_file(str(config))["location"] == {}


@pytest.mark.parametrize("output", [
    "output: [{id: a, name: A}]\n",
    "output:\n- &one\n  id: a\n  name: A\n- *one\n",
    "output:\n- &one\n  id: a\n  name: A\ncover:\n- x: *one\n",
    "output: &all\n- id: a\ncover: {x: *all}\n",
    "output:\n- id: a\n  name: &n A\n- id: b\n  name: *n\n",
    "output: !include_dir_list outputs\n",
    "output:\n- !include one.yaml\n",
])
def test_what_cannot_be_changed_safely_is_refused_and_left(tmp_path, output):
    path = tmp_path / "config.yaml"
    path.write_text(output, encoding="utf-8")
    with pytest.raises(YamlPatchError):
        edit_entries(path, "output", {0: {"name": "B"}}, set(), [])
    assert _read(path) == output


def test_an_edit_of_something_else_than_what_was_read_is_not_made(config):
    path = str(config)
    seen, held = read_section(path, "output")
    config.write_text(FILE.replace("momentary_turn_on: 4h", "momentary_turn_on: 5h"), encoding="utf-8")
    assert edit_section_entries(path, "output", seen, held, {0: {"name": "L"}}, set(), []) is False
    assert "Żarówka" in _read(config)
    # Another section may have changed.
    seen, held = read_section(path, "output")
    config.write_text(_read(config).replace("21.0", "22.0"), encoding="utf-8")
    assert edit_section_entries(path, "output", seen, held, {0: {"name": "L"}}, set(), []) is True
    assert "longitude: 22.0" in _read(config) and "name: L " in _read(config)


def test_a_refused_edit_leaves_the_secrets_too(config):
    path, secrets = str(config), config.parent / "secrets.yaml"
    config.write_text(FILE.replace("name: !secret heater_name", "name: &n !secret heater_name")
                      + "x: *n\n", encoding="utf-8")
    before = secrets.read_text(encoding="utf-8")
    seen, held = read_section(path, "output")
    with pytest.raises(YamlPatchError):
        edit_section_entries(path, "output", seen, held, {2: {"name": "Kocioł"}}, set(), [])
    assert secrets.read_text(encoding="utf-8") == before


def test_a_secret_named_in_a_changed_field_is_not_written_out(config):
    path = str(config)
    actions = [{"topic": "x"}, {"topic": "Piec"}]
    config.write_text(FILE.replace("    note: |\n      # not a comment\n      text\n",
                                   "    list:\n    - topic: y\n    - topic: !secret heater_name\n"), encoding="utf-8")
    seen, held = read_section(path, "output")
    assert edit_section_entries(path, "output", seen, held, {2: {"list": actions}}, set(), [])
    assert _read(config).count("!secret heater_name") == 2 and "Piec" not in _read(config)
    assert load_yaml_file(path)["output"][2]["list"] == actions
    # The coordinate kept in secrets.yaml is changed there.
    seen, held = read_section(path, "location")
    assert edit_section_entries(path, "location", seen, held, {None: {"latitude": "50.5"}}, set(), [])
    assert "latitude: !secret lat\n" in _read(config) and load_yaml_file(path)["location"]["latitude"] == "50.5"

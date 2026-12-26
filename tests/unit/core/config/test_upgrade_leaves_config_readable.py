"""An upgrade edits files people wrote by hand: whatever their form, they load afterwards and say the same."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from boneio.core.config import migrations
from boneio.core.config.migrations import CURRENT_SCHEMA_VERSION as NOW
from boneio.core.config.yaml_util import (
    edit_config_section,
    load_config_from_file,
    load_yaml_file,
    update_config_section,
)

REST = "output:\n- id: lamp\n  boneio_output: out_01\n  output_type: light\n"
BONEIO = {"name": "czarny", "device_type": "32x10a", "version": "1.0"}

#: How the section may be written -> config.yaml, and an included file where there is one.
FORMS = {
    "block": ("boneio:\n  name: czarny\n  device_type: 32x10a\n  version: '1.0'\n" + REST, None),
    "last, no final newline": (REST + "boneio:\n  name: czarny\n  device_type: 32x10a\n  version: '1.0'", None),
    "with the version": ("boneio:\n  name: czarny\n  config_version: 3 # stara\n  device_type: 32x10a\n  version: '1.0'\n" + REST, None),
    "version in quotes": ("boneio:\n  name: czarny\n  'config_version': 3\n  device_type: 32x10a\n  version: '1.0'\n" + REST, None),
    "comments and blank lines": (
        "# żółw\nboneio: # to jest sterownik\n\n# obok\n  # nazwa: ż\n  name: czarny\n  device_type: 32x10a\n\n  version: '1.0'\n\n# wyjścia\n"
        + REST, None),
    "odd indentation": ("boneio:\n     name: czarny\n     device_type: 32x10a\n     version: '1.0'\n" + REST, None),
    "one space": ("boneio:\n name: czarny\n device_type: 32x10a\n version: '1.0'\n" + REST, None),
    "tabs after the values": ("boneio:\t\n  name:\tczarny\t\n  device_type: 32x10a\n  version: '1.0'\t# x\n" + REST, None),
    "CRLF": (("boneio:\n  name: czarny\n  device_type: 32x10a\n  version: '1.0'\n" + REST).replace("\n", "\r\n"), None),
    "one line": ("boneio: {name: czarny, device_type: 32x10a, version: '1.0'}\n" + REST, None),
    "one line with the version": ("boneio: {name: czarny, config_version: 3, device_type: 32x10a, version: '1.0'} # x\n" + REST, None),
    "braces on several lines": (
        "boneio: {\n  name: czarny, # ż\n  device_type: 32x10a,\n  version: '1.0',\n}\n" + REST, None),
    "quoted key": ("\"boneio\":\n  name: czarny\n  device_type: 32x10a\n  version: '1.0'\n" + REST, None),
    "space before the colon": ("boneio :\n  name: czarny\n  device_type: 32x10a\n  version: '1.0'\n" + REST, None),
    "document marks": ("---\nboneio:\n  name: czarny\n  device_type: 32x10a\n  version: '1.0'\n" + REST + "...\n", None),
    "anchored": ("boneio: &b\n  name: czarny\n  device_type: 32x10a\n  version: '1.0'\n" + REST, None),
    "a longer name before it": ("boneio_extra: 1\nboneio:\n  name: czarny\n  device_type: 32x10a\n  version: '1.0'\n" + REST, None),
    "a file of its own": ("boneio: !include b.yaml # ż\n" + REST, "name: czarny\ndevice_type: 32x10a\nversion: '1.0'\n"),
    "a file of its own with the version": (
        "boneio: !include b.yaml\n" + REST, "name: czarny\nconfig_version: 3\ndevice_type: 32x10a\nversion: '1.0'"),
    "a file of its own on one line": ("boneio: !include b.yaml\n" + REST, "{name: czarny, device_type: 32x10a, version: '1.0'}"),
}
#: Without the board: only what holds the version is written differently.
EMPTY = {
    "empty": "boneio:\n" + REST,
    "empty, with a comment": "boneio:   # nic\n" + REST,
    "empty and last": REST + "boneio:",
    "null": "boneio: ~\n" + REST,
    "empty braces": "boneio: {}\n" + REST,
    "none": REST,
    "none, no final newline": REST.rstrip("\n"),
    "none, document marks": "---\n" + REST + "...\n",
    "none, a comment last": REST + "# koniec",
    "none, all on one line": "{output: [{id: lamp, boneio_output: out_01, output_type: light}]}",
    "all on one line": "{output: [{id: lamp, boneio_output: out_01, output_type: light}], boneio: {name: x}}",
}


def _write(folder: Path, text: str, included: str | None = None) -> str:
    (folder / "config.yaml").write_bytes(text.encode())
    if included is not None:
        (folder / "b.yaml").write_bytes(included.encode())
    return str(folder / "config.yaml")


def _untouched(text: str) -> list[str]:
    """The lines that have nothing to do with the version."""
    return [line for line in text.splitlines() if "config_version" not in line and "boneio" not in line and line.strip()]


@pytest.mark.parametrize("form", FORMS)
def test_the_version_is_stamped_whatever_the_form(tmp_path, form):
    text, included = FORMS[form]
    path = _write(tmp_path, text, included)
    before = load_yaml_file(path)

    assert load_config_from_file(path)["boneio"]["config_version"] == NOW

    after = load_yaml_file(path)
    assert after == {**before, "boneio": {**BONEIO, "config_version": NOW}}
    assert load_config_from_file(path)["boneio"]["name"] == "czarny"  # the next start
    now = (tmp_path / "config.yaml").read_bytes().decode()
    assert _untouched(now.replace(f", config_version: {NOW}", "")) == _untouched(text)
    assert ("\r\n" in now) is ("\r\n" in text) and now.count("\r\n") in (0, now.count("\n"))


@pytest.mark.parametrize("form", EMPTY)
def test_the_version_is_stamped_where_the_section_is_empty_or_missing(tmp_path, form):
    path = _write(tmp_path, EMPTY[form])
    before = load_yaml_file(path)

    assert migrations.run_migrations(load_yaml_file(path), config_file=path)[1] == NOW

    after = load_yaml_file(path)
    assert after == {**before, "boneio": {**(before.get("boneio") or {}), "config_version": NOW}}


@pytest.mark.parametrize("text", [
    "x: &b {name: czarny, device_type: 32x10a, version: '1.0'}\nboneio: *b\n" + REST,  # stands elsewhere, for more than this
    "boneio:\n  config_version: &v 3\n  name: czarny\n  device_type: 32x10a\n  version: '1.0'\nx: *v\n" + REST,
])
def test_a_form_that_cannot_be_edited_stays_and_the_start_goes_on(tmp_path, caplog, text):
    path = _write(tmp_path, text)
    for _ in range(2):  # as at every start
        caplog.clear()
        config = load_config_from_file(path)
        assert config["boneio"]["config_version"] == NOW and config["output"][0]["id"] == "lamp"
        assert Path(path).read_bytes().decode() == text
        assert len([r for r in caplog.records if "config_version" in r.getMessage() and r.levelname == "WARNING"]) == 1


#: (version it is at, config.yaml, what the next start has to find there or None for "as migrated in memory")
OLD = {
    "v1 block": (0, "web:\n  nginx_proxy_port: 8091 # x\n  port: 8090\n"),
    "v1 one line": (0, "web: {nginx_proxy_port: 8091, port: 8090}\n"),
    "v2 one line": (1, "event: [{id: a, boneio_input: in_01, actions: {single: [{action: output, boneio_output: lamp, transition: 2}]}}]\n"),
    "v2 zero": (1, "event:\n- id: a\n  boneio_input: in_01\n  actions:\n    single:\n    - action: output\n      boneio_output: lamp\n      transition: 0\n"),
    "v2 braces on several lines": (
        1, "event:\n- id: a\n  boneio_input: in_01\n  actions:\n    single:\n    - {action: output, boneio_output: lamp,\n"
           "       transition: 0\n      }\n"),
    "v4": (3, "remote_devices:\n- id: w\n  name: W\n  protocol: wled\n  wled:\n    host: 1.2.3.4\n    effects:\n    # pierwszy\n    - {id: 0, name: Solid}\n\n"
              "    - id: 1\n      name: Blink\n    port: 80\n"),
    "v5": (4, "oled:\n  enabled: true\n  screens: [ina219, cpu]\n"),
    "v6 braces on several lines": (
        5, "event:\n- {id: a, boneio_input: in_01,\n   gpio_mode: gpio}\n- id: b\n  boneio_input: in_02\n  gpio_mode: gpio\n"),
    "v7 braces on several lines": (6, "mqtt: {\n  host: h,\n  password: p,\n  username: u,\n}\n"),
    "v7 anchored": (6, "mqtt:\n  host: h\n  username: u\n  password: &p tajne\nx: *p\n"),
    "v8 one line": (7, "event: [{id: a, boneio_input: in_01, actions: {single: [{action: mqtt, topic: t}, {action: output, boneio_output: lamp}]}}]\n"),
    "v9 one line": (8, "modbus: {uart: uart4, baudrate: 9600}\n"),
    "v12 one line": (11, "mqtt: {host: h, ha_discovery: {enabled: false}}\n"),
}


@pytest.mark.parametrize("form", OLD)
def test_every_migration_leaves_what_the_next_start_reads_the_same(tmp_path, form):
    version, text = OLD[form]
    path = _write(tmp_path, f"boneio:\n  name: x\n  config_version: {version}\n  device_type: 32x10a\n  version: '1.0'\n{REST}{text}")

    first = load_config_from_file(path)
    again = load_config_from_file(path)

    assert again == first
    assert first["output"][0]["id"] == "lamp"


def test_a_secrets_file_that_cannot_take_the_password_stays(tmp_path):
    path = _write(tmp_path, "boneio:\n  name: x\n  config_version: 6\nmqtt:\n  host: h\n  password: tajne\n")
    (tmp_path / "secrets.yaml").write_text("{wifi: a}\n", encoding="utf-8")
    assert load_config_from_file(path)["mqtt"]["password"] == "tajne"
    assert (tmp_path / "secrets.yaml").read_text(encoding="utf-8") == "{wifi: a}\n"
    assert load_config_from_file(path)["mqtt"]["password"] == "tajne"


MODEL = "id: a\n    platform: thermostat\n"


@pytest.mark.parametrize(("text", "comments"), [
    ("template: [\n  {id: a, platform: thermostat}\n]\n", []),
    ("template: [{id: a, platform: thermostat}] # x\n", []),
    ("template:\n  - " + MODEL + "# drugi: ż\n  - id: b\n    platform: thermostat\n\n#  - id: stary\n  - id: c\n",
     ["# drugi: ż", "#  - id: stary"]),
    ("template:\n# pierwszy\n  - " + MODEL + "\n# wyjścia\n", ["# pierwszy"]),
    ("'template':\n- id: a\n  platform: thermostat\n", []),
    ("template :\n- id: a\n  platform: thermostat\n", []),
    ("template: &t\n- id: a\n  platform: thermostat\n", []),
    ("template:\n", []),
])
@pytest.mark.parametrize("last", [False, True])
def test_a_section_save_takes_the_whole_section_and_keeps_the_comments(tmp_path, text, comments, last):
    """The start hashes alarm codes through it."""
    head = f"boneio:\n  name: x\n  config_version: {NOW}\n# szablony\n"
    path = _write(tmp_path, head + (REST + text if last else text + REST))
    wanted = {**load_yaml_file(path), "template": [{"id": "n", "platform": "thermostat"}]}

    assert update_config_section(path, "template", copy.deepcopy(wanted["template"]))["status"] == "success"

    assert load_yaml_file(path) == wanted
    now = Path(path).read_text(encoding="utf-8").splitlines()
    margin = [line for line in now if line.startswith("#")]
    outer = [line for line in text.splitlines() if line.startswith("#") and line not in comments]
    assert margin == ["# szablony", *comments, *outer]
    assert comments == now[now.index("template:") - len(comments) : now.index("template:")]


def test_a_save_that_would_leave_an_alias_without_its_anchor_says_which(tmp_path):
    path = _write(tmp_path, "output: &moje\n- id: a\nx:\n  y: *moje\n")
    before = Path(path).read_bytes()
    answer = update_config_section(path, "output", [{"id": "b"}])
    assert answer["status"] == "error" and Path(path).read_bytes() == before
    assert "'output'" in answer["message"] and "&moje" in answer["message"] and "line " in answer["message"]
    assert update_config_section(path, "x", {"y": 1})["status"] == "success"  # the alias itself may go
    assert load_yaml_file(path) == {"output": [{"id": "a"}], "x": {"y": 1}}


def test_a_section_added_to_a_file_on_one_line_leaves_it_readable(tmp_path):
    path = _write(tmp_path, "{boneio: {name: x}}")
    answer = update_config_section(path, "output", [{"id": "a"}])
    assert answer["status"] == "error" and "on one line" in answer["message"]
    assert "on one line" in update_config_section(path, "boneio", {"name": "y"})["message"]
    assert load_yaml_file(path) == {"boneio": {"name": "x"}}
    assert edit_config_section(path, lambda config: (None, None))[0] is None


def test_a_number_that_is_none_does_not_stop_a_save(tmp_path):
    path = _write(tmp_path, "x: .nan\noutput:\n- id: a\n")
    assert update_config_section(path, "output", [{"id": "b"}])["status"] == "success"
    assert load_yaml_file(path)["output"] == [{"id": "b"}]

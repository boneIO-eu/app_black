"""Tests for Migration v10: a boneIO Black 1.1 gets its buzzer as an output."""

from __future__ import annotations

from boneio.core.config.migrations import CURRENT_SCHEMA_VERSION, _has_legacy_fields, run_migrations
from boneio.core.config.migrations.v10_buzzer import BUZZER, _persist, migrate_v10_buzzer
from boneio.core.config.yaml_util import load_config_from_file, load_yaml_file

OUT = [{"name": "OUT 01", "boneio_output": "OUT_01", "output_type": "light"}]


def _doc(version="1.1", outputs=None):
    return {"boneio": {"version": version}, "output": list(OUT if outputs is None else outputs)}


def test_a_1_1_config_gets_the_buzzer_last():
    assert migrate_v10_buzzer(_doc())["output"] == [*OUT, BUZZER]
    assert migrate_v10_buzzer(_doc(version=1.1))["output"] == [*OUT, BUZZER]  # unquoted in YAML


def test_other_revisions_are_left_alone():
    for version in ("1.0", "0.8"):
        assert migrate_v10_buzzer(_doc(version))["output"] == OUT


def test_a_config_that_has_a_buzzer_is_left_alone():
    for own in ({"name": "Dzwonek", "boneio_output": "BUZZER"}, {"id": "buzzer", "boneio_output": "OUT_02"}):
        assert migrate_v10_buzzer(_doc(outputs=[own]))["output"] == [own]


def test_a_config_without_outputs_is_left_alone():
    assert migrate_v10_buzzer({"boneio": {"version": "1.1"}}) == {"boneio": {"version": "1.1"}}


def test_an_unversioned_1_1_config_is_migrated():
    assert _has_legacy_fields(_doc())
    assert not _has_legacy_fields(_doc(outputs=[*OUT, BUZZER]))


BONEIO = "boneio:\n  name: test\n  config_version: 9\n  version: 1.1\n  device_type: 32x10A\n"
OUTPUT_FILE = "# config to Relay board 32x10\n- name: OUT 01\n  boneio_output: OUT_01\n  output_type: light\n# the end"


def test_an_included_output_file_gets_the_entry(tmp_path):
    (tmp_path / "config.yaml").write_text(BONEIO + "output: !include output.yaml\n")
    (tmp_path / "output.yaml").write_text(OUTPUT_FILE)
    _persist(str(tmp_path / "config.yaml"))
    text = (tmp_path / "output.yaml").read_text()
    assert text.startswith("# config to Relay board 32x10\n- name: OUT 01\n")
    assert "  output_type: light\n\n- name: Buzzer\n  boneio_output: buzzer\n" in text
    assert text.endswith("restore_state: false\n# the end")
    assert load_yaml_file(str(tmp_path / "config.yaml"))["output"] == [*OUT, BUZZER]
    assert (tmp_path / "backups" / "output.yaml.pre-v10").read_text() == OUTPUT_FILE


def test_an_inline_list_keeps_its_indent(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(BONEIO + "output:\n  - name: OUT 01\n    boneio_output: OUT_01\n    output_type: light\n\nlogger:\n  default: info\n")
    _persist(str(config))
    doc = load_yaml_file(str(config))
    assert doc["output"] == [*OUT, BUZZER]
    assert doc["logger"] == {"default": "info"}


def test_a_flow_style_list_is_left_alone(tmp_path):
    config = tmp_path / "config.yaml"
    original = BONEIO + "output: [{name: OUT 01, boneio_output: OUT_01, output_type: light}]\n"
    config.write_text(original)
    _persist(str(config))
    assert config.read_text() == original


def test_a_1_1_controller_comes_up_with_the_buzzer(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(BONEIO + "output: !include output.yaml\n")
    (tmp_path / "output.yaml").write_text(OUTPUT_FILE)
    loaded = load_config_from_file(str(config))
    assert [o for o in loaded["output"] if o["boneio_output"] == "buzzer"][0]["kind"] == "buzzer"
    assert f"config_version: {CURRENT_SCHEMA_VERSION}" in config.read_text()
    # Once is enough: a second start adds nothing.
    doc, _ = run_migrations(load_yaml_file(str(config)), config_file=str(config))
    assert [o["boneio_output"] for o in doc["output"]].count("buzzer") == 1

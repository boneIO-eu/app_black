"""Tests for Migration v12: MQTT discovery stays on where it was always published."""

from __future__ import annotations

import pytest

from boneio.core.config.migrations import _has_legacy_fields, run_migrations
from boneio.core.config.migrations.v12_ha_discovery_on import migrate_v12_ha_discovery_on
from boneio.core.config.yaml_util import load_yaml_file

BONEIO = "boneio:\n  name: b\n  config_version: 11\n"


def _run(config):
    return run_migrations(load_yaml_file(str(config)), config_file=str(config))


def test_v12_turns_an_explicit_false_into_true_in_memory():
    doc = {"mqtt": {"host": "x", "ha_discovery": {"enabled": False}}}
    assert migrate_v12_ha_discovery_on(doc)["mqtt"]["ha_discovery"]["enabled"] is True


def test_v12_leaves_a_missing_key_missing():
    assert migrate_v12_ha_discovery_on({"mqtt": {"host": "x"}}) == {"mqtt": {"host": "x"}}


def test_v12_turns_an_explicit_false_into_true_in_the_included_file(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(BONEIO + "mqtt: !include mqtt.yaml\n")
    (tmp_path / "mqtt.yaml").write_text("host: x\nha_discovery:\n  enabled: no  # wyłączone\n")
    _, version = _run(config)
    assert (tmp_path / "mqtt.yaml").read_text() == "host: x\nha_discovery:\n  enabled: true  # wyłączone\n"
    assert (tmp_path / "backups" / "mqtt.yaml.pre-v12").exists()
    assert version == 12 and "config_version: 12" in config.read_text()


def test_v12_turns_an_explicit_false_into_true_inline(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(BONEIO + "mqtt:\n  host: x\n  ha_discovery:\n    enabled: false\n    topic_prefix: ha\n# end\n")
    _, version = _run(config)
    assert config.read_text() == (
        "boneio:\n  name: b\n  config_version: 12\n"
        "mqtt:\n  host: x\n  ha_discovery:\n    enabled: true\n    topic_prefix: ha\n# end\n"
    )
    assert (tmp_path / "backups" / "config.yaml.pre-v12").exists()
    assert version == 12


def test_v12_rewrites_a_flow_style_mapping_in_place(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(BONEIO + "mqtt: !include mqtt.yaml\n")
    (tmp_path / "mqtt.yaml").write_text("host: x\nha_discovery: {enabled: off, topic_prefix: ha}\n")
    _run(config)
    assert (tmp_path / "mqtt.yaml").read_text() == "host: x\nha_discovery: {enabled: true, topic_prefix: ha}\n"


@pytest.mark.parametrize("discovery", ["", "ha_discovery:\n", "ha_discovery:\n  enabled: yes\n"])
@pytest.mark.parametrize("included", [True, False])
def test_v12_leaves_a_config_without_an_explicit_false_as_it_was(tmp_path, discovery, included):
    config = tmp_path / "config.yaml"
    mqtt = "host: x  # broker\n" + discovery
    if included:
        config.write_text(BONEIO + "mqtt: !include mqtt.yaml\n")
        (tmp_path / "mqtt.yaml").write_text(mqtt)
    else:
        config.write_text(BONEIO + "mqtt:\n" + "".join(f"  {line}\n" for line in mqtt.splitlines()))
    before = config.read_text()
    _, version = _run(config)
    assert version == 12
    assert config.read_text() == before.replace("config_version: 11", "config_version: 12")
    if included:
        assert (tmp_path / "mqtt.yaml").read_text() == mqtt
    assert not (tmp_path / "backups").exists()


def test_v12_what_it_cannot_reach_it_leaves_alone_and_runs_again(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(BONEIO + "mqtt:\n  host: x\n  ha_discovery: !include discovery.yaml\n")
    (tmp_path / "discovery.yaml").write_text("enabled: false\n")
    doc, version = _run(config)
    # In memory the controller still publishes; the files keep version 11 so
    # the next start tries again.
    assert doc["mqtt"]["ha_discovery"]["enabled"] is True
    assert (tmp_path / "discovery.yaml").read_text() == "enabled: false\n"
    assert "config_version: 11" in config.read_text()
    assert not (tmp_path / "backups").exists()


def test_a_config_without_version_but_discovery_off_is_migrated():
    assert _has_legacy_fields({"mqtt": {"host": "x", "ha_discovery": {"enabled": False}}}) is True
    assert _has_legacy_fields({"mqtt": {"host": "x", "ha_discovery": {"enabled": True}}}) is False
    assert _has_legacy_fields({"mqtt": {"host": "x", "ha_discovery": None}}) is False

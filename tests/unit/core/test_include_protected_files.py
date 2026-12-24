"""``!include`` reads configuration, never the files that hold keys and passwords."""

from __future__ import annotations

import pytest

from boneio.core.config.yaml_util import load_config_from_file, load_yaml_file, update_config_section
from boneio.exceptions import ConfigurationException

CONTENT = "Tajny-Klucz-777"
PROTECTED = [
    "secrets.yaml",
    "secrets.yml",
    "users.json",
    "api_keys.json",
    "controllers.json",
    "jwt_secret",
    ".env",
    "certs/mqtt-client.key",
]


@pytest.fixture
def config_dir(tmp_path):
    directory = tmp_path / "boneio"
    directory.mkdir()
    (directory / "certs").mkdir()
    for name in PROTECTED:
        (directory / name).write_text(f"key: {CONTENT}\n")
    return directory


def _refused(config_dir, text: str, name: str, load=load_yaml_file) -> None:
    config = config_dir / "config.yaml"
    config.write_text(text)
    with pytest.raises(ConfigurationException) as err:
        load(str(config))
    message = err.value.reason
    assert name in message
    assert "config.yaml" in message and "line" in message
    assert CONTENT not in message and CONTENT not in str(err.value.__cause__)


@pytest.mark.parametrize("name", PROTECTED)
def test_include_refuses_the_file(config_dir, name):
    _refused(config_dir, f"sensor: !include {name}\n", name.rsplit("/", 1)[-1])


@pytest.mark.parametrize("spelling", ["./users.json", "../boneio/users.json", "{dir}/users.json"])
def test_the_spelling_does_not_matter(config_dir, spelling):
    _refused(config_dir, f"sensor: !include {spelling.format(dir=config_dir)}\n", "users.json")


def test_a_link_to_the_file_is_refused(config_dir):
    (config_dir / "harmless.yaml").symlink_to(config_dir / "users.json")
    _refused(config_dir, "sensor: !include harmless.yaml\n", "harmless.yaml")


def test_a_protected_name_that_is_a_link_is_refused(config_dir):
    (config_dir / "other.txt").write_text(f"key: {CONTENT}\n")
    (config_dir / "users.json").unlink()
    (config_dir / "users.json").symlink_to(config_dir / "other.txt")
    _refused(config_dir, "sensor: !include users.json\n", "users.json")


def test_a_nested_include_is_refused(config_dir):
    (config_dir / "sensor.yaml").write_text("- id: a\n  x: !include jwt_secret\n")
    config = config_dir / "config.yaml"
    config.write_text("sensor: !include sensor.yaml\n")
    with pytest.raises(ConfigurationException) as err:
        load_yaml_file(str(config))
    assert "sensor.yaml" in err.value.reason and "jwt_secret" in err.value.reason


def test_include_files_refuses_one_of_its_files(config_dir):
    _refused(config_dir, "sensor: !include_files users.json\n", "users.json")


@pytest.mark.parametrize(
    "tag", ["!include_dir_list", "!include_dir_merge_list", "!include_dir_named", "!include_dir_merge_named"]
)
def test_an_included_directory_refuses_a_link(config_dir, tag):
    (config_dir / "parts").mkdir()
    (config_dir / "parts" / "x.yaml").symlink_to(config_dir / "users.json")
    _refused(config_dir, f"sensor: {tag} parts\n", "x.yaml")


def test_an_included_directory_still_skips_its_secrets_file(config_dir):
    (config_dir / "parts").mkdir()
    (config_dir / "parts" / "secrets.yaml").write_text(f"key: {CONTENT}\n")
    (config_dir / "parts" / "a.yaml").write_text("- id: a\n")
    config = config_dir / "config.yaml"
    config.write_text("sensor: !include_dir_merge_list parts\n")
    assert load_yaml_file(str(config)) == {"sensor": [{"id": "a"}]}


def test_secret_still_reads_secrets_yaml(config_dir):
    config = config_dir / "config.yaml"
    config.write_text("mqtt:\n  password: !secret key\n")
    assert load_yaml_file(str(config))["mqtt"]["password"] == CONTENT


def test_the_startup_load_refuses_it(config_dir):
    _refused(
        config_dir,
        "boneio:\n  name: x\n  version: 1.1\nsensor: !include users.json\n",
        "users.json",
        load=load_config_from_file,
    )


def test_a_save_does_not_write_into_the_file(config_dir):
    config = config_dir / "config.yaml"
    config.write_text("output: !include users.json\n")
    result = update_config_section(str(config), "output", [{"id": "out1"}])
    assert result["status"] == "error"
    assert "users.json" in result["reason"] and CONTENT not in result["reason"]
    assert (config_dir / "users.json").read_text() == f"key: {CONTENT}\n"

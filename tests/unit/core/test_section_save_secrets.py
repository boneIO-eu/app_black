"""A panel save of a section keeps its !secret references.

The section is dumped from the values the panel sends back, and a secret is
dumped as the plain string it is — so saving the MQTT page wrote the broker
password into mqtt.yaml, undoing migration v7 on the first save.
"""

from __future__ import annotations

import logging
import os
import stat

import pytest
import yaml

from boneio.core.config.yaml_util import load_yaml_file, update_config_section


def _device(tmp_path, mqtt_text: str, secrets_text: str | None = "mqtt_password: \"old-pass\"\n"):
    (tmp_path / "config.yaml").write_text("boneio:\n  name: t\nmqtt: !include mqtt.yaml\n")
    (tmp_path / "mqtt.yaml").write_text(mqtt_text)
    if secrets_text is not None:
        (tmp_path / "secrets.yaml").write_text(secrets_text)
    return str(tmp_path / "config.yaml")


def _save(config_file: str, **changes) -> dict:
    mqtt = dict(load_yaml_file(config_file)["mqtt"])
    mqtt.update(changes)
    result = update_config_section(config_file, "mqtt", mqtt)
    assert result["status"] == "success", result
    return mqtt


def test_an_unchanged_secret_stays_a_reference(tmp_path):
    config_file = _device(tmp_path, "host: localhost\nusername: boneio\npassword: !secret mqtt_password\n")
    _save(config_file, host="127.0.0.1")

    text = (tmp_path / "mqtt.yaml").read_text()
    assert "old-pass" not in text
    assert "password: !secret mqtt_password" in text
    assert yaml.safe_load((tmp_path / "secrets.yaml").read_text()) == {"mqtt_password": "old-pass"}
    assert load_yaml_file(config_file)["mqtt"]["host"] == "127.0.0.1"


def test_a_new_password_goes_under_the_same_name(tmp_path):
    config_file = _device(
        tmp_path, "host: localhost\npassword: !secret my_pass\n", "my_pass: old\nother: keep\n"
    )
    _save(config_file, password="brand-new")

    assert "brand-new" not in (tmp_path / "mqtt.yaml").read_text()
    assert yaml.safe_load((tmp_path / "secrets.yaml").read_text()) == {"my_pass": "brand-new", "other": "keep"}
    assert load_yaml_file(config_file)["mqtt"]["password"] == "brand-new"


def test_a_plain_broker_password_moves_to_secrets(tmp_path):
    config_file = _device(tmp_path, "host: localhost\npassword: typed-in\n", secrets_text=None)
    _save(config_file)

    assert "typed-in" not in (tmp_path / "mqtt.yaml").read_text()
    assert stat.S_IMODE(os.stat(tmp_path / "secrets.yaml").st_mode) == 0o600
    assert load_yaml_file(config_file)["mqtt"]["password"] == "typed-in"


def test_other_sections_with_plain_values_are_left_alone(tmp_path):
    config_file = _device(tmp_path, "host: localhost\n")
    result = update_config_section(config_file, "web", {"port": 8090, "password": "not-mqtt"})
    assert result["status"] == "success"
    assert "not-mqtt" in (tmp_path / "config.yaml").read_text()


def test_tls_settings_are_saved_beside_the_secret(tmp_path):
    config_file = _device(tmp_path, "host: localhost\nusername: boneio\npassword: !secret mqtt_password\n")
    tls = {"enabled": True, "ca_certs": "certs/mqtt-ca.pem", "insecure": False}
    _save(config_file, port=8883, tls=tls)

    text = (tmp_path / "mqtt.yaml").read_text()
    assert "password: !secret mqtt_password" in text
    assert "old-pass" not in text
    saved = load_yaml_file(config_file)["mqtt"]
    assert saved["tls"] == tls
    assert saved["port"] == 8883


# A list section: the references sit inside its entries, at any depth.

DEVICES = """\
- id: porch
  esphome_api:
    host: 192.168.1.41
    password: !secret porch_api
- id: shed
  mqtt:
    topic_prefix: shed
    password: !secret shed_mqtt
- name: No id
  esphome_api:
    password: !secret loose_api
"""
DEVICE_SECRETS = "porch_api: porch-secret-1\nshed_mqtt: shed-secret-2\nloose_api: loose-secret-3\nother: keep\n"


@pytest.fixture(params=["inline", "include"])
def devices(request, tmp_path):
    """config.yaml with remote_devices inline, or in devices/remote_devices.yaml with its own secrets.yaml."""
    config_file = tmp_path / "config.yaml"
    if request.param == "inline":
        config_file.write_text("boneio:\n  name: t\nremote_devices:\n" + DEVICES + "web:\n  port: 8090\n")
        holder = config_file
    else:
        (tmp_path / "devices").mkdir()
        config_file.write_text("boneio:\n  name: t\nremote_devices: !include devices/remote_devices.yaml\n")
        holder = tmp_path / "devices" / "remote_devices.yaml"
        holder.write_text(DEVICES)
    (holder.parent / "secrets.yaml").write_text(DEVICE_SECRETS)
    return str(config_file), holder, holder.parent / "secrets.yaml"


def _save_devices(config_file: str, edit) -> None:
    entries = load_yaml_file(config_file)["remote_devices"]
    edit(entries)
    result = update_config_section(config_file, "remote_devices", entries)
    assert result["status"] == "success", result


def test_list_entries_keep_their_references(devices):
    config_file, holder, secrets = devices
    _save_devices(config_file, lambda e: e[0]["esphome_api"].update(host="192.168.1.51"))

    text = holder.read_text()
    assert "    password: !secret porch_api\n" in text
    assert "    password: !secret shed_mqtt\n" in text
    assert "    password: !secret loose_api\n" in text
    assert "secret-1" not in text and "secret-2" not in text and "secret-3" not in text
    assert secrets.read_text() == DEVICE_SECRETS
    saved = load_yaml_file(config_file)["remote_devices"]
    assert saved[0]["esphome_api"] == {"host": "192.168.1.51", "password": "porch-secret-1"}
    assert saved[1]["mqtt"]["password"] == "shed-secret-2"


def test_a_changed_password_in_an_entry_with_an_id_goes_under_its_name(devices, caplog):
    config_file, holder, secrets = devices
    caplog.set_level(logging.DEBUG)
    _save_devices(config_file, lambda e: e[1]["mqtt"].update(password="shed-typed-9"))

    assert "shed-typed-9" not in holder.read_text()
    assert "    password: !secret shed_mqtt\n" in holder.read_text()
    assert yaml.safe_load(secrets.read_text()) == {**yaml.safe_load(DEVICE_SECRETS), "shed_mqtt": "shed-typed-9"}
    assert load_yaml_file(config_file)["remote_devices"][1]["mqtt"]["password"] == "shed-typed-9"
    assert "shed-typed-9" not in caplog.text and "secret-" not in caplog.text


def test_a_changed_password_in_an_entry_without_an_id_leaves_its_secret_alone(devices):
    """Paired by position only, so the change is not trusted to belong to that secret."""
    config_file, holder, secrets = devices
    _save_devices(config_file, lambda e: e[2]["esphome_api"].update(password="loose-typed-8"))

    assert secrets.read_text() == DEVICE_SECRETS
    assert "!secret loose_api" not in holder.read_text()
    assert "    password: !secret porch_api\n" in holder.read_text()
    assert load_yaml_file(config_file)["remote_devices"][2]["esphome_api"]["password"] == "loose-typed-8"


def test_removing_an_entry_leaves_its_secret_and_hands_nothing_on(devices):
    config_file, holder, secrets = devices
    _save_devices(config_file, lambda e: e.pop(0))

    text = holder.read_text()
    assert "porch" not in text and "    password: !secret shed_mqtt\n" in text
    assert secrets.read_text() == DEVICE_SECRETS


def test_a_secret_two_entries_share_is_not_changed_from_one_of_them(tmp_path):
    shared = DEVICES.replace("!secret shed_mqtt", "!secret porch_api")
    (tmp_path / "config.yaml").write_text("remote_devices:\n" + shared)
    (tmp_path / "secrets.yaml").write_text(DEVICE_SECRETS)
    config_file = str(tmp_path / "config.yaml")
    _save_devices(config_file, lambda e: e[1]["mqtt"].update(password="shed-typed-9"))

    assert (tmp_path / "secrets.yaml").read_text() == DEVICE_SECRETS
    assert "    password: !secret porch_api\n" in (tmp_path / "config.yaml").read_text()
    saved = load_yaml_file(config_file)["remote_devices"]
    assert (saved[0]["esphome_api"]["password"], saved[1]["mqtt"]["password"]) == ("porch-secret-1", "shed-typed-9")


def test_a_list_section_without_references_saves_beside_an_unresolvable_one(tmp_path):
    """Only a section holding a reference is read with its secrets resolved."""
    (tmp_path / "config.yaml").write_text(
        "mqtt:\n  host: localhost\n  password: !secret not_in_secrets\noutput:\n- id: lamp\n  pin: 1\n")
    (tmp_path / "secrets.yaml").write_text("other: keep\n")
    result = update_config_section(str(tmp_path / "config.yaml"), "output", [{"id": "lamp", "pin": 2}])
    assert result["status"] == "success", result
    assert "  password: !secret not_in_secrets\n" in (tmp_path / "config.yaml").read_text()

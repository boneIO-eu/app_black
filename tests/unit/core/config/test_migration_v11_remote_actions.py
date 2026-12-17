"""Migration v11: the legacy remote action types become remote_outputs entries
driven by ordinary output and cover actions."""

from __future__ import annotations

import copy
import logging
import sys
from unittest.mock import MagicMock

mock_gpiod = MagicMock()
sys.modules.setdefault("gpiod", mock_gpiod)
sys.modules.setdefault("gpiod.line", mock_gpiod.line)

import pytest  # noqa: E402
from pydantic import TypeAdapter  # noqa: E402

from boneio.core.config.migrations import CURRENT_SCHEMA_VERSION, _has_legacy_fields, run_migrations  # noqa: E402
from boneio.core.config.migrations.v11_remote_actions import _persist_v11, migrate_v11_remote_actions  # noqa: E402
from boneio.core.config.models.inputs import Action  # noqa: E402
from boneio.core.config.models.remote_devices import SECTION_ADAPTERS as DEVICE_ADAPTERS  # noqa: E402
from boneio.core.config.models.remote_outputs import SECTION_ADAPTERS as ENTRY_ADAPTERS  # noqa: E402
from boneio.core.config.yaml_util import SecretStr, load_yaml_file  # noqa: E402

ESP = {"id": "esp", "name": "ESP", "protocol": "esphome_api", "device_type": "esphome",
       "esphome_api": {"host": "10.0.0.5", "lights": [{"id": "lamp"}], "switches": [{"id": "relay"}]}}
WLED = {"id": "strip", "name": "Strip", "protocol": "wled", "device_type": "wled", "wled": {"host": "10.0.0.6"}}


def _doc(*actions, devices=(ESP, WLED), **sections):
    doc = {"boneio": {"name": "test", "config_version": 10},
           "remote_devices": [copy.deepcopy(d) for d in devices],
           "event": [{"boneio_input": "in_01", "actions": {"single": [copy.deepcopy(a) for a in actions]}}]}
    doc.update(copy.deepcopy(sections))
    return doc


def _single(doc):
    return doc["event"][0]["actions"]["single"]


# ------------------------------------------------------------ the mapping


def test_v11_remote_output_on_an_esphome_light():
    doc = migrate_v11_remote_actions(_doc({"action": "remote_output", "remote_device": "esp", "output_id": "lamp",
                                           "action_output": "ON"}))
    assert doc["remote_outputs"] == [{"id": "esp_lamp", "name": "lamp", "remote_source": "esphome_api",
                                      "device_id": "esp", "output_id": "lamp", "output_type": "light"}]
    assert _single(doc) == [{"action": "output", "boneio_output": "esp_lamp", "action_output": "ON"}]


def test_v11_remote_output_on_an_esphome_switch_and_on_wled():
    doc = migrate_v11_remote_actions(_doc(
        {"action": "remote_output", "remote_device": "esp", "output_id": "relay"},
        {"action": "remote_output", "remote_device": "strip", "output_id": "main"},
    ))
    assert [(e["id"], e["remote_source"], e["output_type"]) for e in doc["remote_outputs"]] == [
        ("esp_relay", "esphome_api", "switch"), ("strip_main", "wled", "light")]
    assert [a["boneio_output"] for a in _single(doc)] == ["esp_relay", "strip_main"]


def test_v11_remote_cover():
    doc = migrate_v11_remote_actions(_doc({"action": "remote_cover", "remote_device": "esp", "cover_id": "blind",
                                           "action_cover": "SET_POSITION", "data": {"position": 30},
                                           "restore_tilt": True}))
    assert doc["remote_outputs"] == [{"id": "esp_blind", "name": "blind", "remote_source": "esphome_api",
                                      "device_id": "esp", "output_id": "blind", "output_type": "cover"}]
    assert _single(doc) == [{"action": "cover", "boneio_cover": "esp_blind", "action_cover": "SET_POSITION",
                             "data": {"position": 30}, "restore_tilt": True}]


def test_v11_output_and_cover_over_mqtt():
    doc = migrate_v11_remote_actions(_doc(
        {"action": "output_over_mqtt", "boneio_id": "boneio/blk_abc", "boneio_output": "out_01",
         "action_output": "ON", "action_mqtt_msg": "ON"},
        {"action": "cover_over_mqtt", "boneio_id": "blk_abc", "boneio_cover": "cov_1",
         "action_cover": "OPEN", "action_mqtt_msg": "x"},
    ))
    assert doc["remote_devices"][-1] == {"id": "blk_abc", "name": "blk_abc", "protocol": "mqtt",
                                         "device_type": "boneio_black"}
    assert len(doc["remote_devices"]) == 3  # one device for both actions
    assert doc["remote_outputs"] == [
        {"id": "blk_abc_out_01", "name": "out_01", "remote_source": "mqtt", "device_id": "blk_abc",
         "output_id": "out_01", "output_type": "switch"},
        {"id": "blk_abc_cov_1", "name": "cov_1", "remote_source": "mqtt", "device_id": "blk_abc",
         "output_id": "cov_1", "output_type": "cover"},
    ]
    assert _single(doc) == [{"action": "output", "boneio_output": "blk_abc_out_01", "action_output": "ON"},
                            {"action": "cover", "boneio_cover": "blk_abc_cov_1", "action_cover": "OPEN"}]


def test_v11_over_mqtt_reuses_a_listed_boneio_black():
    black = {"id": "blk_abc", "name": "Garage", "protocol": "mqtt"}
    doc = migrate_v11_remote_actions(_doc({"action": "output_over_mqtt", "boneio_id": "boneio/blk_abc",
                                           "boneio_output": "out_01", "action_mqtt_msg": "x"},
                                          devices=[black]))
    assert doc["remote_devices"] == [black]
    assert doc["remote_outputs"][0]["device_id"] == "blk_abc"


def test_v11_over_mqtt_to_a_device_of_another_kind_is_dropped(caplog):
    generic = {"id": "blk_abc", "name": "Thing", "protocol": "mqtt", "device_type": "generic"}
    with caplog.at_level(logging.WARNING):
        doc = migrate_v11_remote_actions(_doc({"action": "output_over_mqtt", "boneio_id": "blk_abc",
                                               "boneio_output": "out_01", "action_mqtt_msg": "x"},
                                              devices=[generic]))
    assert _single(doc) == []
    assert "remote_outputs" not in doc
    assert "event[0]" in caplog.text


def test_v11_unknown_device_with_can_section_goes_over_can():
    doc = migrate_v11_remote_actions(_doc({"action": "remote_output", "remote_device": "node7", "output_id": "out_3"},
                                          can={"interface": "can0"}))
    assert doc["remote_outputs"][0]["remote_source"] == "can"
    assert doc["remote_outputs"][0]["output_type"] == "switch"
    assert _single(doc) == [{"action": "output", "boneio_output": "node7_out_3"}]


def test_v11_unknown_device_without_can_drops_action_with_warning(caplog):
    with caplog.at_level(logging.WARNING):
        doc = migrate_v11_remote_actions(_doc(
            {"action": "remote_output", "remote_device": "gone", "output_id": "x"},
            {"action": "mqtt", "topic": "a/b", "action_mqtt_msg": "on"},
        ))
    assert _single(doc) == [{"action": "mqtt", "topic": "a/b", "action_mqtt_msg": "on"}]
    assert "remote_outputs" not in doc
    assert "event[0]" in caplog.text and "in_01" in caplog.text and "gone" in caplog.text


def test_v11_reuses_existing_remote_output_entry():
    entry = {"id": "kitchen", "remote_source": "esphome_api", "device_id": "esp", "output_id": "lamp",
             "output_type": "light", "interlock_group": "g1"}
    doc = migrate_v11_remote_actions(_doc({"action": "remote_output", "remote_device": "esp", "output_id": "lamp"},
                                          remote_outputs=[entry]))
    assert doc["remote_outputs"] == [entry]
    assert _single(doc) == [{"action": "output", "boneio_output": "kitchen"}]


def test_v11_reuses_an_entry_without_id_by_its_runtime_id():
    entry = {"remote_source": "esphome_api", "device_id": "esp", "output_id": "re-lay"}
    doc = migrate_v11_remote_actions(_doc({"action": "remote_output", "remote_device": "esp", "output_id": "re-lay"},
                                          remote_outputs=[entry]))
    assert doc["remote_outputs"] == [entry]
    assert _single(doc)[0]["boneio_output"] == "esp_re_lay"


def test_v11_entry_of_the_other_kind_is_not_reused():
    entry = {"remote_source": "esphome_api", "device_id": "esp", "output_id": "blind"}  # a switch, id esp_blind
    doc = migrate_v11_remote_actions(_doc({"action": "remote_cover", "remote_device": "esp", "cover_id": "blind"},
                                          remote_outputs=[entry]))
    assert doc["remote_outputs"][0] == entry
    assert doc["remote_outputs"][1]["id"] == "esp_blind_2"
    assert doc["remote_outputs"][1]["output_type"] == "cover"
    assert _single(doc) == [{"action": "cover", "boneio_cover": "esp_blind_2"}]


def test_v11_new_id_is_sanitised_and_avoids_every_output_and_cover_id():
    devices = [{**ESP, "id": "Esp-Hall"}]
    doc = migrate_v11_remote_actions(_doc(
        {"action": "remote_output", "remote_device": "Esp-Hall", "output_id": "Relay 1"},
        devices=devices,
        output=[{"id": "esp_hall_relay_1", "boneio_output": "out_01"}],
        cover=[{"name": "Esp Hall Relay 1 2"}],
    ))
    assert doc["remote_outputs"][0]["id"] == "esp_hall_relay_1_3"
    assert doc["remote_outputs"][0]["device_id"] == "Esp-Hall"
    assert doc["remote_outputs"][0]["output_id"] == "Relay 1"


def test_v11_two_actions_on_one_target_share_one_entry():
    action = {"action": "remote_output", "remote_device": "esp", "output_id": "lamp"}
    doc = migrate_v11_remote_actions(_doc(action, {**action, "action_output": "OFF"}))
    assert len(doc["remote_outputs"]) == 1
    assert [a["boneio_output"] for a in _single(doc)] == ["esp_lamp", "esp_lamp"]


def test_v11_light_fields_survive():
    action = {"action": "remote_output", "remote_device": "strip", "output_id": "main", "action_output": "CYCLE_COLOR",
              "brightness": 120, "transition": "500ms", "colors": [[255, 0, 0], [0, 0, 255]],
              "presets": ["Rainbow"], "brightness_step": 10, "color_temp": 300, "rgb": [1, 2, 3],
              "effect": "Blink", "palette": "Party", "effect_speed": 100, "effect_intensity": 50,
              "repeat": True, "repeat_interval": "1s", "delay": "2s",
              "condition": {"type": "state", "entity": "output", "entity_id": "x", "state": "is_on"}}
    migrated = _single(migrate_v11_remote_actions(_doc(action)))[0]
    expected = {k: v for k, v in action.items() if k not in ("remote_device", "output_id")}
    assert migrated == {**expected, "action": "output", "boneio_output": "strip_main"}
    assert list(migrated)[:3] == ["action", "boneio_output", "action_output"]  # order kept


def test_v11_every_action_section():
    action = {"action": "remote_output", "remote_device": "esp", "output_id": "relay"}
    doc = migrate_v11_remote_actions({
        "remote_devices": [ESP],
        "binary_sensor": [{"boneio_input": "in_02", "actions": {"pressed": [action]}}],
        "remote_inputs": [{"id": "ri", "actions": {"single": [action]}}],
        "virtual_switch": [{"name": "Away", "actions": {"on_turn_on": [action]}}],
        "schedule": [{"name": "Morning", "actions": [action]}],
    })
    expected = [{"action": "output", "boneio_output": "esp_relay"}]
    assert doc["binary_sensor"][0]["actions"]["pressed"] == expected
    assert doc["remote_inputs"][0]["actions"]["single"] == expected
    assert doc["virtual_switch"][0]["actions"]["on_turn_on"] == expected
    assert doc["schedule"][0]["actions"] == expected
    assert len(doc["remote_outputs"]) == 1


def test_v11_result_validates_against_models():
    doc = migrate_v11_remote_actions(_doc(
        {"action": "remote_output", "remote_device": "strip", "output_id": "main", "action_output": "SET_BRIGHTNESS",
         "brightness": 100, "transition": "1s", "action_cover": "TOGGLE"},
        {"action": "remote_cover", "remote_device": "esp", "cover_id": "blind", "action_cover": "OPEN",
         "action_output": "TOGGLE", "data": {"position": 3}},
        {"action": "output_over_mqtt", "boneio_id": "boneio/blk_abc", "boneio_output": "out_01",
         "action_output": "OFF", "action_mqtt_msg": "OFF", "topic": "stray"},
        {"action": "cover_over_mqtt", "boneio_id": "blk_abc", "boneio_cover": "c1", "action_cover": "CLOSE",
         "action_mqtt_msg": "CLOSE", "transition": "1s"},
    ))
    adapter = TypeAdapter(Action)
    kinds = [adapter.validate_python(a).action for a in _single(doc)]
    assert kinds == ["output", "cover", "output", "cover"]
    ENTRY_ADAPTERS["remote_outputs"].validate_python(doc["remote_outputs"])
    DEVICE_ADAPTERS["remote_devices"].validate_python(doc["remote_devices"])


def test_v11_legacy_actions_make_an_unversioned_config_migrate():
    assert _has_legacy_fields({"event": [{"boneio_input": "in_01", "actions": {"single": [
        {"action": "remote_output", "remote_device": "esp", "output_id": "lamp"}]}}]})
    assert not _has_legacy_fields(_doc({"action": "output", "boneio_output": "out_01"}))


def test_v11_over_mqtt_creates_boneio_black_device_and_targets_boneio_prefix():
    from boneio.components.output.remote import RemoteOutputBase
    from boneio.core.manager.manager import Manager
    from boneio.core.manager.remote import RemoteDeviceManager

    doc = migrate_v11_remote_actions(_doc({"action": "output_over_mqtt", "boneio_id": "boneio/blk_abc",
                                           "boneio_output": "out_01", "action_output": "ON",
                                           "action_mqtt_msg": "ON"}, devices=[]))
    bus = MagicMock()
    devices = RemoteDeviceManager(message_bus=bus, own_serial="blk_self")
    devices._devices["blk_abc"] = devices._create_device(doc["remote_devices"][0])
    entry = doc["remote_outputs"][0]
    output = RemoteOutputBase(id=entry["id"], name=entry["name"], device_id=entry["device_id"],
                              output_id=entry["output_id"], remote_source=entry["remote_source"],
                              event_bus=MagicMock(), message_bus=bus)
    output._remote_devices_ref = devices
    manager = Manager.__new__(Manager)
    manager.sun = None
    manager.outputs = MagicMock()
    manager.outputs.get_output.side_effect = lambda i: output if i == entry["id"] else None
    manager.outputs.get_output_group.return_value = None
    manager.remote_devices = devices

    async def run():
        for idx, d in enumerate(manager.parse_actions("in_01", {"single": _single(doc)})["single"]):
            await manager._execute_single_action(d, idx)

    import asyncio
    asyncio.run(run())

    bus.send_message.assert_called_once_with(topic="boneio/blk_abc/cmd/output/out_01/set", payload="ON",
                                             retain=False)


def test_v11_cover_over_mqtt_targets_boneio_prefix():
    import asyncio

    from boneio.components.cover.remote import RemoteCoverOutput
    from boneio.core.manager.manager import Manager
    from boneio.core.manager.remote import RemoteDeviceManager

    doc = migrate_v11_remote_actions(_doc({"action": "cover_over_mqtt", "boneio_id": "boneio/blk_abc",
                                           "boneio_cover": "cov_1", "action_cover": "OPEN",
                                           "action_mqtt_msg": "OPEN"}, devices=[]))
    bus = MagicMock()
    devices = RemoteDeviceManager(message_bus=bus, own_serial="blk_self")
    devices._devices["blk_abc"] = devices._create_device(doc["remote_devices"][0])
    entry = doc["remote_outputs"][0]
    cover = RemoteCoverOutput(id=entry["id"], name=entry["name"], device_id=entry["device_id"],
                              cover_id=entry["output_id"], remote_source=entry["remote_source"],
                              event_bus=MagicMock(), message_bus=bus)
    manager = Manager.__new__(Manager)
    manager.sun = None
    manager.covers = MagicMock()
    manager.covers.get_cover.side_effect = manager.covers.get_controllable.side_effect = (
        lambda i: cover if i == entry["id"] else None
    )
    manager.remote_devices = devices
    manager._pending_tilt_restores = {}

    async def run():
        for idx, d in enumerate(manager.parse_actions("in_01", {"single": _single(doc)})["single"]):
            await manager._execute_single_action(d, idx)

    asyncio.run(run())

    bus.send_message.assert_called_once_with(topic="boneio/blk_abc/cmd/cover/cov_1/set", payload="OPEN",
                                             retain=False)


# --------------------------------------------------------------- the files

BONEIO = "boneio:\n  name: test\n  config_version: 10\n"
EVENT = """event:
  # kitchen switch
  - boneio_input: in_01
    actions:
      single:
        - action: remote_output   # the lamp
          remote_device: esp
          output_id: lamp
          action_output: TOGGLE
          transition: 1s
        - action: mqtt
          topic: a/b
          action_mqtt_msg: "on"
      double:
        - remote_device: esp
          action: remote_cover
          cover_id: blind
          action_cover: OPEN
"""
DEVICES = """# my devices
- id: esp
  name: ESP
  protocol: esphome_api
  device_type: esphome
  esphome_api:
    host: 10.0.0.5
    encryption_key: !secret esp_key  # keep me
    lights:
      - id: lamp
# the end
"""


def _files(tmp_path, *, outputs=None, devices=DEVICES, event=EVENT):
    (tmp_path / "secrets.yaml").write_text("esp_key: c2VjcmV0\n")
    (tmp_path / "remote_devices.yaml").write_text(devices)
    main = BONEIO + "remote_devices: !include remote_devices.yaml\n" + event
    if outputs is not None:
        main += "remote_outputs: !include remote_outputs.yaml\n"
        (tmp_path / "remote_outputs.yaml").write_text(outputs)
    (tmp_path / "config.yaml").write_text(main)
    return tmp_path / "config.yaml"


def test_v11_file_with_include_and_secret_keeps_them(tmp_path):
    existing = "# remote outputs\n- id: hall\n  remote_source: wled\n  device_id: strip\n  output_id: main\n"
    config = _files(tmp_path, outputs=existing)
    before = load_yaml_file(str(config))
    _persist_v11(str(config))

    doc = load_yaml_file(str(config))
    assert doc == migrate_v11_remote_actions(copy.deepcopy(before))
    assert isinstance(doc["remote_devices"][0]["esphome_api"]["encryption_key"], SecretStr)
    assert [e["id"] for e in doc["remote_outputs"]] == ["hall", "esp_lamp", "esp_blind"]

    text = config.read_text()
    assert "remote_devices: !include remote_devices.yaml\n" in text
    assert "remote_outputs: !include remote_outputs.yaml\n" in text
    assert "  # kitchen switch\n" in text
    assert "        - action: output   # the lamp\n          boneio_output: esp_lamp\n" in text
    assert "        - boneio_cover: esp_blind\n          action: cover\n          action_cover: OPEN\n" in text
    assert (tmp_path / "remote_devices.yaml").read_text() == DEVICES  # no device added: untouched
    outputs = (tmp_path / "remote_outputs.yaml").read_text()
    assert outputs.startswith(existing)
    assert EVENT in (tmp_path / "backups" / "config.yaml.pre-v11").read_text()
    assert (tmp_path / "backups" / "remote_outputs.yaml.pre-v11").read_text() == existing
    assert not (tmp_path / "backups" / "remote_devices.yaml.pre-v11").exists()


def test_v11_backups_of_same_name_includes_do_not_overwrite_each_other(tmp_path):
    (tmp_path / "secrets.yaml").write_text("esp_key: c2VjcmV0\n")
    (tmp_path / "remote_devices.yaml").write_text(DEVICES)
    for folder in ("inputs", "outputs"):
        (tmp_path / folder).mkdir()
    events = EVENT.removeprefix("event:\n")
    existing = "- id: hall\n  remote_source: wled\n  device_id: strip\n  output_id: main\n"
    (tmp_path / "inputs" / "list.yaml").write_text(events)
    (tmp_path / "outputs" / "list.yaml").write_text(existing)
    (tmp_path / "config.yaml").write_text(
        BONEIO + "remote_devices: !include remote_devices.yaml\n"
        "event: !include inputs/list.yaml\nremote_outputs: !include outputs/list.yaml\n"
    )
    _persist_v11(str(tmp_path / "config.yaml"))

    assert (tmp_path / "backups" / "inputs__list.yaml.pre-v11").read_text() == events
    assert (tmp_path / "backups" / "outputs__list.yaml.pre-v11").read_text() == existing


def test_v11_device_appended_to_an_included_file_with_secret(tmp_path):
    event = "event:\n  - boneio_input: in_01\n    actions:\n      single:\n" \
            "        - action: output_over_mqtt\n          boneio_id: boneio/blk_abc\n" \
            "          boneio_output: out_01\n          action_mqtt_msg: ON\n"
    config = _files(tmp_path, event=event)
    _persist_v11(str(config))
    devices = (tmp_path / "remote_devices.yaml").read_text()
    assert devices.startswith(DEVICES.removesuffix("# the end\n"))
    assert "encryption_key: !secret esp_key  # keep me\n" in devices
    doc = load_yaml_file(str(config))
    assert doc["remote_devices"][1] == {"id": "blk_abc", "name": "blk_abc", "protocol": "mqtt",
                                        "device_type": "boneio_black"}
    assert doc["remote_outputs"][0]["device_id"] == "blk_abc"
    assert _single(doc) == [{"action": "output", "boneio_output": "blk_abc_out_01"}]
    assert (tmp_path / "backups" / "remote_devices.yaml.pre-v11").read_text() == DEVICES


def test_v11_creates_missing_remote_outputs_section(tmp_path):
    config = _files(tmp_path)
    before = load_yaml_file(str(config))
    _persist_v11(str(config))
    assert load_yaml_file(str(config)) == migrate_v11_remote_actions(copy.deepcopy(before))
    assert "\nremote_outputs:\n  - id: esp_lamp\n" in config.read_text()


@pytest.mark.parametrize("empty", ["remote_outputs: []\n", "remote_outputs:\n"])
def test_v11_fills_an_empty_remote_outputs_section(tmp_path, empty):
    config = _files(tmp_path)
    config.write_text(config.read_text().replace(BONEIO, BONEIO + empty))
    before = load_yaml_file(str(config))
    _persist_v11(str(config))
    doc = load_yaml_file(str(config))
    assert doc == migrate_v11_remote_actions(copy.deepcopy(before))
    assert doc["boneio"]["name"] == "test"


def test_v11_config_without_legacy_actions_unchanged(tmp_path):
    config = tmp_path / "config.yaml"
    original = BONEIO + "event:\n  - boneio_input: in_01\n    actions:\n      single:\n" \
                        "        - action: output   # comment\n          boneio_output: out_01\n"
    config.write_text(original)
    _persist_v11(str(config))
    assert config.read_bytes() == original.encode()
    assert not (tmp_path / "backups").exists()


def test_v11_idempotent(tmp_path):
    config = _files(tmp_path)
    _persist_v11(str(config))
    files = {p.name: p.read_bytes() for p in tmp_path.glob("*.yaml")}
    _persist_v11(str(config))
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.yaml")} == files
    doc = load_yaml_file(str(config))
    assert migrate_v11_remote_actions(copy.deepcopy(doc)) == doc


def test_v11_dropped_action_in_the_file(tmp_path, caplog):
    config = tmp_path / "config.yaml"
    config.write_text(BONEIO + "event:\n  - boneio_input: in_01\n    actions:\n      single:\n"
                      "        - action: remote_output\n          remote_device: gone\n          output_id: x\n"
                      "      double:\n        - action: output\n          boneio_output: out_01\n")
    with caplog.at_level(logging.WARNING):
        _persist_v11(str(config))
    doc = load_yaml_file(str(config))
    assert doc["event"][0]["actions"] == {"single": [], "double": [{"action": "output", "boneio_output": "out_01"}]}
    assert "remote_outputs" not in doc


def test_v11_flow_style_action_leaves_the_files_alone(tmp_path, caplog):
    config = tmp_path / "config.yaml"
    original = BONEIO + "remote_devices: [{id: esp, name: ESP, protocol: esphome_api, esphome_api: {host: h}}]\n" \
        "event:\n  - boneio_input: in_01\n    actions:\n      single:\n" \
        "        - {action: remote_output, remote_device: esp, output_id: relay}\n"
    config.write_text(original)
    with caplog.at_level(logging.WARNING):
        _persist_v11(str(config))
    assert config.read_text() == original
    assert "by hand" in caplog.text


def test_v11_controller_comes_up_migrated(tmp_path):
    from boneio.core.config.yaml_util import load_config_from_file

    config = _files(tmp_path)
    loaded = load_config_from_file(str(config))
    assert [a["action"] for a in loaded["event"][0]["actions"]["single"]] == ["output", "mqtt"]
    assert [e["id"] for e in loaded["remote_outputs"]] == ["esp_lamp", "esp_blind"]
    assert f"config_version: {CURRENT_SCHEMA_VERSION}" in config.read_text()
    assert "action: remote_" not in config.read_text()


def test_v11_runs_from_v10():
    doc, version = run_migrations(_doc({"action": "remote_output", "remote_device": "esp", "output_id": "lamp"}))
    assert version == CURRENT_SCHEMA_VERSION
    assert _single(doc) == [{"action": "output", "boneio_output": "esp_lamp"}]


def test_v11_dropped_key_holding_the_dash_hands_it_on(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(BONEIO + "remote_devices:\n  - id: esp\n    name: ESP\n    protocol: esphome_api\n"
                      "    esphome_api:\n      host: h\n"
                      "event:\n  - boneio_input: in_01\n    actions:\n      single:\n"
                      "        - output_id: relay\n          # which one\n          action: remote_output\n"
                      "          remote_device: esp\n")
    _persist_v11(str(config))
    assert "        - action: output\n          boneio_output: esp_relay\n" in config.read_text()
    assert _single(load_yaml_file(str(config))) == [{"action": "output", "boneio_output": "esp_relay"}]


FLOW = BONEIO + "remote_devices:\n  - id: esp\n    name: ESP\n    protocol: esphome_api\n" \
    "    esphome_api:\n      host: 10.0.0.5\n" \
    "event:\n  - boneio_input: in_01\n    actions:\n      single:\n" \
    "        - {action: remote_output, remote_device: esp, output_id: relay}\n"


def test_v11_that_cannot_edit_the_file_leaves_the_version_and_migrates_in_memory(tmp_path, caplog):
    from boneio.core.config.yaml_util import load_config_from_file

    config = tmp_path / "config.yaml"
    config.write_text(FLOW)
    for _ in range(2):  # the next start migrates again, in memory, the same way
        with caplog.at_level(logging.WARNING):
            loaded = load_config_from_file(str(config))
        assert config.read_bytes() == FLOW.encode()
        assert [(a["action"], a["boneio_output"]) for a in loaded["event"][0]["actions"]["single"]] == [
            ("output", "esp_relay")]
        assert [(e["id"], e["output_type"]) for e in loaded["remote_outputs"]] == [("esp_relay", "switch")]
    assert "config.yaml" in caplog.text and "event[0].actions.single[0]" in caplog.text
    assert not (tmp_path / "backups").exists()


def test_v11_that_cannot_edit_the_file_is_not_stamped_by_run_migrations(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(FLOW)
    doc, version = run_migrations(load_yaml_file(str(config)), config_file=str(config))
    assert version == CURRENT_SCHEMA_VERSION
    assert _single(doc) == [{"action": "output", "boneio_output": "esp_relay"}]
    assert config.read_bytes() == FLOW.encode()


OVER_MQTT_EVENT = "event:\n  - boneio_input: in_01\n    actions:\n      single:\n" \
    "        - action: output_over_mqtt\n          boneio_id: boneio/blk_abc\n" \
    "          boneio_output: out_01\n          action_mqtt_msg: ON\n"


def test_v11_file_step_that_raises_leaves_the_files_and_the_version(tmp_path, monkeypatch, caplog):
    from boneio.core.config.migrations import v11_remote_actions

    config = _files(tmp_path, event=OVER_MQTT_EVENT)
    before = {p.name: p.read_bytes() for p in tmp_path.glob("*.yaml")}

    def boom(*_args):
        raise ValueError("boom")

    monkeypatch.setattr(v11_remote_actions, "_file_edits", boom)
    with caplog.at_level(logging.WARNING):
        doc, version = run_migrations(load_yaml_file(str(config)), config_file=str(config))
    assert version == CURRENT_SCHEMA_VERSION
    assert _single(doc) == [{"action": "output", "boneio_output": "blk_abc_out_01"}]
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.yaml")} == before
    assert "config.yaml" in caplog.text and "boom" in caplog.text


def test_v11_read_back_mismatch_restores_every_file(tmp_path, monkeypatch):
    import boneio.core.config.yaml_util as yaml_util

    config = _files(tmp_path, event=OVER_MQTT_EVENT)
    before = {p.name: p.read_bytes() for p in tmp_path.glob("*.yaml")}
    doc = load_yaml_file(str(config))
    real, calls = yaml_util.load_yaml_file, []

    def load(path, *args, **kwargs):
        loaded = real(path, *args, **kwargs)
        if str(path) != str(config):  # an !include read on the way
            return loaded
        if sys._getframe(1).f_code is not _persist_v11.__code__:  # a later migration's own read
            return loaded
        calls.append(path)
        return {**loaded, "event": []} if len(calls) > 1 else loaded  # the read-back differs

    monkeypatch.setattr(yaml_util, "load_yaml_file", load)
    _, version = run_migrations(doc, config_file=str(config))
    assert version == CURRENT_SCHEMA_VERSION
    assert len(calls) == 2
    after = {p.name: p.read_bytes() for p in tmp_path.glob("*.yaml")}
    assert after == before  # config.yaml and remote_devices.yaml with its !secret, byte for byte
    assert b"!secret esp_key" in after["remote_devices.yaml"]
    assert b"config_version: 10" in after["config.yaml"]


def test_v11_esphome_block_that_is_not_a_mapping_is_not_a_light():
    broken = {"id": "esp", "name": "ESP", "protocol": "esphome_api", "esphome_api": "oops"}
    doc = migrate_v11_remote_actions(_doc({"action": "remote_output", "remote_device": "esp", "output_id": "lamp"},
                                          devices=[broken]))
    assert doc["remote_outputs"][0]["output_type"] == "switch"


def test_v11_hot_reload_migrates_in_memory_like_a_start(tmp_path):
    from boneio.core.config.config_helper import ConfigHelper

    config = tmp_path / "config.yaml"
    config.write_text(FLOW)
    helper = ConfigHelper(name="black", serial_override="blk0001", config_file_path=str(config))
    reloaded = helper.reload_config()
    assert config.read_bytes() == FLOW.encode()
    assert [(a["action"], a["boneio_output"]) for a in reloaded["event"][0]["actions"]["single"]] == [
        ("output", "esp_relay")]
    assert [e["id"] for e in reloaded["remote_outputs"]] == ["esp_relay"]


def test_v11_file_stamped_current_with_legacy_actions_still_loads(tmp_path):
    from boneio.core.config.yaml_util import load_config_from_file

    config = tmp_path / "config.yaml"
    config.write_text(FLOW.replace("config_version: 10", f"config_version: {CURRENT_SCHEMA_VERSION}"))
    loaded = load_config_from_file(str(config))
    assert [(a["action"], a["boneio_output"]) for a in loaded["event"][0]["actions"]["single"]] == [
        ("output", "esp_relay")]
    assert [e["id"] for e in loaded["remote_outputs"]] == ["esp_relay"]


def test_v11_panel_save_of_a_migrated_action_keeps_its_entry(tmp_path):
    """The panel shows the in-memory migration; saving an action on its entry writes the entry too."""
    from boneio.core.config.yaml_util import load_config_from_file, update_config_section

    config = tmp_path / "config.yaml"
    config.write_text(FLOW)
    load_config_from_file(str(config))
    event = [{"boneio_input": "in_01", "actions": {"single": [{"action": "output", "boneio_output": "esp_relay"}]}}]
    assert update_config_section(str(config), "event", event)["status"] == "success"

    doc = load_yaml_file(str(config))
    assert [(e["id"], e["device_id"], e["output_id"]) for e in doc["remote_outputs"]] == [("esp_relay", "esp", "relay")]
    loaded = load_config_from_file(str(config))
    assert [e["id"] for e in loaded["remote_outputs"]] == ["esp_relay"]


def test_v11_panel_save_not_naming_a_migrated_entry_leaves_remote_outputs_alone(tmp_path):
    from boneio.core.config.yaml_util import update_config_section

    config = tmp_path / "config.yaml"
    config.write_text(FLOW)
    assert update_config_section(str(config), "oled", {"enabled": False})["status"] == "success"
    assert "remote_outputs" not in load_yaml_file(str(config))

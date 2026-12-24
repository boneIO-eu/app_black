"""An open panel saves a section as a whole, so it has to hear of every change it did not make.

A reload tells of itself. These are the changes of the files that no reload
follows: the running controller stays as it is, so the panels hear only that
what is stored is new.
"""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import UploadFile

from boneio.core.manager import canopen
from boneio.webui.routes import (
    config_actions,
    config_backups,
    config_core,
    config_files,
    config_yaml_import,
    modbus,
    update,
)
from tests.unit.webui.test_config_never_stale import device, files  # noqa: F401 - fixtures

INPUTS = """binary_sensor: []
event:
- id: bell
  boneio_input: IN_02
"""


def _stored(*sections: str) -> dict:
    """What a panel is told: read these sections again, nothing that runs has changed."""
    return {"event_type": "config_reload", "sections": list(sections), "done": False}


def _add(device, text: str) -> None:
    config = device.files / "config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + text, encoding="utf-8")


@pytest.mark.parametrize("section, data", [
    ("lm75", [{"id": "rack", "address": 72}]),
    ("can", {"enabled": False}),
])
async def test_a_section_saved_for_the_next_start(device, section, data):
    """An agent and the panel reload nothing after such a save."""
    assert (await config_core.update_section_content(section, data))["status"] == "success"
    assert device.told == [_stored(section)]


async def test_a_section_the_saver_reloads_is_told_by_the_reload_only(device):
    """Each telling is a read of the whole configuration in every open panel."""
    await config_core.update_section_content("areas", [{"id": "hall", "name": "Hall"}])
    assert device.told == []


async def test_a_quick_action(device):
    _add(device, INPUTS)
    device.manager.inputs = SimpleNamespace(_inputs={})
    device.manager.outputs = device.manager.covers = None
    action = {"action": "mqtt", "topic": "door/bell", "action_mqtt_msg": "ring"}
    await config_actions.add_quick_action({"entity_id": "bell", "click_type": "single", "action_def": action})
    assert device.told == [_stored("event")]


async def test_the_inputs_wired_to_the_outputs(device):
    config = device.files / "config.yaml"
    output = "output:\n- id: lamp\n  boneio_output: out_01\n  output_type: light\n"
    config.write_text(config.read_text(encoding="utf-8").replace("output: []\n", output), encoding="utf-8")
    answer = await config_actions.apply_input_bindings({"mode": "none", "restore_state": True})
    assert answer["written"] == {"output": 1}
    assert device.told == [_stored("output")]


async def test_labels_of_a_modbus_device(device):
    _add(device, "modbus_devices:\n- id: meter\n  address: 1\n  model: sdm630\n")
    device.manager._config_file_path = device.path
    coordinator = SimpleNamespace(update_entity_labels=lambda labels: None)
    device.manager.modbus = SimpleNamespace(get_all_coordinators=lambda: {"meter": coordinator})
    await modbus.set_entity_labels("meter", {"voltage": "Mains"}, device.manager)
    assert device.told == [_stored("modbus_devices")]


async def _backup(device) -> Path:
    made = await config_backups.create_config_backup()
    # The one a restore makes first takes its name from the second it is made in.
    return Path(made["backup_path"]).rename(device.files / "backups" / "config_backup_good.tar.gz")


@pytest.mark.parametrize("how", ["from the list", "uploaded"])
async def test_a_restored_backup(device, how):
    good = await _backup(device)
    _add(device, "areas:\n- id: hall\n  name: Hall\n")
    if how == "from the list":
        restored = await config_backups.restore_config_backup(str(good), False, True)
    else:
        upload = UploadFile(io.BytesIO(good.read_bytes()), filename="backup.tar.gz")
        restored = await config_backups.restore_config(upload, False, True)
    assert restored["status"] == "success", restored
    assert device.told == [_stored("all")]


async def test_a_restore_that_fails_halfway(device, monkeypatch):
    """Part of the files are the backup's by then."""
    good = await _backup(device)

    def fail(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(config_backups, "keep_after_restore", fail)
    assert (await config_backups.restore_config_backup(str(good), False, True))["status"] == "error"
    assert device.told == [_stored("all")]


async def test_a_restore_that_changed_nothing_is_not_told(device):
    assert (await config_backups.restore_config_backup(str(device.files / "backups" / "none"), False, True))["status"] == "error"
    assert device.told == []


async def test_a_file_saved_in_the_editor(device):
    path = device.files / "devices" / "all.yaml"
    text = path.read_text(encoding="utf-8")
    await config_files.update_file_content("devices/all.yaml", {"content": text})
    assert device.told == [], "saved as it was"
    await config_files.update_file_content("devices/all.yaml", {"content": text + "  model: x\n"})
    assert device.told == [_stored("all")]


async def test_a_configuration_loaded_from_text(device):
    device.helper.set_restart_required = lambda name: None
    saved = await config_yaml_import.import_yaml(config_yaml_import.YamlImport(text="areas:\n- {id: hall, name: Hall}\n"))
    assert saved["saved"] == ["areas"]
    assert device.told == [_stored("areas")]


async def test_a_factory_reset_and_its_backup_put_back(device, monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / "boneio").mkdir(parents=True)
    (home / "boneio" / "config.yaml").write_text("boneio:\n  name: old\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    states = SimpleNamespace(backup=lambda path: None, start_over=lambda: None, restore=lambda path: True)
    monkeypatch.setattr(update, "states_of", lambda path: states)
    reset = await update.factory_reset(update.FactoryResetRequest(device_type="32x10", version="1.1"))
    assert reset["status"] == "success", reset
    assert device.told == [_stored("all")]
    partial = await update.partial_factory_reset(update.PartialResetRequest(device_type="32x10", files_to_replace=["output"]))
    assert partial["status"] == "success", partial
    back = await update.restore_config_backup(update.RestoreConfigBackupRequest(backup_path=reset["backup_path"]))
    assert back["status"] == "success", back
    assert device.told == [_stored("all")] * 3


async def _pushed(device, manager) -> None:
    can = canopen.CANopenManager(manager=manager, config={"mode": "slave"})
    can._on_sdo_config_write((device.files / "config.yaml").read_text(encoding="utf-8") + "areas: []\n")
    await asyncio.gather(*can._background_tasks)


async def test_a_configuration_pushed_over_can(device):
    device.manager._config_file_path = device.path
    device.manager.go.set()
    await _pushed(device, device.manager)
    start = _stored("all")
    assert device.told == [start, {**start, "done": True}, {"event_type": "states"}]


async def test_a_push_that_would_not_reload_is_told_all_the_same(device):
    device.manager._config_file_path = device.path
    device.manager.failure = "an output would not start"
    device.manager.go.set()
    await _pushed(device, device.manager)
    assert [message.get("done") for message in device.told] == [False, True, None]


async def test_a_push_without_the_panel_is_loaded(device, monkeypatch):
    """A slave without its own network has no web server to tell anybody."""
    monkeypatch.setattr(config_core, "_app_state", None)
    device.manager._config_file_path = device.path
    device.manager.go.set()
    await _pushed(device, device.manager)
    assert device.manager.started.is_set()
    assert device.told == []

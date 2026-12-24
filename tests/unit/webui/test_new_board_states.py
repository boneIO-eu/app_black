"""A board change starts without the old board's states, the final save included."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import MethodType, SimpleNamespace

import pytest

from boneio.core.auth.models import Role
from boneio.core.manager.manager import Manager
from boneio.core.state.manager import StateManager, state_file_path
from boneio.webui.routes import onboarding, system, update

HARDWARE = {"mcp_0x20_inverted": True}
OLD = {
    "output": {"out_01": True},
    "cover": {"blind": {"position": 40}},
    "virtual_energy": {"meter": {"energy": 12.5}},
    "hardware": HARDWARE,
}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "boneio").mkdir()
    return tmp_path


def test_the_state_file_stays_where_controllers_have_it():
    assert state_file_path("/home/boneio/boneio/config.yaml") == "/home/boneio/boneiostate.json"
    assert state_file_path("config.yaml") == "state.json"


def _running(home: Path, monkeypatch) -> SimpleNamespace:
    """A running controller, as far as its states go. Call on the event loop."""
    path = Path(state_file_path(str(home / "boneio" / "config.yaml")))
    path.write_text(json.dumps(OLD), encoding="utf-8")
    states = StateManager(str(path))
    manager = SimpleNamespace(_state_manager=states, state_manager=states)
    manager.sensors = SimpleNamespace(
        store_energy_totals=lambda: states.save_attribute("virtual_energy", "meter", {"energy": 13.0})
    )
    manager.save_before_exit = MethodType(Manager.save_before_exit, manager)
    monkeypatch.setattr(system, "_app_state", SimpleNamespace(manager=manager))
    return SimpleNamespace(path=path, states=states, manager=manager)


async def _stop(running: SimpleNamespace) -> dict:
    """What the relays going off and the restart still do; the file afterwards."""
    running.states.save_attribute("output", "out_01", False)
    await running.states.save_state()
    assert not await running.states.flush()
    running.manager.save_before_exit()
    return json.loads(running.path.read_text(encoding="utf-8"))


async def test_a_factory_reset_leaves_only_the_hardware_states(home, monkeypatch):
    running = _running(home, monkeypatch)
    request = update.FactoryResetRequest(device_type="32x10", version="1.1")
    assert (await update.factory_reset(request))["status"] == "success"
    assert json.loads(running.path.read_text(encoding="utf-8")) == {"hardware": HARDWARE}
    assert await _stop(running) == {"hardware": HARDWARE}


async def test_a_reset_with_nothing_to_copy_keeps_the_states(home, monkeypatch):
    running = _running(home, monkeypatch)
    monkeypatch.setattr(update.glob, "glob", lambda pattern: [])
    request = update.FactoryResetRequest(device_type="32x10", version="1.1")
    assert (await update.factory_reset(request))["status"] == "error"
    assert json.loads(running.path.read_text(encoding="utf-8")) == OLD


async def test_a_reset_without_a_running_manager_clears_the_file_too(home, monkeypatch):
    monkeypatch.setattr(system, "_app_state", None)
    path = Path(state_file_path(str(home / "boneio" / "config.yaml")))
    path.write_text(json.dumps(OLD), encoding="utf-8")
    request = update.FactoryResetRequest(device_type="32x10", version="1.1")
    assert (await update.factory_reset(request))["status"] == "success"
    assert json.loads(path.read_text(encoding="utf-8")) == {"hardware": HARDWARE}


async def test_the_wizard_leaves_only_the_hardware_states(home, monkeypatch):
    template = home / "templates" / "0.8" / "cover"
    template.mkdir(parents=True)
    (template / "config.yaml").write_text("# cover\n")
    (home / "boneio" / onboarding.BOARD_TYPE_PENDING).write_text("0.8\n")
    monkeypatch.setattr(onboarding, "FACTORY_TEMPLATE_DIR", home / "templates")
    monkeypatch.setattr(onboarding, "is_running_as_service", lambda: False)
    monkeypatch.setattr(onboarding, "_config_dir", home / "boneio")
    running = _running(home, monkeypatch)
    admin = SimpleNamespace(state=SimpleNamespace(role=Role.ADMIN))

    await onboarding.set_board_type(onboarding.BoardTypeRequest(type="cover"), admin, None)

    assert await _stop(running) == {"hardware": HARDWARE}


def _reset() -> update.FactoryResetRequest:
    return update.FactoryResetRequest(device_type="32x10", version="1.1")


def _old_config(home: Path) -> None:
    (home / "boneio" / "config.yaml").write_text("boneio:\n  name: old\n")


async def _restore(backup_path: str) -> None:
    request = update.RestoreConfigBackupRequest(backup_path=backup_path)
    assert (await update.restore_config_backup(request))["status"] == "success"


async def test_restoring_the_backup_of_a_reset_brings_the_states_back(home, monkeypatch):
    _old_config(home)
    running = _running(home, monkeypatch)
    backup = (await update.factory_reset(_reset()))["backup_path"]
    await _restore(backup)
    assert json.loads(running.path.read_text(encoding="utf-8")) == OLD
    # Neither the relays going off nor the final save takes them away again.
    assert await _stop(running) == OLD


async def test_the_states_come_back_after_a_restart_too(home, monkeypatch):
    _old_config(home)
    running = _running(home, monkeypatch)
    backup = (await update.factory_reset(_reset()))["backup_path"]
    # The new board runs and has states of its own.
    running.path.write_text(json.dumps({"hardware": {"mcp_0x21_inverted": False}, "output": {"out_01": False}}))
    states = StateManager(str(running.path))
    running.manager._state_manager = running.manager.state_manager = states
    running.manager.sensors = SimpleNamespace(store_energy_totals=lambda: None)
    running.states = states
    await _restore(backup)
    after = await _stop(running)
    # How the relays switch is the controller's now, not the backup's.
    assert after == {**OLD, "hardware": {"mcp_0x21_inverted": False}}


async def test_a_backup_without_states_leaves_them_alone(home, monkeypatch):
    running = _running(home, monkeypatch)
    backup = home / "old_backup"
    backup.mkdir()
    (backup / "config.yaml").write_text("boneio:\n  name: old\n")
    await _restore(str(backup))
    assert json.loads(running.path.read_text(encoding="utf-8")) == OLD
    running.states.save_attribute("output", "out_02", True)
    running.manager.save_before_exit()
    assert json.loads(running.path.read_text(encoding="utf-8"))["output"] == {"out_01": True, "out_02": True}


async def test_states_that_cannot_be_restored_are_told_in_the_answer(home, monkeypatch):
    _running(home, monkeypatch)
    backup = home / "backup"
    backup.mkdir()
    (backup / "config.yaml").write_text("boneio:\n  name: old\n")
    (backup / update.STATE_BACKUP).write_text("{broken")
    answer = await update.restore_config_backup(update.RestoreConfigBackupRequest(backup_path=str(backup)))
    assert (answer["status"], answer["restart_required"], answer["states_restored"]) == ("success", True, False)
    assert "states" in answer["message"]


async def test_a_reset_that_fails_while_copying_can_be_restored(home, monkeypatch):
    _old_config(home)
    running = _running(home, monkeypatch)
    real_copy = update.shutil.copy2

    def _no_templates(source, target):
        if "factory_config" in str(source):
            raise OSError("disk full")
        return real_copy(source, target)

    monkeypatch.setattr(update.shutil, "copy2", _no_templates)
    assert (await update.factory_reset(_reset()))["status"] == "error"
    monkeypatch.setattr(update.shutil, "copy2", real_copy)
    (backup,) = (home / "boneio_config_backups").iterdir()
    await _restore(str(backup))
    assert await _stop(running) == OLD


async def test_a_state_file_that_cannot_be_written_is_said(home, monkeypatch, caplog):
    running = _running(home, monkeypatch)
    monkeypatch.setattr(running.states, "_replace_file", lambda payload: False)
    assert running.states.start_over() is False
    assert "old states" in caplog.text


async def test_the_wizard_clears_the_states_before_the_new_configuration(home, monkeypatch):
    (home / "boneio" / onboarding.BOARD_TYPE_PENDING).write_text("0.8\n")
    template = home / "templates" / "0.8" / "cover"
    template.mkdir(parents=True)
    (template / "config.yaml").write_text("# cover\n")
    monkeypatch.setattr(onboarding, "FACTORY_TEMPLATE_DIR", home / "templates")
    monkeypatch.setattr(onboarding, "is_running_as_service", lambda: False)
    monkeypatch.setattr(onboarding, "_config_dir", home / "boneio")
    running = _running(home, monkeypatch)
    seen = []
    monkeypatch.setattr(
        onboarding, "_install_board_config", lambda *args: seen.append(json.loads(running.path.read_text()))
    )
    admin = SimpleNamespace(state=SimpleNamespace(role=Role.ADMIN))

    await onboarding.set_board_type(onboarding.BoardTypeRequest(type="cover"), admin, None)

    assert seen == [{"hardware": HARDWARE}]

"""Every way the process ends on purpose stores the energy totals and the states first.

A restart from the panel, an update and a rollback leave through ``os._exit``,
which runs none of the runner's shutdown.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import BackgroundTasks

from boneio import runner
from boneio.components.output.buzzer import BuzzerOutput
from boneio.core.manager import update as update_manager
from boneio.core.manager.manager import Manager
from boneio.core.state.manager import StateManager
from boneio.webui.routes import system
from boneio.webui.routes import update as update_routes


class _Exited(BaseException):
    """The process has ended."""


@pytest.fixture
async def manager(tmp_path):
    """A manager with one energy total in memory only, and a save of an output's state still pending."""
    manager = Manager.__new__(Manager)
    manager._state_manager = states = StateManager(str(tmp_path / "state.json"))
    manager.sensors = SimpleNamespace(
        store_energy_totals=lambda: states.save_attribute("virtual_energy", "lamp", {"energy": 12.5})
    )
    states.save_attribute("output", "lamp", True)
    return manager


@pytest.fixture
def on_disk(tmp_path, monkeypatch):
    """What the state file held when the process ended."""
    seen = []

    def leave(_code):
        path = tmp_path / "state.json"
        seen.append(json.loads(path.read_text(encoding="utf-8")) if path.exists() else None)
        raise _Exited

    for module in (system, update_routes, update_manager):
        monkeypatch.setattr(module.os, "_exit", leave)
        monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())
    return seen


SAVED = [{"output": {"lamp": True}, "virtual_energy": {"lamp": {"energy": 12.5}}}]


async def test_a_restart_from_the_panel(manager, on_disk, monkeypatch):
    monkeypatch.setattr(system, "is_running_as_service", lambda: True)
    monkeypatch.setattr(system, "CONFIG_WRITE_LOCK", threading.RLock())
    monkeypatch.setattr(system, "_app_state", SimpleNamespace(web_server=object(), manager=manager))
    tasks = BackgroundTasks()
    assert await system.restart_service(tasks) == {"status": "success"}
    with pytest.raises(_Exited):
        await tasks()
    assert on_disk == SAVED


async def test_a_rollback(manager, on_disk, monkeypatch):
    monkeypatch.setattr(update_routes, "is_running_as_service", lambda: True)
    monkeypatch.setattr(update_routes.os.path, "exists", lambda _path: True)
    monkeypatch.setattr(update_routes.subprocess, "run", MagicMock(return_value=SimpleNamespace(returncode=0)))
    tasks = BackgroundTasks()
    await update_routes.rollback_update(update_routes.RollbackRequest(version="1.0.0"), tasks, manager)
    with pytest.raises(_Exited):
        await tasks()
    assert on_disk == SAVED


async def test_an_update(manager, on_disk, monkeypatch, tmp_path):
    process = MagicMock(returncode=0, communicate=AsyncMock(return_value=(b"Version: 9.9.9", b"")))
    monkeypatch.setattr(update_manager.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    monkeypatch.setattr(update_manager.os.path, "exists", lambda _path: True)
    monkeypatch.setattr(update_manager, "UPDATE_FLAG_PATH", tmp_path / "updated")
    updater = update_manager.UpdateManager.__new__(update_manager.UpdateManager)
    updater._manager = manager
    updater._update_running = False
    updater._publish_update_progress = AsyncMock()
    with pytest.raises(_Exited):
        await updater.perform_update(target_version="9.9.9")
    assert on_disk == SAVED


async def test_totals_that_cannot_be_counted_do_not_keep_the_states_from_disk(manager, tmp_path):
    manager.sensors.store_energy_totals = MagicMock(side_effect=RuntimeError("no sensors"))
    manager.save_before_exit()
    assert json.loads((tmp_path / "state.json").read_text(encoding="utf-8")) == {"output": {"lamp": True}}


async def test_a_melody_ends_with_the_process(manager, tmp_path):
    """``os._exit`` runs no exit hooks, and the buzzer would sound until the next start."""
    pin = tmp_path / "brightness"
    buzzer = BuzzerOutput(sysfs_path=str(pin), id="b", event_bus=MagicMock(), topic_prefix="b", message_bus=MagicMock())
    buzzer.play_melody("error")
    while pin.read_text() != "1":
        await asyncio.sleep(0.001)
    manager.save_before_exit()
    assert pin.read_text() == "0"


def test_the_runner_saves_before_it_takes_anything_down():
    """What stops after it may switch outputs off, and that is not what was running."""
    source = Path(runner.__file__).read_text(encoding="utf-8")
    assert 0 < source.index("manager.save_before_exit()") < source.index("await manager.stop()")

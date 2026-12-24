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


async def test_a_reset_that_fails_keeps_the_states(home, monkeypatch):
    running = _running(home, monkeypatch)

    def _no_copy(*args):
        raise OSError("disk full")

    monkeypatch.setattr(update.shutil, "copy2", _no_copy)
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

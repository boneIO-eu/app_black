"""A configuration that does not load can be repaired with what the panel and an agent have.

GET answers why it does not load. Nothing that could put it right may depend
on it: a save of the section, a proposal, a backup.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from boneio.core.auth.models import Role
from boneio.core.config.secret_masking import MASK
from boneio.core.config.yaml_util import load_yaml_file
from boneio.webui.routes import config_backups, config_core, config_yaml_import, proposals, system
from tests.unit.webui.test_config_never_stale import _ids, device, files  # noqa: F401 - fixtures

EVENT = {"id": "door", "pin": "P8_31", "actions": {}}


@pytest.fixture(params=["loaded", "failed reload"])
async def broken(request, device):
    """``await broken(how)`` leaves files that do not load; the section to repair and what the reason names."""

    async def leave(how: str):
        config = device.files / "config.yaml"
        (device.files / "event.yaml").write_text("[]\n", encoding="utf-8")
        (device.files / "secrets.yaml").write_text("broker: s3cret\n", encoding="utf-8")
        config.write_text(config.read_text() + "event: !include event.yaml\nmqtt:\n  host: localhost\n"
                          "  password: !secret broker\n", encoding="utf-8")
        device.manager.go.set()
        await config_core.reload_configuration(["remote_devices"])
        if how == "secret":
            (device.files / "secrets.yaml").write_text("other: x\n", encoding="utf-8")
        elif how == "missing":
            (device.files / "event.yaml").unlink()
        elif how == "syntax":
            (device.files / "event.yaml").write_text("- id: [door\n", encoding="utf-8")
        if request.param == "failed reload":
            with pytest.raises(HTTPException):
                await config_core.reload_configuration(["remote_devices"])
            assert device.helper.config_in_memory is False
        return {
            "secret": ("mqtt", {"host": "localhost", "password": "new"}, ["broker", "config.yaml", "line 11"]),
            "missing": ("event", [EVENT], ["event.yaml", "config.yaml", "line 8"]),
            "syntax": ("event", [EVENT], ["event.yaml", "line 2"]),
        }[how]

    return leave


HOW = pytest.mark.parametrize("how", ["secret", "missing", "syntax"])


@HOW
async def test_a_section_save_repairs_what_does_not_load(device, broken, how):
    section, data, names = await broken(how)
    with pytest.raises(HTTPException) as err:
        await config_core.get_parsed_config()
    assert err.value.status_code == 500
    assert all(name in err.value.full for name in names), err.value.full

    checked = await config_core.validate_section_content(section, data)
    assert checked == {"valid": True, "errors": []}
    assert (await config_core.update_section_content(section, data))["status"] == "success"
    config = (await config_core.get_parsed_config())["config"]
    assert (config["mqtt"]["host"], len(config["event"])) == ("localhost", len(data) if section == "event" else 0)


async def test_an_included_output_section_is_repaired_too(device):
    config = device.files / "config.yaml"
    (device.files / "output.yaml").write_text("[]\n", encoding="utf-8")
    config.write_text(config.read_text().replace("output: []", "output: !include output.yaml"), encoding="utf-8")
    await config_core.get_parsed_config()
    (device.files / "output.yaml").write_text("- id: [x\n", encoding="utf-8")
    lamp = {"name": "Hall", "boneio_output": "OUT_01", "output_type": "light"}
    assert (await config_core.update_section_content("output", [lamp]))["status"] == "success"
    assert await _ids("output") == ["OUT_01"]


async def test_a_save_beside_what_does_not_load_keeps_its_masked_password(device, broken):
    await broken("syntax")
    await config_core.update_section_content("mqtt", {"host": "other", "password": MASK})
    assert "password: !secret broker" in (device.files / "config.yaml").read_text(encoding="utf-8")
    assert (device.files / "secrets.yaml").read_text(encoding="utf-8") == "broker: s3cret\n"


async def test_a_section_with_secrets_is_repaired_in_the_panel_not_by_a_proposal(device, broken):
    section, data, _ = await broken("secret")
    person = SimpleNamespace(state=SimpleNamespace(user="pawel"))
    filed = await proposals.file_proposal(section, data, "", person)
    with pytest.raises(HTTPException) as err:
        await proposals.approve_proposal(filed["id"], person, proposals.Approval(force=True))
    assert err.value.status_code == 400
    assert (await config_core.update_section_content(section, data))["status"] == "success"
    await config_core.get_parsed_config()


@pytest.mark.parametrize("how", ["missing", "syntax"])
async def test_a_proposal_can_repair_what_does_not_load_once_confirmed(device, broken, how):
    section, data, names = await broken(how)
    person = SimpleNamespace(state=SimpleNamespace(user="pawel"))
    filed = await proposals.file_proposal(section, data, "", person)
    [listed] = (await proposals.list_proposals())["proposals"]
    assert listed["stale"] is True and listed["diff"]
    with pytest.raises(HTTPException) as err:
        await proposals.approve_proposal(filed["id"], person, None)
    assert err.value.status_code == 409 and err.value.detail["stale"] is True
    assert all(name in err.value.detail["message"] for name in names)
    approved = await proposals.approve_proposal(filed["id"], person, proposals.Approval(force=True))
    assert approved["status"] == "success"
    await config_core.get_parsed_config()


@HOW
async def test_a_yaml_import_and_a_reload_say_why_it_does_not_load(device, broken, how):
    _, _, names = await broken(how)
    with pytest.raises(HTTPException) as err:
        await config_yaml_import.preview_yaml_import(config_yaml_import.YamlImport(text="areas: []\n"))
    assert err.value.status_code == 409
    assert all(name in err.value.detail["message"] for name in names)
    with pytest.raises(HTTPException) as err:
        await config_core.reload_configuration(["remote_devices"])
    assert all(name in err.value.full for name in names)


@HOW
async def test_a_backup_brings_back_a_configuration_that_loads(device, broken, how):
    backup = await config_backups.create_config_backup()
    assert backup["status"] == "success"
    # The one a restore makes first takes its name from the second it is made in.
    good = Path(backup["backup_path"]).rename(device.files / "backups" / "config_backup_good.tar.gz")
    await broken(how)
    restored = await config_backups.restore_config_backup(str(good), False, True)
    assert restored["status"] == "success", restored
    assert await _ids("remote_devices") == ["garage"]


@HOW
async def test_the_panel_still_offers_the_settings(device, broken, how):
    """Its menu leaves them out for a controller without a ``boneio`` section."""
    await broken(how)
    init = await system.get_init(SimpleNamespace(state=SimpleNamespace()), device.helper)
    assert init["has_boneio"] is True


# ------------------------------------------------- never an older value back


def _secret(device) -> str:
    return load_yaml_file(str(device.files / "secrets.yaml"))["broker"]


async def _break(device, reload: bool) -> None:
    """Another section's file stops loading; with ``reload`` a failed reload emptied what runs as well."""
    (device.files / "event.yaml").write_text("- id: [door\n", encoding="utf-8")
    if reload:
        with pytest.raises(HTTPException):
            await config_core.reload_configuration(["remote_devices"])


@pytest.fixture
async def house(device):
    """Files that load and run: a broker password in secrets.yaml, events in a file of their own."""
    config = device.files / "config.yaml"
    (device.files / "event.yaml").write_text("[]\n", encoding="utf-8")
    (device.files / "secrets.yaml").write_text("broker: first\n", encoding="utf-8")
    config.write_text(config.read_text() + "event: !include event.yaml\nmqtt:\n  host: localhost\n"
                      "  password: !secret broker\n", encoding="utf-8")
    device.manager.go.set()
    await config_core.reload_configuration(["remote_devices"])
    return device


RELOAD = pytest.mark.parametrize("reload", [False, True], ids=["loaded", "failed reload"])


@RELOAD
async def test_a_password_changed_by_hand_is_not_undone_beside_a_broken_file(house, reload):
    (house.files / "secrets.yaml").write_text("broker: by-hand\n", encoding="utf-8")
    await config_core.get_parsed_config()
    await _break(house, reload)
    await config_core.update_section_content("mqtt", {"host": "other", "password": MASK})
    assert _secret(house) == "by-hand"


@RELOAD
async def test_a_password_saved_beside_a_broken_file_is_not_undone_by_the_next_save(house, reload):
    await _break(house, reload)
    await config_core.update_section_content("mqtt", {"host": "localhost", "password": "second"})
    await config_core.update_section_content("mqtt", {"host": "other", "password": MASK})
    assert _secret(house) == "second"


async def test_a_password_saved_just_before_a_file_broke_is_not_undone(house):
    await config_core.update_section_content("mqtt", {"host": "localhost", "password": "second"})
    await _break(house, False)  # nobody read the files in between
    await config_core.update_section_content("mqtt", {"host": "other", "password": MASK})
    assert _secret(house) == "second"


@RELOAD
async def test_a_key_without_names_does_not_undo_a_rename_beside_a_broken_file(house, reload):
    key = SimpleNamespace(name="agent", owner="pawel", effective_permissions=lambda: {"names": False, "areas": True})
    agent = SimpleNamespace(state=SimpleNamespace(api_key=key), client=None)
    before = load_yaml_file(str(house.files / "config.yaml"))["remote_devices"]
    devices = house.files / "devices" / "all.yaml"
    devices.write_text(devices.read_text().replace("name: Garage", "name: Workshop"), encoding="utf-8")
    await config_core.get_parsed_config()
    await _break(house, reload)
    with pytest.raises(HTTPException) as err:
        await config_core.update_section_content("remote_devices", before, agent)
    assert err.value.status_code == 403
    assert "name: Workshop" in devices.read_text()


async def test_what_was_saved_beside_a_broken_file_is_read_again_once_it_loads(house):
    await _break(house, False)
    await config_core.update_section_content("areas", [{"id": "hall", "name": "Hall"}])
    (house.files / "event.yaml").write_text("[]\n", encoding="utf-8")
    config = house.files / "config.yaml"
    config.write_text(config.read_text().replace("name: Hall", "name: Lobby"), encoding="utf-8")
    assert (await config_core.get_parsed_config())["config"]["areas"] == [{"id": "hall", "name": "Lobby"}]


# ------------------------------------------------------- who is told what


@pytest.fixture
def panel(device):
    """The configuration routes as the application serves them; ``panel(role=..., api_key=...)`` is who asks."""
    from boneio.webui import app as app_module

    app = FastAPI(exception_handlers={
        config_core.ReasonError: app_module.app.exception_handlers[config_core.ReasonError]})
    caller: dict = {}

    @app.middleware("http")
    async def who(request: Request, call_next):
        for name, value in caller.items():
            setattr(request.state, name, value)
        return await call_next(request)

    app.include_router(config_core.router)

    def as_(**state):
        caller.clear()
        caller.update(state)
        return TestClient(app)

    return as_


@pytest.mark.parametrize("value", ["!secret hunter2", "!!hunter2", "!!int hunter2", "!!bool hunter2", "{hunter2: [x}"])
@pytest.mark.parametrize("where", ["config.yaml", "mqtt.yaml"])
def test_only_an_administrator_is_told_what_stands_where_it_does_not_load(device, panel, value, where):
    config = device.files / "config.yaml"
    text = config.read_text()
    if where == "config.yaml":
        line = 9
        config.write_text(text + f"mqtt:\n  password: {value}\n", encoding="utf-8")
    else:
        line = 1
        config.write_text(text + "mqtt: !include mqtt.yaml\n", encoding="utf-8")
        (device.files / where).write_text(f"password: {value}\n", encoding="utf-8")
    device.manager.go.set()
    key = SimpleNamespace(name="agent", owner="pawel", effective_permissions=dict)
    asked = (("get", "/api/config", None), ("post", "/api/config/reload", ["remote_devices"]))
    for method, path, body in asked:
        for who in ({"role": Role.VIEWER}, {"api_key": key}):
            answer = panel(**who).request(method, path, json=body)
            assert answer.status_code == 500
            assert "hunter2" not in answer.text
            assert f"{where}, line {line}" in answer.json()["detail"], answer.text
        answer = panel(role=Role.ADMIN).request(method, path, json=body)
        assert f"{where}, line {line}" in answer.json()["detail"]
        assert "hunter2" in answer.json()["detail"] or value.startswith("{")


def test_a_key_that_saves_into_a_broken_file_is_not_shown_it(device, panel):
    config = device.files / "config.yaml"
    config.write_text(config.read_text() + "mqtt:\n  password: !!hunter2\n", encoding="utf-8")
    key = SimpleNamespace(name="agent", owner="pawel", effective_permissions=lambda: {"names": True, "areas": True})
    for method, path, body in (
        ("put", "/api/config/areas", [{"id": "hall", "name": "Hall"}]),
        ("post", "/api/config/remote_outputs/append",
         [{"id": "lamp", "remote_source": "mqtt", "device_id": "garage", "output_id": "o", "output_type": "light"}]),
    ):
        answer = panel(api_key=key).request(method, path, json=body)
        assert answer.status_code == 500
        assert "hunter2" not in answer.text and "config.yaml, line 9" in answer.json()["detail"], answer.text
        answer = panel(role=Role.ADMIN).request(method, path, json=body)
        assert "hunter2" in answer.json()["detail"]


async def test_the_manager_tells_place_and_reason_apart(device):
    from boneio.core.manager import Manager

    config = device.files / "config.yaml"
    config.write_text(config.read_text() + "mqtt:\n  password: !!hunter2\n", encoding="utf-8")
    manager = Manager.__new__(Manager)
    manager._config_helper = device.helper
    manager._reload_reasons, manager._hardware_errors = {}, []
    for part in ("outputs", "covers", "inputs", "modbus", "sensors", "irrigation", "display"):
        setattr(manager, part, MagicMock())
    result = await manager._reload_config_locked(["remote_devices"])
    assert "hunter2" not in manager.failed_reloads["remote_devices"].for_readers
    assert "hunter2" not in result["message"] and "hunter2" in result["reason"]


async def test_the_check_of_the_file_tells_only_an_administrator_what_is_wrong(device, monkeypatch):
    from boneio.core.config.yaml_util import load_config_from_file

    config = device.files / "config.yaml"
    config.write_text(config.read_text() + "mqtt:\n  password: !!hunter2\n", encoding="utf-8")
    monkeypatch.setattr(system, "_app_state", SimpleNamespace(yaml_config_file=device.path))
    monkeypatch.setattr(system, "load_config_from_file", load_config_from_file)
    viewer = await system.check_configuration(SimpleNamespace(state=SimpleNamespace(role=Role.VIEWER)))
    assert viewer["status"] == "error"
    assert "hunter2" not in viewer["message"] and "config.yaml, line 9" in viewer["message"]
    admin = await system.check_configuration(SimpleNamespace(state=SimpleNamespace(role=Role.ADMIN)))
    assert "hunter2" in admin["message"]

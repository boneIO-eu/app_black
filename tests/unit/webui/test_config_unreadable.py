"""A configuration that does not load can be repaired with what the panel and an agent have.

GET answers why it does not load. Nothing that could put it right may depend
on it: a save of the section, a proposal, a backup.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from boneio.core.config.secret_masking import MASK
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
    assert all(name in err.value.detail for name in names), err.value.detail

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


@HOW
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
    assert all(name in err.value.detail for name in names)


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

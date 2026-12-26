"""What GET /api/config answers is never older than the files were when it was asked.

A real ConfigHelper on real files; the manager's reload waits for the test to
let it go, as the one on a controller takes its time.
"""

from __future__ import annotations

import asyncio
import os
import threading
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from boneio.core.config import config_helper as config_helper_module
from boneio.core.config import yaml_util
from boneio.core.config.config_helper import ConfigHelper
from boneio.webui.routes import config_core, proposals

HEAD = """boneio:
  name: test
  device_type: 32x10A
  version: 1.1
  config_version: 12
output: []
"""
GARAGE = "- id: garage\n  name: Garage\n  protocol: mqtt\n  device_type: boneio_black\n"
CELLAR = "- id: cellar\n  name: Cellar\n  protocol: mqtt\n  device_type: boneio_black\n"
LAMP = {"id": "lamp", "remote_source": "mqtt", "device_id": "garage", "output_id": "out_1", "output_type": "light"}
SOCKET = {**LAMP, "id": "socket", "output_id": "out_2", "output_type": "switch"}


class _Manager:
    """Reads the files again as the real one does, once ``go`` is set."""

    def __init__(self, helper: ConfigHelper) -> None:
        self.config_helper = helper
        self.started = asyncio.Event()
        self.go = asyncio.Event()
        self.failure: str | None = None

    def reload_failed(self, _section: str) -> bool:
        return False

    async def reload_config(self, reload_sections=None) -> dict:
        self.started.set()
        await self.go.wait()
        try:
            await asyncio.to_thread(self.config_helper.reload_config)
        except Exception as err:  # noqa: BLE001 - as Manager.reload_config
            self.config_helper._config_cache = None
            return {"status": "error", "message": str(err), "reason": getattr(err, "reason", str(err))}
        if self.failure:
            return {"status": "error", "message": self.failure}
        return {"status": "success"}


@pytest.fixture
def files(tmp_path):
    """The configuration's folder: remote_devices in an included file, the rest in config.yaml."""
    (tmp_path / "config.yaml").write_text(HEAD + "remote_devices: !include devices/all.yaml\n", encoding="utf-8")
    (tmp_path / "devices").mkdir()
    (tmp_path / "devices" / "all.yaml").write_text(GARAGE, encoding="utf-8")
    return tmp_path


@pytest.fixture
async def device(files, monkeypatch):
    path = str(files / "config.yaml")
    helper = ConfigHelper(config_file_path=path)
    helper.get_config()  # as the manager does while it is built
    manager = _Manager(helper)
    told: list[dict] = []

    async def broadcast(message):
        told.append(message)

    async def states(_manager):
        told.append({"event_type": "states"})

    def full_load(*args, **kwargs):
        raise AssertionError("a request waits for the full validation")

    monkeypatch.setattr(config_core, "_app_state", SimpleNamespace(manager=manager, yaml_config_file=path))
    monkeypatch.setattr(config_core, "_websocket_manager", SimpleNamespace(broadcast=broadcast))
    monkeypatch.setattr(config_core, "_broadcast_states", states)
    monkeypatch.setattr(config_core, "_schedule_debounced_cache_rebuild", lambda _file: None)
    monkeypatch.setattr(config_core, "load_config_from_file", full_load)
    monkeypatch.setattr(config_helper_module, "load_config_from_file", full_load)
    config_core.invalidate_config_cache()
    yield SimpleNamespace(manager=manager, helper=helper, files=files, path=path, told=told)
    config_core.invalidate_config_cache()


async def _ids(section: str) -> list[str]:
    config = (await config_core.get_parsed_config())["config"]
    return [entry["id"] for entry in config.get(section) or []]


async def test_a_read_between_the_write_and_the_end_of_the_reload_has_the_entry(device):
    assert await _ids("remote_outputs") == []
    append = asyncio.create_task(config_core.append_section_entries("remote_outputs", [LAMP]))
    await device.manager.started.wait()

    assert await _ids("remote_outputs") == ["lamp"]

    device.manager.go.set()
    assert await append == {"written": True, "reloaded": True, "applied": True}
    assert await _ids("remote_outputs") == ["lamp"]


async def test_two_at_once_during_the_reload_both_have_the_entry_from_one_load(device, monkeypatch):
    append = asyncio.create_task(config_core.append_section_entries("remote_outputs", [LAMP]))
    await device.manager.started.wait()
    loads = []
    load = config_helper_module.load_yaml_file
    monkeypatch.setattr(config_helper_module, "load_yaml_file", lambda name: loads.append(name) or load(name))

    assert await asyncio.gather(_ids("remote_outputs"), _ids("remote_outputs")) == [["lamp"], ["lamp"]]
    assert len(loads) == 1

    device.manager.go.set()
    await append


async def test_a_read_begun_before_the_write_is_not_kept_for_the_next(device, monkeypatch):
    """It read the old file; the answer may be old, what is served next may not."""
    reading, written = threading.Event(), threading.Event()
    load = config_helper_module.load_yaml_file

    def slow(name):
        loaded = load(name)
        reading.set()
        assert written.wait(5)
        return loaded

    monkeypatch.setattr(config_helper_module, "load_yaml_file", slow)
    (device.files / "devices" / "all.yaml").write_text(GARAGE + "  model: x\n", encoding="utf-8")
    early = asyncio.create_task(_ids("remote_devices"))
    assert await asyncio.to_thread(reading.wait, 5)
    (device.files / "devices" / "all.yaml").write_text(GARAGE + CELLAR, encoding="utf-8")
    written.set()
    assert await early == ["garage"]
    assert await _ids("remote_devices") == ["garage", "cellar"]


@pytest.mark.parametrize("where, tag", [
    ("devices/all.yaml", None),
    ("devices/house/cellar.yaml", "!include 'house/cellar.yaml'"),
    ("devices/the house/cellar.yaml", "!include the house/cellar.yaml  # below"),
    ("devices/house/floor/cellar.yaml", "!include_dir_merge_list house"),
])
async def test_a_write_nobody_announced_is_served(device, where, tag):
    """The file editor, a hand edit or a push over CAN: into an included file, however deep."""
    if tag:
        (device.files / where).parent.mkdir(parents=True)
        (device.files / where).write_text(GARAGE, encoding="utf-8")
        (device.files / "devices" / "all.yaml").write_text(tag + "\n", encoding="utf-8")
    assert await _ids("remote_devices") == ["garage"]
    (device.files / where).write_text(GARAGE + CELLAR, encoding="utf-8")
    assert await _ids("remote_devices") == ["garage", "cellar"]


async def test_a_file_put_back_with_its_old_date_is_served(device):
    old = device.files / "devices" / "all.yaml"
    before = old.stat()
    old.write_text(GARAGE + CELLAR, encoding="utf-8")
    assert await _ids("remote_devices") == ["garage", "cellar"]
    old.write_text(GARAGE, encoding="utf-8")
    os.utime(old, ns=(before.st_atime_ns, before.st_mtime_ns - 10**12))
    assert await _ids("remote_devices") == ["garage"]


async def test_a_section_save_does_not_hide_what_another_wrote(device):
    """The save puts its section in the running configuration; the file has more that is new."""
    (device.files / "devices" / "all.yaml").write_text(GARAGE + CELLAR, encoding="utf-8")
    await config_core.update_section_content("areas", [{"id": "hall", "name": "Hall"}])
    assert await _ids("areas") == ["hall"]
    assert await _ids("remote_devices") == ["garage", "cellar"]


async def test_the_last_of_two_saves_is_served_whichever_is_told_last(device):
    append = config_core.edit_config_section

    def put(entries):
        return append(device.path, lambda config: (config.update(remote_outputs=entries), ("remote_outputs", None))[1])

    _, first, _ = put([LAMP])
    _, second, _ = put([LAMP, SOCKET])
    config_core.invalidate_config_cache("remote_outputs", second)
    config_core.invalidate_config_cache("remote_outputs", first)
    assert await _ids("remote_outputs") == ["lamp", "socket"]


async def test_a_reload_that_ends_during_a_section_s_change_is_not_undone(device, monkeypatch):
    """The panel's save and a pairing at once: what was paired still runs."""
    (device.files / "devices" / "all.yaml").write_text(GARAGE + CELLAR, encoding="utf-8")
    strip = config_helper_module.strip_default_values
    monkeypatch.setattr(config_helper_module, "strip_default_values",
                        lambda *args: (device.helper.reload_config(), strip(*args))[1])
    device.helper.update_config_section("areas", [{"id": "hall", "name": "Hall"}])
    running = device.helper.get_config()
    assert running["areas"] == [{"id": "hall", "name": "Hall"}]
    assert [e["id"] for e in running["remote_devices"]] == ["garage", "cellar"]


async def test_after_a_reload_that_failed_the_new_configuration_is_served_and_told(device):
    device.manager.failure = "a device would not start"
    device.manager.go.set()
    assert await config_core.append_section_entries("remote_outputs", [LAMP]) == {
        "written": True, "reloaded": False, "applied": False,
        "not_applied": [{"section": "remote_outputs", "error": "a device would not start"}]}
    assert await _ids("remote_outputs") == ["lamp"]
    assert [m["event_type"] for m in device.told] == ["config_reload", "config_reload", "states"]


async def test_a_file_that_does_not_load_is_an_error_until_it_does(device):
    included = device.files / "devices" / "all.yaml"
    assert await _ids("remote_devices") == ["garage"]
    included.write_text("- id: [garage\n", encoding="utf-8")
    for _ in range(2):
        with pytest.raises(HTTPException) as err:
            await config_core.get_parsed_config()
        assert err.value.status_code == 500
    device.manager.go.set()
    with pytest.raises(HTTPException):
        await config_core.reload_configuration(["remote_devices"])
    included.write_text(GARAGE + CELLAR, encoding="utf-8")
    assert await _ids("remote_devices") == ["garage", "cellar"]


async def test_the_panels_are_told_when_a_reload_starts_and_when_it_is_done(device):
    """At the start the configuration is new already; the lists of devices are whole only at the end."""
    reload = asyncio.create_task(config_core.reload_configuration(["remote_devices"]))
    await device.manager.started.wait()
    start = {"event_type": "config_reload", "sections": ["remote_devices"], "done": False}
    assert device.told == [start]
    device.manager.go.set()
    await reload
    assert device.told == [start, {**start, "done": True}, {"event_type": "states"}]


async def test_a_reload_whose_request_is_cancelled_still_tells_its_end(device):
    reload = asyncio.create_task(config_core.reload_configuration(["remote_devices"]))
    await device.manager.started.wait()
    reload.cancel()
    await asyncio.sleep(0)
    reload.cancel()  # as a cancel scope does, at every wait
    with pytest.raises(asyncio.CancelledError):
        await reload
    for _ in range(5):
        await asyncio.sleep(0)
    assert [m.get("done") for m in device.told] == [False, True, None]


async def test_a_panel_that_cannot_be_told_does_not_stop_the_reload(device, monkeypatch):
    async def broadcast(_message):
        raise OSError("gone")

    monkeypatch.setattr(config_core, "_websocket_manager", SimpleNamespace(broadcast=broadcast))
    device.manager.go.set()
    assert await config_core.reload_configuration(["remote_devices"]) == {"status": "success"}


async def test_the_checks_of_a_save_and_a_proposal_see_the_file(device):
    """An id given since is taken, and the section a proposal is compared with is the one in the file."""
    before = await proposals._current("remote_devices")
    (device.files / "devices" / "all.yaml").write_text(GARAGE + CELLAR, encoding="utf-8")
    assert [e["id"] for e in await config_core._stored_section("remote_devices")] == ["garage", "cellar"]
    assert proposals._digest(await proposals._current("remote_devices")) != proposals._digest(before)

    config = device.files / "config.yaml"
    config.write_text(config.read_text().replace("32x10A", "24x16A"), encoding="utf-8")
    assert (await config_core._stored_boneio())["device_type"] == "24x16A"


async def test_a_masked_secret_is_put_back_as_the_file_has_it(device):
    config = device.files / "config.yaml"
    config.write_text(config.read_text() + "mqtt:\n  host: localhost\n  password: old\n", encoding="utf-8")
    shown = (await config_core.get_parsed_config())["config"]["mqtt"]
    assert shown["password"] != "old"
    config.write_text(config.read_text().replace("password: old", "password: new"), encoding="utf-8")
    device.manager.go.set()
    await config_core.update_section_content("mqtt", {**shown, "username": "boneio"})
    stored = yaml_util.load_yaml_file(device.path)["mqtt"]
    assert (stored["username"], stored["password"]) == ("boneio", "new")


async def test_a_second_save_in_a_row_knows_what_the_first_stored(device):
    """Port 8091 is the proxy's: only a controller that has it already may keep it."""
    config = device.files / "config.yaml"
    config.write_text(config.read_text() + "web:\n  port: 8091\n", encoding="utf-8")
    device.helper.reload_config()
    for tiles in (True, False):
        saved = await config_core.update_section_content("web", {"port": 8091, "security": {"map_tiles": tiles}})
        assert saved["status"] == "success"
    with pytest.raises(HTTPException) as err:
        await config_core.update_section_content("web", {"port": 1880})
    assert err.value.status_code == 422


async def test_a_file_put_back_after_a_failed_reload_is_taken_up_again(device):
    """Without it the next plain read, on the event loop, would run the full validation."""
    included = device.files / "devices" / "all.yaml"
    device.manager.go.set()
    for read in (lambda: _ids("remote_devices"), lambda: asyncio.sleep(0)):
        included.write_text("- id: [garage\n", encoding="utf-8")
        with pytest.raises(HTTPException):
            await config_core.reload_configuration(["remote_devices"])
        assert device.helper.config_in_memory is False
        included.write_text(GARAGE, encoding="utf-8")
        await read()
        assert [e["id"] for e in device.helper.get_config()["remote_devices"]] == ["garage"]
        assert device.helper.config_in_memory is True


async def test_every_file_of_a_list_of_includes_counts(device, monkeypatch):
    monkeypatch.chdir(device.files)  # where the loader looks for the second
    for name, entry in (("one.yaml", GARAGE), ("two.yaml", "[]\n")):
        (device.files / name).write_text(entry, encoding="utf-8")
    config = device.files / "config.yaml"
    config.write_text(HEAD + "remote_devices: !include_files one.yaml two.yaml\n", encoding="utf-8")
    assert await _ids("remote_devices") == ["garage"]
    (device.files / "two.yaml").write_text(CELLAR, encoding="utf-8")
    assert await _ids("remote_devices") == ["garage", "cellar"]


async def test_a_section_put_as_a_hand_edit_left_it_still_waits_for_a_restart(device):
    """The application runs what it read, not what the file has had since."""
    config = device.files / "config.yaml"
    config.write_text(config.read_text() + "lm75:\n- address: 0x48\n", encoding="utf-8")
    device.helper.reload_config()
    config.write_text(config.read_text().replace("0x48", "0x49"), encoding="utf-8")
    assert (await config_core.get_parsed_config())["config"]["lm75"] == [{"address": 0x49}]
    for address, waits in ((0x4A, True), (0x49, True), (0x48, False)):
        saved = await config_core.update_section_content("lm75", [{"address": address}])
        assert saved["restart_pending"] is waits


async def test_what_is_served_from_the_start_has_the_shape_a_reload_gives(device):
    """An output with no id gets one: agents copy that shape into proposals."""
    config = device.files / "config.yaml"
    config.write_text(config.read_text().replace(
        "output: []", "output:\n- name: Hall\n  boneio_output: OUT_01\n  output_type: switch"), encoding="utf-8")
    assert await _ids("output") == ["OUT_01"]


async def test_a_secret_changed_in_its_own_file_is_read_again(device):
    config, secrets = device.files / "config.yaml", device.files / "secrets.yaml"
    secrets.write_text("broker: old\n", encoding="utf-8")
    config.write_text(config.read_text() + "mqtt:\n  host: localhost\n  password: !secret broker\n", encoding="utf-8")
    assert device.helper.get_section("mqtt")["password"] == "old"
    secrets.write_text("broker: new\n", encoding="utf-8")
    assert device.helper.get_section("mqtt")["password"] == "new"


async def test_reading_the_configuration_changes_nothing_that_runs(device):
    """A restored file waits for the restart; showing it does not put half of it to work."""
    (device.files / "devices" / "all.yaml").write_text(GARAGE + CELLAR, encoding="utf-8")
    assert await _ids("remote_devices") == ["garage", "cellar"]
    assert [e["id"] for e in device.helper.get_config()["remote_devices"]] == ["garage"]


async def test_the_checksum_is_of_the_files_as_they_are(device):
    before = dict(await config_core.get_config_checksum())
    assert before["sha256"] and before["file_count"] == 2
    (device.files / "devices" / "all.yaml").write_text(GARAGE + CELLAR, encoding="utf-8")
    assert (await config_core.get_config_checksum())["sha256"] != before["sha256"]


def test_a_write_during_the_validation_is_not_taken_for_validated(files, monkeypatch):
    """The disk cache is of the files as they were read, or the next start runs the old ones."""
    path = str(files / "config.yaml")
    read = yaml_util._read_sections

    def meanwhile(doc, **kwargs):
        (files / "devices" / "all.yaml").write_text(GARAGE + CELLAR, encoding="utf-8")
        return read(doc, **kwargs)

    monkeypatch.setattr(yaml_util, "_read_sections", meanwhile)
    assert [d["id"] for d in yaml_util.load_config_from_file(path)["remote_devices"]] == ["garage"]
    monkeypatch.undo()
    assert [d["id"] for d in yaml_util.load_config_from_file(path)["remote_devices"]] == ["garage", "cellar"]


def test_a_secret_changed_during_the_validation_is_not_taken_for_validated(files, monkeypatch):
    """A number from secrets.yaml is in the disk cache by value."""
    path, secrets = str(files / "config.yaml"), files / "secrets.yaml"
    secrets.write_text("panel_port: 8090\n", encoding="utf-8")
    (files / "config.yaml").write_text(HEAD + "web:\n  port: !secret panel_port\n", encoding="utf-8")
    read = yaml_util._read_sections

    def meanwhile(doc, **kwargs):
        secrets.write_text("panel_port: 8099\n", encoding="utf-8")
        return read(doc, **kwargs)

    monkeypatch.setattr(yaml_util, "_read_sections", meanwhile)
    assert yaml_util.load_config_from_file(path)["web"]["port"] == 8090
    monkeypatch.undo()
    assert yaml_util.load_config_from_file(path)["web"]["port"] == 8099


def test_a_broken_secrets_file_nobody_reads_does_not_stop_the_start(files):
    (files / "secrets.yaml").write_text("a: [\n", encoding="utf-8")
    assert yaml_util.load_config_from_file(str(files / "config.yaml"))["boneio"]["name"] == "test"


async def test_a_save_of_boneio_leaves_what_the_upgrade_keeps_there(device):
    """A panel open since before the upgrade ended, or an agent, sends what it was shown then."""
    text = (device.files / "config.yaml").read_text()
    (device.files / "config.yaml").write_text(text.replace("config_version: 12", "config_version: 12\n  migrations_left: [9]"))
    boneio = {"name": "new", "device_type": "32x10A", "version": "1.1", "config_version": 8, "migrations_left": []}

    await config_core.update_section_content("boneio", boneio)

    kept = {"name": "new", "config_version": 12, "migrations_left": [9]}
    assert kept.items() <= yaml_util.load_yaml_file(device.path)["boneio"].items()
    assert kept.items() <= (await config_core.get_parsed_config())["config"]["boneio"].items()

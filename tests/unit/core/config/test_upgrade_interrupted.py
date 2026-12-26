"""Whatever stops an upgrade, the next start loads the configuration with nothing of it lost.

A configuration of every old version, in several forms, is upgraded with a
power cut before each thing written, with each of them failing alone, and with
a disk that is full from there on. A start that goes on after a failure has to
run the same configuration as one nothing happened to, and so has the next.
"""

from __future__ import annotations

import copy
import errno
import functools
import logging
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from boneio.core import atomic_file
from boneio.core.config.migrations import CURRENT_SCHEMA_VERSION as NOW
from boneio.core.config.yaml_util import (
    edit_config_section,
    load_config_from_file,
    load_yaml_file,
    update_config_section,
)

LAMP = {"action": "output", "boneio_output": "lamp"}


def _old(version: int) -> dict[str, Any]:
    """A configuration as it stood at ``version``: what later migrations change has its old shape."""

    def was(migration: int, old: Any, new: Any) -> Any:
        return old if version < migration else new

    dead = was(8, [{"action": "output"}], [])
    remote = was(11, [{"action": "remote_output", "remote_device": "esp", "output_id": "pump"}],
                 [{"action": "output", "boneio_output": "esp_pump"}])
    black = was(11, [{"action": "output_over_mqtt", "boneio_id": "boneio/blk_abc", "boneio_output": "out_01"}],
                [{"action": "output", "boneio_output": "blk_abc_out_01"}])
    button = {
        "id": "btn", "boneio_input": "in_01", **was(6, {"gpio_mode": "gpio"}, {}), **was(8, {"pin": "P8_1"}, {}),
        "actions": {"single": [{**LAMP, "transition": was(2, 2, "2s")}, *dead, *remote],
                    "triple": [was(8, {"action": "output", "pin": "lamp"}, LAMP)],
                    "double": [{**LAMP, **was(2, {"transition": 0}, {})}, *black], "long": dead},
    }
    config: dict[str, Any] = {
        "boneio": {"name": "żółw", "device_type": "32x10a", "version": "1.1", **({"config_version": version} if version else {})},
        "web": was(1, {"port": 8090, "nginx_proxy_port": 8091}, {"port": 8090, "proxy_port": 8091}),
        "mqtt": {"host": "h", "username": "u", "password": "tajne", "ha_discovery": {"enabled": was(12, False, True)}},
        "oled": {"enabled": True, "screens": [was(5, "ina219", "ina"), "cpu"]},
        "output": [{"id": "lamp", "boneio_output": "out_01", "output_type": "light"},
                   *was(10, [], [{"name": "Buzzer", "boneio_output": "buzzer", "output_type": "switch", "restore_state": False}])],
        "event": [button, {"id": "btn2", "boneio_input": "in_02", "actions": {"single": remote}}],
        "binary_sensor": [{"id": "door", "boneio_input": "in_03", **was(6, {"clear_message": True}, {}),
                           "actions": {"pressed": [*black, LAMP]}}],
        "remote_devices": [
            {"id": "esp", "name": "Esp", "protocol": "esphome_api", "esphome_api": {"host": "10.0.0.5"}},
            {"id": "wled", "name": "Wled", "protocol": "wled",
             "wled": {"host": "10.0.0.6", **was(4, {"effects": [{"id": 0, "name": "Solid"}], "port": 80}, {"port": 80})}},
            *was(11, [], [{"id": "blk_abc", "name": "blk_abc", "protocol": "mqtt", "device_type": "boneio_black"}]),
        ],
        "remote_inputs": [{"id": "far", "remote_source": "esphome_api", "device_id": "esp", "input_id": "b",
                           "actions": {"single": [{**LAMP, "delay": was(11, 120, "120s")}]}}],
        "modbus": was(9, {"uart": "uart4", "baudrate": 9600}, [{"id": "rs485", "port": "uart4", "baudrate": 9600}]),
        "modbus_devices": [{"id": "meter", "address": 1, "model": "sdm120", "update_interval": was(8, "500ms", "1s")}],
    }
    if version >= 11:
        config["remote_outputs"] = [
            {"id": "esp_pump", "name": "pump", "remote_source": "esphome_api", "device_id": "esp", "output_id": "pump",
             "output_type": "switch"},
            {"id": "blk_abc_out_01", "name": "out_01", "remote_source": "mqtt", "device_id": "blk_abc",
             "output_id": "out_01", "output_type": "switch"}]
    return config


def _dump(data: Any, **options: Any) -> str:
    return yaml.dump(data, Dumper=_NoAliases, sort_keys=False, allow_unicode=True, width=10**6, **options)


class _NoAliases(yaml.SafeDumper):
    def ignore_aliases(self, data: Any) -> bool:
        return True


def _includes(config: dict, keep: tuple[str, ...] = ("boneio",)) -> dict[str, str]:
    files = {f"parts/{name}.yaml": _dump(data) for name, data in config.items() if name not in keep}
    main = "".join(f"{name}: !include parts/{name}.yaml\n" for name in config if name not in keep)
    return {"config.yaml": (_dump({name: config[name] for name in keep}) if keep else "") + main, **files}


def _inputs_apart(config: dict) -> dict[str, str]:
    """Only the inputs in files of their own: what v11 adds goes into config.yaml."""
    return _includes(config, tuple(name for name in config if name not in ("event", "binary_sensor")))


def _one_line(config: dict) -> dict[str, str]:
    return {"config.yaml": "".join(f"{name}: {_dump(data, default_flow_style=True)}" for name, data in config.items())}


def _by_hand(config: dict) -> dict[str, str]:
    """Tabs after values, anchors on the sections, comments at the margin."""
    text = _dump(config).replace("  host: h\n", "  host: h\t\n").replace("output:\n- id", "output: &o\n- id")
    return {"config.yaml": text.replace("\n- id: btn2", "\n# drugi\n- id: btn2")}


FORMS: dict[str, Callable[[dict], dict[str, str]]] = {
    "by hand": _by_hand, "includes": _includes, "inputs apart": _inputs_apart, "one line": _one_line}


class PowerCut(BaseException):
    """Nothing after it runs."""


class Disk:
    """Counts what is written, and stops at the ``at``-th: a cut, one failure, or a disk full from there on."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.at: int | None = None
        self.count = 0
        for module, name in ((atomic_file.os, "replace"), (shutil, "copy2")):
            monkeypatch.setattr(module, name, functools.partial(self._write, getattr(module, name)))

    def _write(self, real: Callable, *args: Any, **kwargs: Any) -> Any:
        here, self.count = self.count, self.count + 1
        if self.at is not None and (here == self.at or (here > self.at and self.how == "full")):
            if self.how == "cut":
                raise PowerCut
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(*args, **kwargs)

    def start(self, folder: Path, how: str = "", at: int | None = None) -> dict | None:
        """One start; None when the power was cut."""
        self.how, self.at, self.count = how, at, 0
        try:
            return _said(load_config_from_file(str(folder / "config.yaml"), left_out=[]))
        except PowerCut:
            return None
        finally:
            self.at = None


def _said(config: dict) -> dict:
    """The configuration without what an upgrade keeps for itself."""
    return {**config, "boneio": {k: v for k, v in config["boneio"].items() if k != "migrations_left"}}


def _put(folder: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
    return folder


@pytest.fixture
def disk(monkeypatch):
    logging.disable(logging.CRITICAL)
    monkeypatch.setattr(atomic_file.os, "fsync", lambda _fd: None)
    yield Disk(monkeypatch)
    logging.disable(logging.NOTSET)


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("version", range(NOW))
def test_an_upgrade_stopped_anywhere(tmp_path, disk, form, version):
    files = FORMS[form](_old(version))
    whole = _put(tmp_path / "whole", files)
    expected = disk.start(whole)
    writes = disk.count
    assert writes and expected is not None and disk.start(whole) == expected
    single = [action.get("boneio_output") for action in expected["event"][0]["actions"]["single"]]
    assert single == ["lamp", "esp_pump"] and expected["mqtt"]["password"] == "tajne"
    assert [a["boneio_output"] for a in expected["event"][0]["actions"]["triple"]] == ["lamp"]
    assert expected["remote_inputs"][0]["actions"]["single"][0]["delay"].total_in_seconds == 120

    # Version 0 goes through every migration, so what a failure does is seen there in full.
    failures = {"includes": ("cut", "once", "full"), "by hand": ("cut", "full")}
    for how in failures.get(form, ("cut",)) if version == 0 else ("cut",):
        for at in range(writes):
            folder = _put(tmp_path / f"{how}{at}", files)
            stopped = disk.start(folder, how, at)
            assert stopped == (None if how == "cut" else expected), (how, at)
            assert disk.start(folder) == expected, (how, at, "the next start")
            if how == "once":
                assert disk.start(folder) == expected, (how, at, "the one after it")
            shutil.rmtree(folder)


@pytest.fixture
def locked():
    """``locked(folder)`` takes away the right to write there, until the test ends."""
    folders: list[Path] = []

    def lock(folder: Path) -> None:
        folder.chmod(0o500)
        folders.append(folder)

    yield lock
    for folder in folders:
        folder.chmod(0o700)


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes everywhere")
@pytest.mark.parametrize("form", ["by hand", "includes"])
@pytest.mark.parametrize("backups", ["a file", "locked"])
def test_no_place_for_copies_does_not_stop_an_upgrade(tmp_path, disk, locked, form, backups):
    files = FORMS[form](_old(0))
    expected = disk.start(_put(tmp_path / "whole", files))
    folder = _put(tmp_path / "x", files)
    if backups == "a file":
        (folder / "backups").write_text("x")
    else:
        (folder / "backups").mkdir()
        locked(folder / "backups")

    assert disk.start(folder) == disk.start(folder) == expected
    boneio = load_yaml_file(str(folder / "config.yaml"))["boneio"]
    assert boneio["config_version"] == NOW and "migrations_left" not in boneio


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes everywhere")
@pytest.mark.parametrize("version", [0, 7, 10])
def test_a_folder_that_cannot_be_written_waits_until_it_can(tmp_path, disk, locked, version):
    files = _includes(_old(version))
    expected = disk.start(_put(tmp_path / "whole", files))
    folder = _put(tmp_path / "x", files)
    locked(folder / "parts")
    for _ in range(3):
        assert disk.start(folder) == expected
    waiting = load_yaml_file(str(folder / "config.yaml"))["boneio"]
    assert waiting["config_version"] == NOW and {11, 12} <= set(waiting["migrations_left"])

    (folder / "parts").chmod(0o700)
    (folder / "config.yaml").write_text((folder / "config.yaml").read_text() + "\n# zmiana\n")
    assert disk.start(folder) == expected
    assert load_yaml_file(str(folder / "config.yaml"))["boneio"]["migrations_left"] == []
    assert "remote_output\n" not in (folder / "parts" / "event.yaml").read_text()


def test_discovery_switched_off_after_the_upgrade_stays_off(tmp_path, disk):
    """Though something of the upgrade is still to be done at each start."""
    config = _old(8) | {"modbus": {"uart": "uart4"}}
    text = _dump({k: v for k, v in config.items() if k != "modbus"}) + "modbus: {uart: uart4}\n"
    folder = _put(tmp_path / "x", {"config.yaml": text})
    assert disk.start(folder)["mqtt"]["ha_discovery"]["enabled"] is True
    path = folder / "config.yaml"
    assert load_yaml_file(str(path))["boneio"]["migrations_left"] == [9]

    path.write_text(path.read_text().replace("enabled: true\noled", "enabled: false\noled"))
    for _ in range(2):
        started = disk.start(folder)
        assert started["mqtt"]["ha_discovery"]["enabled"] is False
        assert started["modbus"][0]["port"] == "uart4"


def test_a_delay_still_to_be_given_its_unit_is_settled_by_a_save(tmp_path, disk):
    """What is saved was shown with the unit, so a bare number in it is a new one."""
    folder = _put(tmp_path / "x", _includes(_old(10)))
    path = str(folder / "config.yaml")
    started = disk.start(folder, "full", 0)
    text = (folder / "config.yaml").read_text().replace("config_version: 10", "config_version: 12\n  migrations_left: [1102]")
    (folder / "config.yaml").write_text(text)
    assert disk.start(folder, "full", 0)["remote_inputs"] == started["remote_inputs"]

    remote = copy.deepcopy(started["remote_inputs"])
    remote[0]["actions"]["single"][0]["delay"] = 500
    assert update_config_section(path, "remote_inputs", remote)["status"] == "success"

    assert _boneio(folder)["migrations_left"] == []
    assert disk.start(folder)["remote_inputs"][0]["actions"]["single"][0]["delay"].total_in_seconds == 0.5


@pytest.mark.parametrize("files", [_one_line(_old(10)), _includes(_old(10), keep=())], ids=["one line", "all apart"])
def test_a_save_that_names_an_entry_still_in_memory_writes_it(tmp_path, disk, files):
    """What the panel shows is the upgrade in memory; its action must not lose its target."""
    folder = _put(tmp_path / "x", files)
    path = str(folder / "config.yaml")
    started = disk.start(folder, "full", 0)
    disk.start(folder, "full", 0)

    assert update_config_section(path, "event", copy.deepcopy(started["event"]))["status"] == "success"

    assert "esp_pump" in {entry["id"] for entry in load_yaml_file(path)["remote_outputs"]}
    assert _targets(disk.start(folder)) == _targets(started)


def _targets(config: dict) -> list[tuple[str, str]]:
    return [(click, action["boneio_output"]) for entry in config["event"]
            for click, actions in entry["actions"].items() for action in actions]


# ---------------------------------------------- what is still to be written, once saves come


def _boneio(folder: Path) -> dict:
    return load_yaml_file(str(folder / "config.yaml"))["boneio"]


def _with_bus_on_one_line(folder: Path, disk: Disk, version: int = 8, **sections: Any) -> dict:
    """Upgraded, but for the Modbus bus: a section in braces is changed only in memory."""
    config = {name: data for name, data in _old(version).items() if name != "modbus"} | sections
    _put(folder, {"config.yaml": _dump(config) + "modbus: {uart: uart4}\n"})
    started = disk.start(folder)
    assert _boneio(folder)["migrations_left"] == [9]
    return started


@pytest.mark.parametrize("sent", [
    {}, {"config_version": 3, "migrations_left": [1]}, {"config_version": 99, "migrations_left": []},
    {"migrations_left": None}, {"config_version": NOW, "migrations_left": [9]}])
@pytest.mark.parametrize("apart", [False, True], ids=["in config.yaml", "in a file"])
def test_a_save_of_boneio_keeps_what_is_left(tmp_path, disk, apart, sent):
    _with_bus_on_one_line(tmp_path, disk)
    path = tmp_path / "config.yaml"
    if apart:
        text = path.read_text()
        (tmp_path / "boneio.yaml").write_text(_dump(_boneio(tmp_path)))
        path.write_text("boneio: !include boneio.yaml\n" + text[text.index("web:"):])

    data = {"name": "nowy", "device_type": "32x10a", "version": "1.1", **sent}
    assert update_config_section(str(path), "boneio", data)["status"] == "success"

    kept = {"config_version": NOW, "migrations_left": [9]}
    assert _boneio(tmp_path) == {"name": "nowy", "device_type": "32x10a", "version": "1.1", **kept}
    assert {name: data[name] for name in kept} == kept, "what the panel is told was saved"
    assert disk.start(tmp_path)["modbus"][0]["port"] == "uart4"

    # The bus saved, there is nothing left: the start after it says so, in the form the save gave the list.
    assert update_config_section(str(path), "modbus", [{"id": "rs485", "port": "uart4"}])["status"] == "success"
    disk.start(tmp_path)
    assert _boneio(tmp_path)["migrations_left"] == []


def test_a_save_of_boneio_makes_no_version_up(tmp_path, disk):
    """A file never stamped is still upgraded after it."""
    folder = _put(tmp_path, {"config.yaml": "boneio: {name: x}\nmodbus: {uart: uart4}\n"})
    data = {"name": "y", "config_version": NOW, "migrations_left": []}
    assert update_config_section(str(folder / "config.yaml"), "boneio", data)["status"] == "success"
    assert _boneio(folder) == {"name": "y"}
    assert disk.start(folder)["modbus"][0]["port"] == "uart4"


@pytest.mark.parametrize("left", ["", " null", " dziewięć", " {a: 1}", " [x, null]", "\n  - x", None])
def test_what_is_left_spoilt_by_hand_does_not_stop_a_start(tmp_path, disk, caplog, left):
    """The old shapes of the bus and of the actions are known by themselves."""
    _with_bus_on_one_line(tmp_path, disk)
    path = tmp_path / "config.yaml"
    line = "" if left is None else f"  migrations_left:{left}\n"
    text = path.read_text().replace("  migrations_left: [9]\n", line).replace("  long: []", "  long: [{action: output}]")
    assert "migrations_left: [9]" not in text and "[{action: output}]" in text
    path.write_text(text)
    logging.disable(logging.NOTSET)

    started = disk.start(tmp_path)

    assert started["modbus"][0]["port"] == "uart4" and started["event"][0]["actions"]["long"] == []
    assert len([r for r in caplog.records if "migrations_left" in r.getMessage()]) == (left is not None)
    assert path.read_text() == text


@pytest.mark.parametrize("version", [0, 8])
def test_files_with_a_byte_order_mark_are_upgraded_whole(tmp_path, disk, version):
    files = _includes(_old(version))
    expected = disk.start(_put(tmp_path / "whole", files))
    folder = _put(tmp_path / "x", {name: "\ufeff" + text for name, text in files.items()})

    assert disk.start(folder) == expected

    assert _boneio(folder).get("migrations_left") is None
    for name in files:
        text = (folder / name).read_text(encoding="utf-8")
        assert text.startswith("\ufeff") and text.count("\ufeff") == 1, name


def test_a_byte_order_mark_does_not_keep_the_version_out(tmp_path, disk):
    folder = _put(tmp_path, {"config.yaml": "\ufeffboneio:\n  name: x\nmodbus: {uart: uart4}\n"})
    disk.start(folder)
    assert (folder / "config.yaml").read_text(encoding="utf-8").startswith("\ufeffboneio:\n")
    assert _boneio(folder) == {"config_version": NOW, "migrations_left": [9], "name": "x"}


def _with_outputs_on_one_line(folder: Path, disk: Disk) -> tuple[str, dict]:
    """Upgraded, with the buzzer still to be written."""
    config = _old(9)
    outputs = config.pop("output")
    _put(folder, {"config.yaml": _dump(config) + f"output: {_dump(outputs, default_flow_style=True)}"})
    started = disk.start(folder)
    assert _boneio(folder)["migrations_left"] == [10]
    return str(folder / "config.yaml"), started


def test_a_buzzer_deleted_in_the_panel_stays_deleted(tmp_path, disk):
    path, started = _with_outputs_on_one_line(tmp_path, disk)
    assert [o["boneio_output"] for o in started["output"]] == ["out_01", "buzzer"]

    lamp = [{"id": "lamp", "boneio_output": "out_01", "output_type": "light"}]
    assert update_config_section(path, "output", lamp)["status"] == "success"

    assert _boneio(tmp_path)["migrations_left"] == []
    assert len(disk.start(tmp_path)["output"]) == 1


def test_a_change_of_the_file_alone_decides_nothing_about_the_buzzer(tmp_path, disk):
    """Whoever changes every output from the file was not shown the one in memory."""
    path, _ = _with_outputs_on_one_line(tmp_path, disk)

    def restore(config: dict) -> tuple[str, None]:
        for output in config["output"]:
            output["restore_state"] = True
        return "output", None

    edit_config_section(path, restore)
    assert len(disk.start(tmp_path)["output"]) == 2


def test_discovery_switched_off_in_the_panel_stays_off(tmp_path, disk):
    config = _old(11)
    folder = _put(tmp_path, {"config.yaml": _dump(config)})
    path = str(folder / "config.yaml")
    disk.start(folder)
    text = (folder / "config.yaml").read_text()
    (folder / "config.yaml").write_text(text.replace(f"config_version: {NOW}", f"config_version: {NOW}\n  migrations_left: [12]"))

    mqtt = {**config["mqtt"], "ha_discovery": {"enabled": False}}
    assert update_config_section(path, "mqtt", mqtt)["status"] == "success"

    assert _boneio(folder)["migrations_left"] == []
    assert disk.start(folder)["mqtt"]["ha_discovery"]["enabled"] is False

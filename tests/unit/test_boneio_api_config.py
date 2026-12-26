"""A neighbouring boneIO Black reached over the native API (``protocol: boneio_api``)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from fastapi import HTTPException
from pydantic import ValidationError

from boneio.core.config.models import remote_devices, remote_inputs, remote_outputs
from boneio.core.config.yaml_util import load_config_from_file, normalize_section, validate_section
from boneio.core.manager.manager import Manager
from boneio.core.manager.remote import RemoteDeviceManager
from boneio.core.manager.remote_input_registrar import RemoteInputRegistrar
from boneio.core.remote.controller_store import ControllerStore
from boneio.webui.routes import config_core, config_yaml_import, proposals

DEVICES = remote_devices.SECTION_ADAPTERS["remote_devices"]


def _neighbour(serial="blk_269255", device_id="blk_269255", host="192.168.1.50"):
    return {"id": device_id, "name": "Piwnica", "protocol": "boneio_api", "device_type": "boneio_black",
            "boneio_api": {"host": host, "port": 8443, "serial": serial}}


# ── the models ───────────────────────────────────────────────────────────


def test_the_three_entries_of_a_neighbour_are_accepted():
    DEVICES.validate_python([_neighbour()])
    remote_outputs.SECTION_ADAPTERS["remote_outputs"].validate_python(
        [{"device_id": "blk_269255", "remote_source": "boneio_api", "output_id": "out_01", "output_type": "light"}]
    )
    remote_inputs.SECTION_ADAPTERS["remote_inputs"].validate_python(
        [{"device_id": "blk_269255", "remote_source": "boneio_api", "input_id": "in_01", "mode": "event"}]
    )


def test_the_port_defaults_to_the_native_api_s():
    entry = _neighbour()
    del entry["boneio_api"]["port"]
    assert DEVICES.validate_python([entry])[0].boneio_api.port == 8443


@pytest.mark.parametrize(
    "block",
    [
        None,
        {"host": "h"},
        {"serial": "blk_1"},
        {"host": "", "serial": "blk_1"},
        {"host": "h", "serial": ""},
        {"host": "h", "serial": " "},
        {"host": "h", "serial": "blk_1", "port": 0},
        {"host": "h", "serial": "blk_1", "port": 65536},
    ],
)
def test_a_neighbour_needs_a_host_a_serial_and_a_real_port(block):
    with pytest.raises(ValidationError):
        DEVICES.validate_python([{**_neighbour(), "boneio_api": block}])


@pytest.mark.parametrize("serial", ["blk269255", "BLK_269255", "blk_unknown", " blk_269255\t"])
def test_white_space_around_a_serial_is_dropped(serial):
    assert DEVICES.validate_python([_neighbour(serial)])[0].boneio_api.serial == serial.strip()
    # A reload hands the manager what the file has.
    assert RemoteDeviceManager._boneio_api_address(_neighbour(serial))[2] == serial.strip()


def _with_pasted_key(**more):
    entry = _neighbour()
    entry["boneio_api"] |= {"key": "PASTED-KEY", 5: "x", **more}
    return entry


async def test_a_pasted_key_is_refused_wherever_a_section_is_saved(monkeypatch):
    """Its name is told, never its value."""
    _controller(monkeypatch, serial_number="blk000001", real_serial="blk000001")
    state = config_core._get_app_state()
    state.yaml_config_file = "/nowhere"
    monkeypatch.setattr(config_core, "_stored_boneio", AsyncMock(return_value=None))
    monkeypatch.setattr(config_core, "_stored_section", AsyncMock(return_value=[]))
    monkeypatch.setitem(config_core._config_cache, "data", {})
    checked = await config_core.validate_section_content("remote_devices", [_with_pasted_key(ca="PASTED-CA")])
    assert checked["valid"] is False and len(checked["errors"]) == 1
    error = checked["errors"][0]
    assert error.startswith("remote_devices[0]: boneio_api: ") and "'ca', 'key'" in error and "PASTED" not in error
    with pytest.raises(HTTPException) as refused:
        await config_core.update_section_content("remote_devices", [_with_pasted_key(secret="PASTED")])
    assert refused.value.status_code == 422 and "PASTED" not in str(refused.value.detail)


def test_a_block_with_fields_of_its_own_only_is_accepted():
    assert validate_section("remote_devices", [_neighbour()], None) == []
    assert validate_section("remote_devices", [
        {"id": "w", "name": "W", "protocol": "wled", "wled": {"host": "h", "key": "x"}}], None) == []


@pytest.mark.parametrize("pasted", [{}, {"ca": "PASTED-CA"}])
def test_a_key_written_by_hand_does_not_stop_the_start(tmp_path, caplog, pasted):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(
        {"boneio": {"name": "b", "device_type": "32x10", "version": "1.1"}, "remote_devices": [_with_pasted_key(**pasted)]}))
    [device] = load_config_from_file(str(path))["remote_devices"]
    assert device["boneio_api"] == {"host": "192.168.1.50", "port": 8443, "serial": "blk_269255"}
    [line] = [r.getMessage() for r in caplog.records if "boneio_api" in r.getMessage()]
    assert "'key'" in line and "blk_269255" in line and "PASTED" not in caplog.text
    caplog.clear()
    assert normalize_section("remote_devices", [_with_pasted_key(**pasted)])[0]["id"] == "blk_269255"
    assert "'key'" in caplog.text and "PASTED" not in caplog.text


def test_the_block_belongs_to_its_protocol_only():
    with pytest.raises(ValidationError, match="boneio_api: only allowed with protocol boneio_api"):
        DEVICES.validate_python([{**_neighbour(), "protocol": "mqtt"}])


def test_a_neighbour_is_a_boneio_black():
    with pytest.raises(ValidationError, match="device_type"):
        DEVICES.validate_python([{**_neighbour(), "device_type": "esphome"}])


# ── rules over the whole section ─────────────────────────────────────────


def _controller(monkeypatch, **helper):
    state = SimpleNamespace(manager=SimpleNamespace(config_helper=SimpleNamespace(**helper)))
    monkeypatch.setattr(config_core, "_get_app_state", lambda: state)


@pytest.mark.parametrize("serial", ["blk_000001", "blk000001", "BLK000001", "blk_000001 "])
async def test_the_controller_s_own_serial_is_refused(monkeypatch, serial):
    _controller(monkeypatch, serial_number="blk000001", real_serial="blk000001")
    errors = await config_core._section_errors("remote_devices", [_neighbour(serial)])
    assert any("this controller" in e for e in errors)


@pytest.mark.parametrize("serial", ["blk_00aaaa", "blk_00bbbb"])
async def test_under_a_serial_override_both_serials_are_its_own(monkeypatch, serial):
    _controller(monkeypatch, serial_number="blk00aaaa", real_serial="blk00bbbb")
    errors = await config_core._section_errors("remote_devices", [_neighbour(serial)])
    assert any("this controller" in e for e in errors)


async def test_one_controller_is_not_listed_twice(monkeypatch):
    _controller(monkeypatch, serial_number="blk000001", real_serial="blk000001")
    errors = await config_core._section_errors(
        "remote_devices", [_neighbour("blk_269255", "a"), _neighbour("BLK269255", "b")]
    )
    assert any("'b'" in e and "'a'" in e for e in errors)


async def test_other_controllers_save_even_behind_one_host(monkeypatch):
    _controller(monkeypatch, serial_number="blk000001", real_serial="blk000001")
    devices = [_neighbour("blk_111111", "a"), _neighbour("blk_222222", "b")]
    assert await config_core._section_errors("remote_devices", devices) == []


async def test_without_a_manager_duplicates_are_still_refused(monkeypatch):
    monkeypatch.setattr(config_core, "_get_app_state", lambda: SimpleNamespace(manager=None))
    assert await config_core._section_errors("remote_devices", [_neighbour(device_id="a")]) == []
    errors = await config_core._section_errors(
        "remote_devices", [_neighbour(device_id="a"), _neighbour(device_id="b")]
    )
    assert len(errors) == 1


MALFORMED = ["blk_1\n  x: y", "blk 1", "a" * 65, "żółw"]


@pytest.mark.parametrize("serial", MALFORMED)
async def test_a_serial_that_is_none_is_refused_wherever_the_section_is_saved(monkeypatch, serial):
    _controller(monkeypatch, serial_number="blk000001", real_serial="blk000001")
    config_core._get_app_state().yaml_config_file = "/nowhere"
    monkeypatch.setattr(config_core, "_stored_boneio", AsyncMock(return_value=None))
    monkeypatch.setattr(config_core, "_stored_section", AsyncMock(return_value=[]))
    monkeypatch.setitem(config_core._config_cache, "data", {})
    devices = [_neighbour("blk_111111", "a"), _neighbour(serial, "b")]
    checked = await config_core.validate_section_content("remote_devices", devices)
    assert checked["valid"] is False
    [error] = checked["errors"]
    assert "'b'" in error and "serial" in error and "\n" not in error
    with pytest.raises(HTTPException) as refused:
        await config_core.update_section_content("remote_devices", devices)
    assert refused.value.status_code == 422
    with pytest.raises(HTTPException) as refused:
        await proposals.propose_section(
            "remote_devices", proposals.NewProposal(data=devices), SimpleNamespace(state=SimpleNamespace()))
    assert refused.value.status_code in (403, 422)
    monkeypatch.setattr(config_core, "_controller_topics", lambda: [])
    assert config_yaml_import._section_errors("remote_devices", devices, {}, {}) == [error]


@pytest.mark.parametrize("serial", MALFORMED)
async def test_a_serial_that_is_none_does_not_stop_the_start(tmp_path, caplog, serial):
    """Only that device does not work."""
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(
        {"boneio": {"name": "b", "device_type": "32x10", "version": "1.1"},
         "remote_devices": [_neighbour(serial, "bad"), _neighbour("blk_111111", "good")]}))
    devices = load_config_from_file(str(path))["remote_devices"]
    manager = RemoteDeviceManager(controllers=ControllerStore(tmp_path / "controllers.json"))
    await manager._configure_devices(devices)
    assert list(manager.get_all_devices()) == ["good"]
    assert [r.levelname for r in caplog.records if "'bad'" in r.getMessage() and "serial" in r.getMessage()] == ["ERROR"]


async def test_a_malformed_entry_is_left_to_the_schema(monkeypatch):
    _controller(monkeypatch, serial_number="blk000001", real_serial="blk000001")
    devices = ["x", {"protocol": "boneio_api", "boneio_api": "x"}, {"protocol": "boneio_api", "boneio_api": {"serial": 5}}]
    assert await config_core._section_errors("remote_devices", devices) == []


# ── a configured neighbour does not stop the start ───────────────────────


@pytest.mark.parametrize("output_type", ["light", "cover"])
def test_its_outputs_and_covers_register_without_raising(output_type):
    manager = MagicMock()
    manager.outputs._outputs, manager.covers._covers = {}, {}
    manager.remote_devices.get_device.return_value = None
    manager.outputs.get_output.return_value = None
    manager.covers.get_controllable.return_value = None
    manager._topic_prefix = "boneio/test"
    Manager._register_remote_output(
        manager,
        {"device_id": "blk_269255", "remote_source": "boneio_api", "output_id": "out_01", "output_type": output_type},
        {"remote_devices": [_neighbour()]},
        {},
    )
    registered, other = manager.outputs._outputs, manager.covers._covers
    if output_type == "cover":
        registered, other = other, registered
    assert [r.device_id for r in registered.values()] == ["blk_269255"]
    assert other == {}


def test_its_input_is_refused_without_raising():
    devices = MagicMock()
    devices.get_device.return_value = None
    inputs: dict = {}
    manager = MagicMock(lacks_device=lambda _entry: None)
    RemoteInputRegistrar(manager).register_all(
        inputs, devices, [{"device_id": "blk_269255", "remote_source": "boneio_api", "input_id": "in_01"}]
    )
    assert inputs == {}

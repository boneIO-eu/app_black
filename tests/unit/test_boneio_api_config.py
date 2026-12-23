"""A neighbouring boneIO Black reached over the native API (``protocol: boneio_api``)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from boneio.core.config.models import remote_devices, remote_inputs, remote_outputs
from boneio.core.manager.manager import Manager
from boneio.core.manager.remote import RemoteDeviceManager
from boneio.core.manager.remote_input_registrar import RemoteInputRegistrar
from boneio.webui.routes import config_core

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
        {"host": "h", "serial": "blk_1", "port": 0},
        {"host": "h", "serial": "blk_1", "port": 65536},
    ],
)
def test_a_neighbour_needs_a_host_a_serial_and_a_real_port(block):
    with pytest.raises(ValidationError):
        DEVICES.validate_python([{**_neighbour(), "boneio_api": block}])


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


async def test_a_malformed_entry_is_left_to_the_schema(monkeypatch):
    _controller(monkeypatch, serial_number="blk000001", real_serial="blk000001")
    devices = ["x", {"protocol": "boneio_api", "boneio_api": "x"}, {"protocol": "boneio_api", "boneio_api": {"serial": 5}}]
    assert await config_core._section_errors("remote_devices", devices) == []


# ── a configured neighbour does not stop the start ───────────────────────


def test_a_configured_neighbour_is_skipped_without_raising(caplog):
    assert RemoteDeviceManager._create_device(MagicMock(), _neighbour()) is None
    assert "Unsupported protocol" in caplog.text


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
    RemoteInputRegistrar(MagicMock()).register_all(
        inputs, devices, [{"device_id": "blk_269255", "remote_source": "boneio_api", "input_id": "in_01"}]
    )
    assert inputs == {}

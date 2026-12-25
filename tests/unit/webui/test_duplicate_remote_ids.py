"""Two remote entries never share an id: the second would silently replace the first."""

from __future__ import annotations

import logging
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

mock_gpiod = MagicMock()
sys.modules.setdefault("gpiod", mock_gpiod)
sys.modules.setdefault("gpiod.line", mock_gpiod.line)

from boneio.core.manager.covers import CoverManager  # noqa: E402
from boneio.core.manager.remote import RemoteDeviceManager  # noqa: E402
from boneio.core.remote.esphome import ESPHomeRemoteDevice  # noqa: E402
from boneio.webui.routes import config_core  # noqa: E402
from tests.unit.core.test_remote_reload_order import _manager  # noqa: E402


def mqtt(device_id: str, name: str) -> dict:
    return {"id": device_id, "name": name, "protocol": "mqtt", "mqtt": {"outputs": [{"id": name}]}}


def can(device_id: str, serial: str) -> dict:
    return {"id": device_id, "protocol": "can", "can": {"serial": serial}}


def output(**extra) -> dict:
    return {"remote_source": "mqtt", "device_id": "blk-a", "output_id": "out-1", "output_type": "switch", **extra}


def input_(**extra) -> dict:
    return {"remote_source": "can", "device_id": "ein", "input_id": "1", **extra}


@pytest.fixture
def stored():
    """The config routes over a stored configuration, section by section."""
    sections: dict[str, list] = {}
    state = MagicMock()
    state.manager.config_helper.get_section.side_effect = lambda name: sections.get(name)
    state.manager.config_helper.serial_number = "blk_own"
    state.manager.reload_config = AsyncMock()
    config_core.set_app_state(state)
    config_core._config_cache["data"] = {}
    yield sections
    config_core._config_cache["data"] = None


CASES = [
    ("remote_devices", [mqtt("salon", "One"), mqtt("salon", "Two")], "salon", ("One", "Two")),
    ("remote_outputs", [output(id="blk_a_out_1", name="One"), output(name="Two")], "blk_a_out_1", ("One", "Two")),
    ("remote_inputs", [input_(id="ein_1", name="One"), input_(name="Two")], "ein_1", ("One", "Two")),
    ("remote_devices", [can("left", "0000abcd"), can("right", "0000ABCD")], "0000ABCD", ("left", "right")),
]


@pytest.mark.parametrize(("section", "data", "shared", "both"), CASES)
async def test_a_save_that_brings_in_a_duplicate_is_refused(stored, section, data, shared, both):
    stored[section] = data[:1]
    errors = await config_core._section_errors(section, data)
    assert len(errors) == 1
    assert shared in errors[0] and all(f"'{name}'" in errors[0] for name in both)


@pytest.mark.parametrize(("section", "data", "shared", "both"), CASES)
async def test_a_stored_duplicate_can_be_saved_and_removed(stored, section, data, shared, both):
    stored[section] = data
    assert await config_core._section_errors(section, data) == []
    assert await config_core._section_errors(section, data[:1]) == []
    assert await config_core._section_errors(section, [*data, dict(data[1])]) != []


async def test_a_first_save_is_checked_too(stored):
    assert await config_core._section_errors("remote_devices", [mqtt("a", "One"), mqtt("a", "Two")])


async def test_different_entries_pass(stored):
    assert await config_core._section_errors("remote_outputs", [output(), output(output_id="out-2")]) == []
    assert await config_core._section_errors("remote_devices", [can("a", "00000001"), can("b", "00000002")]) == []


async def test_the_last_of_two_devices_with_one_id_is_used(caplog):
    manager = RemoteDeviceManager()
    with caplog.at_level(logging.ERROR), pytest.raises(RuntimeError, match="'Two' is used, not 'One'"):
        await manager.reload([mqtt("salon", "One"), mqtt("salon", "Two")])
    assert manager.get_device("salon").name == "Two"
    assert len(caplog.records) == 1
    assert "'Two' is used, not 'One'" in caplog.text


async def test_a_broken_last_entry_leaves_the_first_to_be_used():
    manager = RemoteDeviceManager()
    with pytest.raises(RuntimeError, match="no valid can.serial"):
        await manager.reload([mqtt("salon", "One"), {"id": "salon", "protocol": "can"}])
    assert manager.get_device("salon").name == "One"


async def test_entries_without_a_name_are_named_by_their_id(stored):
    errors = await config_core._section_errors("remote_outputs", [output(id="blk_a_out_1"), output()])
    assert errors and "None" not in errors[0] and "('blk_a_out_1')" in errors[0]


ESPHOME = {"id": "salon", "name": "Esp", "protocol": "esphome_api", "esphome_api": {"host": "1.2.3.4"}}


@pytest.mark.parametrize("pair", [[ESPHOME, mqtt("salon", "Two")], [mqtt("salon", "Two"), ESPHOME]])
async def test_start_and_reload_choose_the_same_of_an_early_and_a_late_protocol(pair, monkeypatch):
    monkeypatch.setattr(ESPHomeRemoteDevice, "start_connection", AsyncMock())
    config = [*pair, mqtt("other", "Other")]
    manager = RemoteDeviceManager(remote_devices_config=config)
    assert await manager.start_light_devices() == {"other"}
    assert manager.get_device("salon") is None
    await manager.initialize(0, light_started=True)
    assert manager.get_device("salon").name == pair[1]["name"]
    with pytest.raises(RuntimeError, match="two devices have this id"):
        await manager.reload(config)
    assert manager.get_device("salon").name == pair[1]["name"]


def cover(**extra) -> dict:
    return output(output_type="cover", **extra)


async def test_a_cover_and_an_output_may_share_an_id(stored):
    """They are two entities: registered apart, with their own topics and actions."""
    assert await config_core._section_errors("remote_outputs", [output(), cover()]) == []


async def test_two_covers_may_not_share_an_id(stored):
    errors = await config_core._section_errors("remote_outputs", [cover(), output(), cover()])
    assert len(errors) == 1 and "remote_outputs[0]" in errors[0] and "remote_outputs[2]" in errors[0]


async def test_turning_one_of_a_pair_into_the_other_is_refused(stored):
    stored["remote_outputs"] = [output(), cover()]
    assert await config_core._section_errors("remote_outputs", [output(), output()])


def test_a_cover_and_an_output_with_one_id_both_work():
    manager, _ = _manager()
    manager._config_helper.get_config.return_value = {"remote_outputs": [
        {"remote_source": "esphome_api", "device_id": "esp", "output_id": "gate", "output_type": kind}
        for kind in ("switch", "cover")
    ]}
    covers = manager.covers = CoverManager.__new__(CoverManager)
    covers._covers, covers._groups, covers._manager = {}, {}, manager
    device = ESPHomeRemoteDevice.__new__(ESPHomeRemoteDevice)
    device._output_callbacks, device._cover_callbacks = {}, {}
    device._id = device._name = "esp"
    manager.remote_devices = MagicMock()
    manager.remote_devices.get_device.return_value = device

    manager.register_remote_outputs()

    output_ = manager._resolve_entity_state("output", "esp_gate")
    cover_ = manager._resolve_entity_state("cover", "esp_gate")
    assert output_ is not None and cover_ is not None and output_ is not cover_
    assert (output_._send_topic, cover_._send_topic) == ("boneio/output/esp_gate", "boneio/cover/esp_gate")
    assert list(device._output_callbacks) == list(device._cover_callbacks) == ["gate"]

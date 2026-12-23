"""Two remote entries never share an id: the second would silently replace the first."""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from boneio.core.manager.remote import RemoteDeviceManager
from boneio.webui.routes import config_core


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


async def test_the_first_of_two_devices_with_one_id_is_used(caplog):
    manager = RemoteDeviceManager()
    with caplog.at_level(logging.ERROR):
        await manager.reload([mqtt("salon", "One"), mqtt("salon", "Two")])
    assert manager.get_device("salon").name == "One"
    assert len(caplog.records) == 1
    assert "'One'" in caplog.text and "'Two'" in caplog.text


async def test_a_broken_first_entry_leaves_the_second_to_be_used():
    manager = RemoteDeviceManager()
    await manager.reload([{"id": "salon", "protocol": "can"}, mqtt("salon", "Two")])
    assert manager.get_device("salon").name == "Two"


async def test_entries_without_a_name_are_named_by_their_id(stored):
    errors = await config_core._section_errors("remote_outputs", [output(id="blk_a_out_1"), output()])
    assert errors and "None" not in errors[0] and "('blk_a_out_1')" in errors[0]


async def test_one_id_on_an_early_and_a_late_protocol_keeps_the_first_entry():
    esphome = {"id": "salon", "protocol": "esphome_api", "esphome_api": {"host": "1.2.3.4"}}
    manager = RemoteDeviceManager(remote_devices_config=[esphome, mqtt("salon", "Two"), mqtt("other", "Other")])
    assert await manager.start_light_devices() == {"other"}
    assert manager.get_device("salon") is None

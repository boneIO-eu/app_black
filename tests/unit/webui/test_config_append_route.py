"""Entries appended to remote_outputs / remote_inputs from the file as it is.

The panel used to read the running config, add an entry and PUT the whole
section back: the loader's defaults went into the file with it, and two
panels adding at once lost one entry. The append route edits the file under
the write lock, refuses a clash itself and reloads the section.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from boneio.webui.routes import config_core

OUTPUTS = """remote_outputs:
- id: gniazdko
  remote_source: zigbee2mqtt
  device_id: zigbee
  output_id: 0x00158d0001a2b3c4/state
  output_type: switch
"""
NEW = {"id": "lampa", "remote_source": "zigbee2mqtt", "device_id": "zigbee",
       "output_id": "0x00158d0001a2b3c6/state", "output_type": "light"}


@pytest.fixture
def device(tmp_path):
    config_file = tmp_path / "config.yaml"
    config_file.write_text("boneio:\n  name: test\n" + OUTPUTS, encoding="utf-8")
    state = MagicMock()
    state.yaml_config_file = str(config_file)
    state.manager.reload_config = AsyncMock(return_value={"status": "success"})
    config_core.set_app_state(state)
    config_core._config_cache["data"] = {"boneio": {"name": "test"}}
    state.manager.config_helper.get_config.return_value = config_core._config_cache["data"]
    yield state, config_file
    config_core._config_cache["data"] = None
    config_core._config_cache["stamp"] = None


async def test_append_keeps_the_file_and_adds_only_the_entry(device):
    state, config_file = device
    before = config_file.read_text()
    reply = await config_core.append_section_entries("remote_outputs", [NEW])
    assert reply == {"written": True, "reloaded": True, "applied": True}
    after = config_file.read_text()
    assert after.startswith(before)
    added = after[len(before):]
    assert "lampa" in added and "show_in_ha" not in after and "repeat_interval" not in after
    state.manager.reload_config.assert_awaited_once_with(reload_sections=["remote_outputs"])


async def test_hold_limits_that_leave_no_moment_refuse_the_append(device):
    entry = {"id": "btn", "remote_source": "mqtt", "device_id": "peer", "input_id": "in_01", "mode": "event", "actions": {
        "long": [{"action": "output", "boneio_output": "a", "min_duration": 3000, "max_duration": 1000}]}}
    with pytest.raises(HTTPException) as err:
        await config_core.append_section_entries("remote_inputs", [entry])
    assert err.value.status_code == 422 and "has to be below max_duration" in err.value.detail["errors"][0]


async def test_append_names_what_its_reload_put_right_beside(device):
    state, _ = device
    state.manager.reload_config.return_value = {"status": "success", "cleared_sections": ["cover_group"]}
    reply = await config_core.append_section_entries("remote_outputs", [NEW])
    assert reply["cleared_sections"] == ["cover_group"]


async def test_an_entry_already_there_as_it_is_is_skipped(device):
    state, config_file = device
    before = config_file.read_text()
    existing = {"id": "gniazdko", "remote_source": "zigbee2mqtt", "device_id": "zigbee",
                "output_id": "0x00158d0001a2b3c4/state", "output_type": "switch"}
    assert await config_core.append_section_entries("remote_outputs", [existing]) == {
        "written": False, "reloaded": True, "applied": True}
    assert config_file.read_text() == before
    state.manager.reload_config.assert_not_awaited()


@pytest.mark.parametrize("clash", [
    {**NEW, "id": "gniazdko"},  # the id, on another entity
    {**NEW, "output_id": "0x00158d0001a2b3c4/state"},  # the entity, under another id
])
async def test_a_clash_is_refused_with_its_code(device, clash):
    _, config_file = device
    before = config_file.read_text()
    with pytest.raises(HTTPException) as err:
        await config_core.append_section_entries("remote_outputs", [clash])
    assert err.value.status_code == 409
    assert err.value.detail["code"] == "entry_clash"
    assert err.value.detail["id"] == clash["id"]
    assert config_file.read_text() == before


async def test_only_remote_outputs_and_inputs_take_appends(device):
    with pytest.raises(HTTPException) as err:
        await config_core.append_section_entries("remote_devices", [NEW])
    assert err.value.status_code == 404


async def test_an_entry_the_model_refuses_is_not_written(device):
    _, config_file = device
    before = config_file.read_text()
    with pytest.raises(HTTPException) as err:
        await config_core.append_section_entries("remote_outputs", [{**NEW, "remote_source": "nowhere"}])
    assert err.value.status_code == 422
    assert config_file.read_text() == before


def test_the_append_route_is_for_an_administrator_only():
    from boneio.core.auth.api_keys import KeyScope
    from boneio.core.auth.models import Role
    from boneio.webui.middleware.policy import key_allows, required_role

    path = "/api/config/remote_outputs/append"
    assert required_role("POST", path) is Role.ADMIN
    assert not any(key_allows(scope, "POST", path) for scope in KeyScope)


@pytest.mark.parametrize("second", [
    {**NEW, "output_id": "0x00158d0001a2b3c7/state"},  # one id, two entities
    {**NEW, "id": "lampa_2"},  # one entity, two ids
])
async def test_two_entries_of_one_request_may_not_clash(device, second):
    _, config_file = device
    before = config_file.read_text()
    with pytest.raises(HTTPException) as err:
        await config_core.append_section_entries("remote_outputs", [NEW, second])
    assert err.value.status_code == 409
    assert config_file.read_text() == before


async def test_one_entry_sent_twice_is_added_once(device):
    _, config_file = device
    await config_core.append_section_entries("remote_outputs", [NEW, dict(NEW)])
    assert config_file.read_text().count("id: lampa") == 1


async def test_a_cover_and_a_switch_of_one_name_are_both_appended(device):
    _, config_file = device
    switch = {"remote_source": "esphome_api", "device_id": "esp", "output_id": "gate", "output_type": "switch"}
    await config_core.append_section_entries("remote_outputs", [switch, {**switch, "output_type": "cover"}])
    assert config_file.read_text().count("output_id: gate") == 2

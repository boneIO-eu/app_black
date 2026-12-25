"""POST /api/config/{section}/validate: the save route's verdict, without the save.

A client that is not the panel's form — a script, an assistant — gets a section
wrong far more often than a form does. It must be able to ask whether a section
would be accepted, and read every reason it would not, before anything reaches
config.yaml.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from boneio.core.config.yaml_util import validate_section
from boneio.webui.routes import config_core

BONEIO = {"config_version": 7, "name": "test", "version": 1.1, "device_type": "24x16A"}
OUTPUTS = [
    {"name": "OUT 01", "boneio_output": "OUT_01", "output_type": "switch"},
    {"name": "OUT 02", "boneio_output": "OUT_02", "output_type": "light"},
]


class TestValidateSection:
    def test_a_valid_section_has_no_errors(self):
        assert validate_section("output", OUTPUTS, BONEIO) == []

    def test_each_error_names_the_field_it_is_about(self):
        bad = [dict(OUTPUTS[0]), {**OUTPUTS[1], "output_type": "banana"}]
        errors = validate_section("output", bad, BONEIO)
        assert len(errors) == 1
        assert errors[0].startswith("output[1].output_type: ")

    def test_nested_dict_errors_carry_the_whole_path(self):
        errors = validate_section("mqtt", {"host": 5, "port": "abc"}, BONEIO)
        assert sorted(e.split(": ")[0] for e in errors) == ["mqtt.host", "mqtt.port"]

    def test_an_output_the_board_does_not_have_is_an_error_not_a_crash(self):
        errors = validate_section("output", [{"boneio_output": "OUT_99", "output_type": "switch"}], BONEIO)
        assert len(errors) == 1 and "OUT_99" in errors[0]

    def test_a_section_the_schema_does_not_know_is_an_error(self):
        assert validate_section("outputz", [], BONEIO) == ["Unknown configuration section: 'outputz'"]

    def test_errors_in_the_stored_boneio_section_are_not_reported(self):
        boneio = {k: v for k, v in BONEIO.items() if k != "name"}
        assert validate_section("output", OUTPUTS, boneio) == []
        assert validate_section("boneio", boneio, None) == ["boneio.name: Field required"]

    def test_the_input_is_left_as_it_was(self):
        data = [dict(o) for o in OUTPUTS]
        validate_section("output", data, BONEIO)
        assert data == OUTPUTS


@pytest.fixture
def device(tmp_path):
    """The config routes over a stored config, with reload watched."""
    config_file = tmp_path / "config.yaml"
    config_file.write_text("output: []\n", encoding="utf-8")

    state = MagicMock()
    state.yaml_config_file = str(config_file)
    state.manager.reload_config = AsyncMock(return_value={"status": "success"})
    state.manager.config_helper.get_section.return_value = []
    config_core.set_app_state(state)

    config_core._config_cache["data"] = {"boneio": BONEIO, "output": []}
    state.manager.config_helper.get_config.return_value = config_core._config_cache["data"]
    yield state
    config_core._config_cache["data"] = None
    config_core._config_cache["stamp"] = None


@pytest.mark.asyncio
async def test_the_route_accepts_a_valid_section_and_writes_nothing(device):
    before = open(device.yaml_config_file, encoding="utf-8").read()

    result = await config_core.validate_section_content("output", OUTPUTS)

    assert result == {"valid": True, "errors": []}
    assert open(device.yaml_config_file, encoding="utf-8").read() == before
    device.manager.reload_config.assert_not_called()


@pytest.mark.asyncio
async def test_the_route_reports_schema_errors(device):
    result = await config_core.validate_section_content(
        "output", [{**OUTPUTS[0], "output_type": "banana"}]
    )
    assert result["valid"] is False
    assert result["errors"][0].startswith("output[0].output_type: ")


@pytest.mark.asyncio
async def test_the_route_runs_the_checks_the_save_runs(device):
    result = await config_core.validate_section_content(
        "lox_udp", {"enabled": True, "host": "not a host!"}
    )
    assert result["valid"] is False
    assert any("not a host!" in e for e in result["errors"])


@pytest.mark.asyncio
async def test_the_save_refuses_what_validation_reports(device):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as err:
        await config_core.update_section_content(
            "lox_udp", {"enabled": True, "host": "not a host!"}
        )
    assert err.value.status_code == 422
    assert any("not a host!" in e for e in err.value.detail["errors"])


BROKEN_EVENT = [{"boneio_input": "in_01", "actions": {"single": [{"action": "output"}]}}]
GOOD_EVENT = [
    {"boneio_input": "in_01", "actions": {"single": [{"action": "output", "boneio_output": "out_01"}]}}
]


@pytest.mark.asyncio
async def test_validation_refuses_an_action_missing_what_its_type_needs(device):
    result = await config_core.validate_section_content("event", BROKEN_EVENT)
    assert result["errors"] == ["event[0].actions.single[0].boneio_output: Field required"]


@pytest.mark.asyncio
async def test_the_save_refuses_an_action_missing_what_its_type_needs(device):
    from fastapi import HTTPException

    before = open(device.yaml_config_file, encoding="utf-8").read()
    with pytest.raises(HTTPException) as err:
        await config_core.update_section_content("event", BROKEN_EVENT)
    assert err.value.status_code == 422
    assert "event[0].actions.single[0].boneio_output: Field required" in err.value.detail["errors"]
    assert open(device.yaml_config_file, encoding="utf-8").read() == before


@pytest.mark.asyncio
async def test_the_save_writes_a_valid_event_section(device):
    device.manager.config_helper.restart_required_sections = []
    await config_core.update_section_content("event", GOOD_EVENT)
    assert "out_01" in open(device.yaml_config_file, encoding="utf-8").read()


MISSING_TARGET = [
    {"boneio_input": "in_01", "actions": {"single": [{"action": "output", "boneio_output": "OUT_99"}]}}
]


@pytest.fixture
def no_outputs(device):
    """A running manager that has no output, group, cover or switch at all."""
    device.manager.outputs.get_output.return_value = None
    device.manager.outputs.get_output_group.return_value = None
    return device


@pytest.mark.asyncio
async def test_validation_reports_an_action_on_a_missing_output(no_outputs):
    result = await config_core.validate_section_content("event", MISSING_TARGET)
    assert result["errors"] == [
        "event[0].actions.single[0].boneio_output: no output or output group 'OUT_99'; one on another device needs a remote_outputs entry first, saved (a proposal counts once approved)"
    ]


@pytest.mark.asyncio
async def test_the_save_refuses_a_new_action_on_a_missing_output(no_outputs):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as err:
        await config_core.update_section_content("event", MISSING_TARGET)
    assert err.value.status_code == 422


@pytest.mark.asyncio
async def test_the_save_keeps_a_dangling_action_that_was_already_stored(no_outputs):
    no_outputs.manager.config_helper.get_section.return_value = MISSING_TARGET
    no_outputs.manager.config_helper.restart_required_sections = []
    await config_core.update_section_content("event", MISSING_TARGET)
    assert "OUT_99" in open(no_outputs.yaml_config_file, encoding="utf-8").read()


@pytest.mark.asyncio
async def test_a_remote_input_action_on_a_missing_output_is_reported(no_outputs):
    entry = {"id": "hall", "remote_source": "esphome", "device_id": "d", "input_id": "i",
             "actions": {"single": [{"action": "output", "boneio_output": "OUT_99"}]}}
    result = await config_core.validate_section_content("remote_inputs", [entry])
    assert "remote_inputs[0].actions.single[0].boneio_output: no output or output group 'OUT_99'; one on another device needs a remote_outputs entry first, saved (a proposal counts once approved)" in result["errors"]


@pytest.mark.asyncio
async def test_hold_limits_that_leave_no_moment_are_refused_unless_stored_so(device):
    from fastapi import HTTPException

    action = {"action": "output", "boneio_output": "out_01", "min_duration": 3000, "max_duration": 1000}
    entries = [{"boneio_input": "in_01", "actions": {"long": [action]}}]
    (error,) = (await config_core.validate_section_content("event", entries))["errors"]
    assert error.startswith("event[0].actions.long[0]: min_duration (3000 ms) has to be below max_duration (1000 ms)")
    with pytest.raises(HTTPException) as err:
        await config_core.update_section_content("event", entries)
    assert err.value.status_code == 422 and err.value.detail["errors"] == [error]

    device.manager.config_helper.get_section.return_value = entries
    assert (await config_core.validate_section_content("event", entries))["errors"] == []

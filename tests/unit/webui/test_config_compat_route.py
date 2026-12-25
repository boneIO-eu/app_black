"""Whether a version to go back to starts on the configuration that is there."""

from __future__ import annotations

import pytest

from boneio.core.config.migrations import CURRENT_SCHEMA_VERSION, LEFT_APP_VERSION
from boneio.webui.routes.update import check_config_compat

BUS_AS_LIST = "modbus: [{id: rs485, port: uart4}]\n"
DEAD_ACTION = "event: [{id: a, boneio_input: in_01, actions: {single: [{action: output}]}}]\n"


@pytest.mark.parametrize("rest, target, compatible, needs", [
    (BUS_AS_LIST, "1.7.0.dev7", True, None),
    ("modbus: {uart: uart4}\n", "1.7.0.dev7", False, LEFT_APP_VERSION),
    (DEAD_ACTION, "1.7.0.dev7", False, LEFT_APP_VERSION),
    ("event: [{id: a, boneio_input: in_01, pin: P8_37}]\n", "1.7.0.dev7", True, None),
    ("modbus: {uart: uart4}\n", "1.7.0", True, None),
    ("modbus: {uart: uart4}\n", LEFT_APP_VERSION, True, None),
    ("modbus: {uart: uart4}\n", "1.6.7", False, "1.7.0dev1"),
])
async def test_what_an_upgrade_left_unwritten_counts(tmp_path, monkeypatch, rest, target, compatible, needs):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "boneio").mkdir()
    (tmp_path / "boneio" / "config.yaml").write_text(
        f"boneio: {{name: x, config_version: {CURRENT_SCHEMA_VERSION}, migrations_left: [8, 9]}}\n" + rest)

    answer = await check_config_compat(target)

    assert answer["compatible"] is compatible
    if needs:
        assert answer["min_required_app_version"] == needs and target in answer["message"]


async def test_an_old_configuration_goes_with_the_version_it_is_of(tmp_path, monkeypatch):
    """Its single modbus section is what that version reads."""
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "boneio").mkdir()
    (tmp_path / "boneio" / "config.yaml").write_text("boneio: {name: x, config_version: 7}\nmodbus: {uart: uart4}\n")
    assert (await check_config_compat("1.6.7"))["compatible"] is True

"""On a controller that started without a mistyped action, what only looks things up in the configuration still works."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from boneio.webui.routes import config_actions, config_core, remote_devices

CONFIG = """boneio: {name: x, device_type: 32x10a, version: '1.1', config_version: 12}
output: [{id: lamp, boneio_output: out_01, output_type: light}]
event: [{id: btn, boneio_input: in_01, actions: {single: [{acton: output, boneio_output: lamp}]}}]
remote_devices: [{id: esp, name: Esp, protocol: esphome_api, esphome_api: {host: 10.0.0.5, password: stored}}]
"""


@pytest.fixture(autouse=True)
def path(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(CONFIG, encoding="utf-8")
    state = SimpleNamespace(yaml_config_file=str(tmp_path / "config.yaml"))
    monkeypatch.setattr(config_core, "_app_state", state)
    return state.yaml_config_file


async def test_a_change_of_the_device_type_is_checked():
    answer = await config_actions.validate_device_type_change({"new_device_type": "24x16a", "version": "1.1"})
    assert answer["compatible"] is True


async def test_the_input_wizard_counts_what_there_is():
    answer = await config_actions.get_input_binding_targets()
    assert answer["outputs"] == 1 and answer["free_inputs"] > 0


async def test_discovery_finds_the_stored_password(monkeypatch):
    asked = {}

    async def discover(**given):
        asked.update(given)
        return {"error": "stop here"}

    monkeypatch.setattr(remote_devices, "_esphome",
                        lambda: SimpleNamespace(ESPHOME_API_AVAILABLE=True, discover_esphome_entities=discover))
    with pytest.raises(HTTPException):
        await remote_devices.discover_esphome(
            remote_devices.ESPHomeDiscoverRequest(host="10.0.0.5", port=6053, password=remote_devices.MASK))
    assert asked["password"] == "stored"

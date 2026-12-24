"""An open panel saves a section as a whole, so it has to hear of every change it did not make.

A reload tells of itself. These are the changes of the files that no reload
follows: the running controller stays as it is, so the panels hear only that
what is stored is new.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from boneio.webui.routes import config_actions, config_core, modbus
from tests.unit.webui.test_config_never_stale import device, files  # noqa: F401 - fixtures

INPUTS = """binary_sensor: []
event:
- id: bell
  boneio_input: IN_02
"""


def _stored(*sections: str) -> dict:
    """What a panel is told: read these sections again, nothing that runs has changed."""
    return {"event_type": "config_reload", "sections": list(sections), "done": False}


def _add(device, text: str) -> None:
    config = device.files / "config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + text, encoding="utf-8")


@pytest.mark.parametrize("section, data", [
    ("lm75", [{"id": "rack", "address": 72}]),
    ("can", {"enabled": False}),
])
async def test_a_section_saved_for_the_next_start(device, section, data):
    """An agent and the panel reload nothing after such a save."""
    assert (await config_core.update_section_content(section, data))["status"] == "success"
    assert device.told == [_stored(section)]


async def test_a_section_the_saver_reloads_is_told_by_the_reload_only(device):
    """Each telling is a read of the whole configuration in every open panel."""
    await config_core.update_section_content("areas", [{"id": "hall", "name": "Hall"}])
    assert device.told == []


async def test_a_quick_action(device):
    _add(device, INPUTS)
    device.manager.inputs = SimpleNamespace(_inputs={})
    device.manager.outputs = device.manager.covers = None
    action = {"action": "mqtt", "topic": "door/bell", "action_mqtt_msg": "ring"}
    await config_actions.add_quick_action({"entity_id": "bell", "click_type": "single", "action_def": action})
    assert device.told == [_stored("event")]


async def test_the_inputs_wired_to_the_outputs(device):
    config = device.files / "config.yaml"
    output = "output:\n- id: lamp\n  boneio_output: out_01\n  output_type: light\n"
    config.write_text(config.read_text(encoding="utf-8").replace("output: []\n", output), encoding="utf-8")
    answer = await config_actions.apply_input_bindings({"mode": "none", "restore_state": True})
    assert answer["written"] == {"output": 1}
    assert device.told == [_stored("output")]


async def test_labels_of_a_modbus_device(device):
    _add(device, "modbus_devices:\n- id: meter\n  address: 1\n  model: sdm630\n")
    device.manager._config_file_path = device.path
    coordinator = SimpleNamespace(update_entity_labels=lambda labels: None)
    device.manager.modbus = SimpleNamespace(get_all_coordinators=lambda: {"meter": coordinator})
    await modbus.set_entity_labels("meter", {"voltage": "Mains"}, device.manager)
    assert device.told == [_stored("modbus_devices")]

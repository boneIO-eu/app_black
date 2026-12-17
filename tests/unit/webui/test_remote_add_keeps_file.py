"""Adding a device or importing inputs changes nothing already in the file.

The running config - what GET /api/config serves - has the schema's defaults
filled in (a CAN device's ``device_type``, an input's ``inverted``) and its
keys in the model's order. Only the new entries may reach the file; the
lines already there, a ``!secret`` among them, stay as they were.
"""

from __future__ import annotations

import asyncio
import difflib
from types import SimpleNamespace

import pytest

from boneio.core.auth.api_keys import KeyScope
from boneio.core.config.yaml_util import load_config_from_file, load_yaml_file
from boneio.hardware.can.description import DescribedInput, SlaveDescription
from boneio.webui.routes import config_core, remote_add
from tests.unit.webui import test_mcp
from tests.unit.webui.test_remote_import_ropam import FILE as ROPAM_FILE

device = test_mcp.device
neighbours = test_mcp.neighbours

# As the controller writes it, with what a person may have typed by hand: no
# device_type on the CAN device, no inverted on the input, show_in_ha first.
CONFIG = """\
boneio:
  name: test
  device_type: 24x16A
  version: 1.1
  config_version: 12
output: []
remote_devices:
- id: black_22fda742
  name: Slave
  protocol: can
  can:
    serial: 22fda742
- id: garage
  name: Garage
  protocol: esphome_api
  device_type: esphome
  esphome_api:
    host: 192.168.1.40
    port: 6053
    password: !secret garage_password
remote_inputs:
- id: slave_in1
  show_in_ha: true
  name: Slave IN1
  remote_source: can
  device_id: black_22fda742
  input_id: '1'
  mode: event
"""


@pytest.fixture
def panel(neighbours):
    """The file above, and the panel's view of it as a running controller has it."""
    neighbours.app.include_router(remote_add.router)
    neighbours.headers["Authorization"] = f"Bearer {neighbours.admin}"
    neighbours.config_file.write_text(CONFIG, encoding="utf-8")
    (neighbours.config_file.parent / "secrets.yaml").write_text("garage_password: s3cret\n", encoding="utf-8")
    path = str(neighbours.config_file)
    neighbours.state.manager.config_helper.get_config.side_effect = lambda *a, **k: load_config_from_file(path)
    config_core._config_cache["data"] = config_core.api_shape(load_config_from_file(path))
    assert neighbours.config_file.read_text(encoding="utf-8") == CONFIG  # loading it migrated nothing
    return neighbours


def _only_added(before: str, after: str) -> list[str]:
    """The lines ``after`` adds; fails if any line of ``before`` changed or went."""
    diff = list(difflib.ndiff(before.splitlines(), after.splitlines()))
    assert [line for line in diff if line.startswith("- ")] == []
    return [line[2:] for line in diff if line.startswith("+ ")]


def test_the_view_the_routes_read_has_defaults_the_file_does_not(panel):
    served = config_core._config_cache["data"]
    assert served["remote_devices"][0]["device_type"] == "boneio_black"
    assert served["remote_inputs"][0]["inverted"] is False
    assert "device_type: boneio_black" not in CONFIG and "inverted" not in CONFIG


def test_a_section_save_adds_no_defaults_to_what_it_is_sent(panel):
    """So the defaults the routes wrote came from the view they read, not from the save."""
    inputs = load_yaml_file(str(panel.config_file))["remote_inputs"]
    asyncio.run(config_core.update_section_content("remote_inputs", inputs, None))
    assert not any(line.strip() for line in _only_added(CONFIG, panel.config_file.read_text(encoding="utf-8")))


def test_importing_a_ropam_file_only_adds_its_entries(panel):
    reply = panel.post("/api/remote-devices/import/ropam", json={"content": ROPAM_FILE, "selected": ["in2"]})
    assert reply.status_code == 200, reply.text
    assert reply.json()["saved"] is True
    after = panel.config_file.read_text(encoding="utf-8")
    added = _only_added(CONFIG, after)
    assert "    password: !secret garage_password\n" in after
    assert "s3cret" not in after
    assert not any("inverted" in line or "boneio_black" in line for line in added)
    stored = load_yaml_file(str(panel.config_file))
    assert [d["id"] for d in stored["remote_devices"]] == ["black_22fda742", "garage", "ropam_c4"]
    assert [i["id"] for i in stored["remote_inputs"]] == ["slave_in1", "ropam_c4_in2"]
    assert stored["remote_devices"][1]["esphome_api"]["password"] == "s3cret"
    panel.state.manager.reload_config.assert_awaited()


def _slave_on_the_bus(panel):
    panel.state.manager.canopen.nodes = {11: SimpleNamespace(
        kind="black", serial="cc123456",
        description=SlaveDescription(inputs=(DescribedInput(7, "door", "Drzwi", "binary_sensor", "door"),)))}


def test_adding_a_slave_black_only_adds_it_and_its_inputs(panel):
    _slave_on_the_bus(panel)
    reply = panel.post("/api/remote-devices/add-discovered", json={"kind": "can_black", "serial": "cc123456"})
    assert reply.status_code == 200, reply.text
    after = panel.config_file.read_text(encoding="utf-8")
    added = _only_added(CONFIG, after)
    assert "- id: black_cc123456" in added and "- id: black_cc123456_door" in added
    assert "s3cret" not in after
    stored = load_yaml_file(str(panel.config_file))
    assert [d["id"] for d in stored["remote_devices"]] == ["black_22fda742", "garage", "black_cc123456"]
    assert stored["remote_inputs"][-1] == {
        "id": "black_cc123456_door", "name": "Drzwi", "remote_source": "can", "device_id": "black_cc123456",
        "input_id": "7", "mode": "binary_sensor", "show_in_ha": True, "device_class": "door"}


def test_a_write_key_still_leaves_a_restore_point_and_says_what_it_saved(panel):
    _slave_on_the_bus(panel)
    token = test_mcp._key(panel, KeyScope.WRITE)
    reply = panel.post("/api/remote-devices/add-discovered", json={"kind": "can_black", "serial": "cc123456"},
                       headers={"Authorization": f"Bearer {token}"})
    assert reply.status_code == 200, reply.text
    _only_added(CONFIG, panel.config_file.read_text(encoding="utf-8"))
    assert len(test_mcp._backups(panel)) == 1
    saved = [kw["where"] for kind, kw in panel.events if kind == "config_saved_by_key"]
    assert saved == ["'remote_devices' by 'agent-write'", "'remote_inputs' by 'agent-write'"]


def test_an_included_section_is_added_to_in_its_own_file(panel):
    head, inputs = CONFIG.split("remote_inputs:\n")
    panel.config_file.write_text(head + "remote_inputs: !include remote_inputs.yaml\n", encoding="utf-8")
    included = panel.config_file.parent / "remote_inputs.yaml"
    included.write_text(inputs, encoding="utf-8")
    before = panel.config_file.read_text(encoding="utf-8")
    reply = panel.post("/api/remote-devices/import/ropam", json={"content": ROPAM_FILE, "selected": ["in2"]})
    assert reply.status_code == 200, reply.text
    assert _only_added(before, panel.config_file.read_text(encoding="utf-8"))[-1] == "  device_type: generic"
    assert "- id: ropam_c4_in2" in _only_added(inputs, included.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("text", "section", "expected"),
    [
        ("a: 1\n", "items", "a: 1\nitems:\n- id: x\n"),
        ("a: 1", "items", "a: 1\nitems:\n- id: x\n"),
        ("items: []\nb: 2\n", "items", "items:\n- id: x\nb: 2\n"),
        ("items:\nb: 2\n", "items", "items:\n- id: x\nb: 2\n"),
        ("items:\n  - id: a  # mine\n\n# about b\nb: 2\n", "items", "items:\n  - id: a  # mine\n  - id: x\n\n# about b\nb: 2\n"),
        ("items: !include items.yaml\n", "items", "items: !include items.yaml\n"),
    ],
)
def test_entries_go_after_the_last_line_of_their_section(tmp_path, text, section, expected):
    from boneio.core.config.yaml_patch import append_list_entries

    config = tmp_path / "config.yaml"
    config.write_text(text, encoding="utf-8")
    append_list_entries(config, section, [{"id": "x"}])
    assert config.read_text(encoding="utf-8") == expected
    if "!include" in text:
        assert (tmp_path / "items.yaml").read_text(encoding="utf-8") == "- id: x\n"

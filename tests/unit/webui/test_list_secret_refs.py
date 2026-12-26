"""A save of remote_devices from the panel keeps each device's ``!secret``.

The panel posts the whole list back, masked; the save puts the stored values
back and dumps the section. A password that was ``!secret name`` in the file
must stay one, and its value must not reach config.yaml.
"""

from __future__ import annotations

import pytest
import yaml

from boneio.core.auth.api_keys import KeyScope
from boneio.core.config.secret_masking import MASK
from boneio.core.config.yaml_util import load_config_from_file, load_yaml_file, update_config_section
from boneio.webui.routes import config_core
from boneio.webui.routes import proposals as proposal_routes
from tests.unit.webui import test_mcp, test_remote_add_keeps_file

device = test_mcp.device
neighbours = test_mcp.neighbours
panel = test_remote_add_keeps_file.panel

CONFIG = """\
boneio:
  name: test
  device_type: 24x16A
  version: 1.1
  config_version: 12
output: []
remote_devices:
- id: porch
  name: Porch
  protocol: esphome_api
  device_type: esphome
  esphome_api:
    host: 192.168.1.41
    port: 6053
    password: !secret porch_api
- id: shed
  name: Shed
  protocol: esphome_api
  device_type: esphome
  esphome_api:
    host: 192.168.1.42
    port: 6053
    password: !secret shed_api
"""
SECRETS = "porch_api: porch-secret-41\nshed_api: shed-secret-42\nunrelated: keep-me\n"


@pytest.fixture
def two_devices(device):
    device.config_file.write_text(CONFIG, encoding="utf-8")
    (device.config_file.parent / "secrets.yaml").write_text(SECRETS, encoding="utf-8")
    path = str(device.config_file)
    device.state.manager.config_helper.get_config.side_effect = lambda *a, **k: load_config_from_file(path)
    config_core._config_cache["data"] = config_core.api_shape(load_config_from_file(path))
    return device


def _shown() -> list[dict]:
    shown = config_core._masked(config_core._config_cache["data"], None)["remote_devices"]
    assert [d["esphome_api"]["password"] for d in shown] == [MASK, MASK]
    return shown


def _texts(device) -> tuple[str, dict]:
    return (device.config_file.read_text(encoding="utf-8"),
            yaml.safe_load((device.config_file.parent / "secrets.yaml").read_text(encoding="utf-8")))


async def test_a_panel_save_keeps_every_reference(two_devices):
    porch, shed = _shown()
    shed["esphome_api"]["host"] = "192.168.1.52"
    await config_core.update_section_content("remote_devices", [porch, shed], None)

    text, secrets = _texts(two_devices)
    assert "    password: !secret porch_api\n" in text and "    password: !secret shed_api\n" in text
    assert "secret-41" not in text and "secret-42" not in text and MASK not in text
    assert secrets == yaml.safe_load(SECRETS)
    assert load_yaml_file(str(two_devices.config_file))["remote_devices"][1]["esphome_api"]["host"] == "192.168.1.52"


async def test_deleting_a_device_leaves_its_secret_and_the_next_keeps_its_own(two_devices):
    await config_core.update_section_content("remote_devices", _shown()[1:], None)

    text, secrets = _texts(two_devices)
    assert "porch" not in text and "    password: !secret shed_api\n" in text
    assert secrets == yaml.safe_load(SECRETS)
    assert load_yaml_file(str(two_devices.config_file))["remote_devices"][0]["esphome_api"]["password"] == "shed-secret-42"


async def test_a_password_changed_in_the_panel_goes_to_secrets_yaml(two_devices):
    porch, shed = _shown()
    porch["esphome_api"]["password"] = "porch-typed-77"
    await config_core.update_section_content("remote_devices", [shed, porch], None)

    text, secrets = _texts(two_devices)
    assert "porch-typed-77" not in text and "    password: !secret porch_api\n" in text
    assert secrets == {**yaml.safe_load(SECRETS), "porch_api": "porch-typed-77"}


async def test_approving_a_proposed_device_keeps_the_neighbours_reference(panel):
    reply = test_mcp._call(panel, test_mcp._key(panel, KeyScope.PROPOSE), "boneio_add_discovered_device",
                           kind="wled", host="192.168.1.50")
    assert reply["result"]["isError"] is False, test_mcp._text(reply)
    (pending,) = proposal_routes._store().list()
    await proposal_routes.approve_proposal(pending.id, test_mcp.AGENT_REQUEST, None)

    text = panel.config_file.read_text(encoding="utf-8")
    assert "192.168.1.50" in text
    assert "    password: !secret garage_password\n" in text and "s3cret" not in text


def test_a_number_in_secrets_yaml_stays_a_reference(two_devices):
    path = str(two_devices.config_file)
    (two_devices.config_file.parent / "secrets.yaml").write_text(SECRETS.replace("shed-secret-42", "4242"), encoding="utf-8")
    porch, shed = load_yaml_file(path)["remote_devices"]
    assert shed["esphome_api"]["password"] == 4242
    assert update_config_section(path, "remote_devices", [{**porch, "name": "Ganek"}, shed])["status"] == "success"
    text, secrets = _texts(two_devices)
    assert "    password: !secret shed_api\n" in text and "4242" not in text and secrets["shed_api"] == 4242

    shed["esphome_api"]["password"] = "typed-77"
    assert update_config_section(path, "remote_devices", [porch, shed])["status"] == "success"
    text, secrets = _texts(two_devices)
    assert "    password: !secret shed_api\n" in text and "typed-77" not in text and secrets["shed_api"] == "typed-77"

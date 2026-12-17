"""A masked password posted back in a list entry comes from the entry with the same id.

The panel is shown a placeholder instead of each device's password and posts
the whole remote_devices list back. Deleting or reordering devices there must
not hand one device's password to another.
"""

from __future__ import annotations

import pytest

from boneio.core.config.secret_masking import MASK
from boneio.core.config.yaml_util import load_config_from_file, load_yaml_file
from boneio.webui.routes import config_core
from tests.unit.webui import test_mcp

device = test_mcp.device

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
    password: porch-pass-41
- id: shed
  name: Shed
  protocol: esphome_api
  device_type: esphome
  esphome_api:
    host: 192.168.1.42
    port: 6053
    password: shed-pass-42
"""


@pytest.fixture
def two_devices(device):
    device.config_file.write_text(CONFIG, encoding="utf-8")
    path = str(device.config_file)
    device.state.manager.config_helper.get_config.side_effect = lambda *a, **k: load_config_from_file(path)
    config_core._config_cache["data"] = config_core.api_shape(load_config_from_file(path))
    return device


def _shown() -> list[dict]:
    shown = config_core._masked(config_core._config_cache["data"], None)["remote_devices"]
    assert [d["esphome_api"]["password"] for d in shown] == [MASK, MASK]
    return shown


def _passwords(device) -> dict[str, str | None]:
    stored = load_yaml_file(str(device.config_file))["remote_devices"]
    return {d["id"]: d["esphome_api"].get("password") for d in stored}


async def test_deleting_a_device_leaves_the_next_one_its_own_password(two_devices):
    await config_core.update_section_content("remote_devices", _shown()[1:], None)

    assert _passwords(two_devices) == {"shed": "shed-pass-42"}
    assert "porch-pass-41" not in two_devices.config_file.read_text(encoding="utf-8")


async def test_reordered_devices_keep_their_own_passwords(two_devices):
    porch, shed = _shown()
    await config_core.update_section_content("remote_devices", [shed, porch], None)

    assert _passwords(two_devices) == {"shed": "shed-pass-42", "porch": "porch-pass-41"}


async def test_a_mask_on_an_id_nothing_stored_has_is_dropped(two_devices):
    porch, shed = _shown()
    shed["id"] = "barn"
    await config_core.update_section_content("remote_devices", [porch, shed], None)

    assert _passwords(two_devices) == {"porch": "porch-pass-41", "barn": None}
    assert MASK not in two_devices.config_file.read_text(encoding="utf-8")

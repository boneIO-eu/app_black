"""Saving any section unchanged changes nothing else in the configuration.

One test for the whole save path: every section of a realistic configuration
(a factory template, sections in included files and inline, a !secret, and
remote devices whose blocks are named like top-level sections) is saved back
as it was read. The other sections must come back untouched and the saved one
as it was, less the defaults a save drops. Saving the CAN settings once
replaced every Edge Input 4's serial this way, and saving MQTT kept inline
every remote Black's mqtt block.
"""

from __future__ import annotations

import copy
import shutil

import pytest
import yaml

from boneio.core.config.yaml_util import load_yaml_file, strip_default_values, update_config_section
from boneio.factory_config import FACTORY_CONFIG_DIR

TEMPLATE = FACTORY_CONFIG_DIR / "1.1" / "cover"

INLINE_SECTIONS = """
can:
  enabled: true
  mode: master
  node_id: 1

areas:
- id: hall
  name: Hall

remote_devices:
- id: salon
  name: Salon Black
  protocol: mqtt
  device_type: boneio_black
  mqtt:
    outputs:
    - id: out_01
      name: Lamp
- id: ein4_hall
  name: Hall buttons
  protocol: can
  device_type: edge_input4
  can:
    serial: a83c6b64
- id: kitchen_led
  name: Kitchen LED
  protocol: wled
  wled:
    host: kitchen.local

remote_inputs:
- id: hall_1
  name: Hall 1
  remote_source: can
  device_id: ein4_hall
  input_id: '1'
  mode: event
"""


def _configuration(tmp_path, mqtt_inline: bool) -> str:
    shutil.copytree(TEMPLATE, tmp_path, dirs_exist_ok=True)
    config = tmp_path / "config.yaml"
    text = config.read_text() + INLINE_SECTIONS
    if mqtt_inline:
        mqtt = (tmp_path / "mqtt.yaml").read_text()
        indented = "".join(f"  {line}\n" if line.strip() else "\n" for line in mqtt.splitlines())
        text = text.replace("mqtt: !include mqtt.yaml\n", f"mqtt:\n{indented}")
        (tmp_path / "mqtt.yaml").unlink()
    config.write_text(text)
    return str(config)


def _sections(mqtt_inline: bool) -> list[tuple[bool, str]]:
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as d:
        return [(mqtt_inline, name) for name in load_yaml_file(_configuration(Path(d), mqtt_inline))]


@pytest.mark.parametrize(("mqtt_inline", "section"), _sections(False) + _sections(True))
def test_saving_a_section_unchanged_changes_nothing_else(tmp_path, mqtt_inline, section):
    config_file = _configuration(tmp_path, mqtt_inline)
    before = load_yaml_file(config_file)

    result = update_config_section(config_file, section, copy.deepcopy(before[section]))

    assert result["status"] == "success", result
    after = load_yaml_file(config_file)
    assert list(after) == list(before), "sections added, lost or reordered"
    for name in before:
        if name != section:
            assert after[name] == before[name], f"saving '{section}' changed '{name}'"
    assert after[section] == strip_default_values(copy.deepcopy(before[section]))
    # The broker password is still a reference, not written out in the clear.
    secret = yaml.safe_load((tmp_path / "secrets.yaml").read_text())["mqtt_password"]
    written = "".join(p.read_text() for p in tmp_path.glob("*.yaml") if p.name != "secrets.yaml")
    assert str(secret) not in written
    assert "!secret mqtt_password" in written

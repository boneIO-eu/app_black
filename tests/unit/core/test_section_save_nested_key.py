"""Saving a section rewrites that top-level section only.

The section was found by its name at any indent, so saving the CAN settings
also replaced the ``can:`` block (the serial) of an Edge Input 4 in
remote_devices, and the controller started in recovery mode.
"""

from __future__ import annotations

from boneio.core.config.yaml_util import load_yaml_file, update_config_section

CONFIG = """\
boneio:
  name: t
can:
  enabled: true
  mode: master
  node_id: 1
remote_devices:
- id: ein4_hall
  name: Hall
  protocol: can
  device_type: edge_input4
  can:
    serial: a83c6b64
"""


def test_a_nested_key_of_the_same_name_is_left_alone(tmp_path):
    config_file = tmp_path / "config.yaml"
    config_file.write_text(CONFIG)

    result = update_config_section(str(config_file), "can", {"enabled": False, "mode": "master", "node_id": 1})

    assert result["status"] == "success", result
    config = load_yaml_file(str(config_file))
    assert config["can"] == {"enabled": False, "mode": "master", "node_id": 1}
    assert config["remote_devices"][0]["can"] == {"serial": "a83c6b64"}

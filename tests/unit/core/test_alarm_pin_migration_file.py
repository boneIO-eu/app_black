"""Hashing plain alarm PIN codes rewrites them in the file's own section.

The migration wrote back the running config's template list, which has the
schema's defaults filled in, so they all landed in the user's file.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import yaml

from boneio.components.template.alarm_panel import AlarmPinCode
from boneio.core.config.yaml_util import load_yaml_file
from boneio.core.manager.templates.alarm import AlarmManager

TEMPLATES = """\
# Dom Pawła: alarm i ogrzewanie
# nie ruszać
- id: heating  # salon
  platform: thermostat
- platform: "alarm_control_panel"
  id: dom
  codes:
  # domownicy
  - {name: Ja, code: 0123}  # ja
  - name: Żona
    # od 2024
    code: '9753'   # stary
  - name: Sąsiad
    code: !secret pin
  - name: Stary
    code: "%s"
  zones: []

# koniec
"""


@pytest.mark.parametrize("line_break", ["\n", "\r\n"])
@pytest.mark.parametrize("apart", [False, True], ids=["in config.yaml", "in a file"])
def test_every_other_line_stays_where_it_is(tmp_path, apart, line_break):
    """Comments at the left margin at the top of the section, too."""
    text = TEMPLATES % AlarmPinCode.hash_code("1111")
    head, tail = "boneio: {name: x}\ntemplate:\n", "output: []\n"
    config, held = tmp_path / "config.yaml", tmp_path / ("template.yaml" if apart else "config.yaml")
    before = (text if apart else head + text + tail).replace("\n", line_break)
    if apart:
        config.write_text(head.replace("template:", "template: !include template.yaml") + tail, encoding="utf-8")
    held.write_bytes(before.encode())
    (tmp_path / "secrets.yaml").write_text("pin: 4321\nother: 1\n", encoding="utf-8")

    manager = AlarmManager.__new__(AlarmManager)
    manager._manager = MagicMock()
    manager._manager._config_helper.get_config.return_value = load_yaml_file(str(config))
    manager._manager._config_helper._config_file_path = str(config)
    manager._migrate_codes_to_hashes([])

    def quoted(code: str) -> str:
        return f'"{AlarmPinCode.hash_code(code)}"'

    # 0123 is the number 83 to YAML, which is what the alarm took until now.
    want = before.replace("code: 0123", f"code: {quoted('83')}").replace("'9753'", quoted("9753")).replace(
        "!secret pin", quoted("4321"))
    assert held.read_bytes().decode() == want
    assert (tmp_path / "secrets.yaml").read_text(encoding="utf-8") == "pin: 4321\nother: 1\n"
    manager._manager._config_helper.get_config.return_value = load_yaml_file(str(config))
    manager._migrate_codes_to_hashes([])
    assert held.read_bytes().decode() == want  # nothing more to do


def test_codes_in_a_file_of_their_own_are_hashed_all_the_same(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text("template:\n- !include alarm.yaml\n", encoding="utf-8")
    (tmp_path / "alarm.yaml").write_text("platform: alarm_control_panel\nid: dom\ncodes:\n- {name: Ja, code: 1234}\n")
    manager = AlarmManager.__new__(AlarmManager)
    manager._manager = MagicMock()
    manager._manager._config_helper.get_config.return_value = load_yaml_file(str(config))
    manager._manager._config_helper._config_file_path = str(config)
    manager._migrate_codes_to_hashes([])
    (entry,) = load_yaml_file(str(config))["template"]
    assert entry["codes"][0]["code"] == AlarmPinCode.hash_code("1234")


def test_only_the_codes_change_in_the_file(tmp_path):
    panel = {"platform": "alarm_control_panel", "id": "dom", "codes": [{"name": "Ja", "code": "1234"}]}
    config_file = tmp_path / "config.yaml"
    config_file.write_text(yaml.safe_dump({"template": [panel]}), encoding="utf-8")

    running = {"template": [{**panel, "codes": [dict(panel["codes"][0])], "arming_time": 30, "delay_time": 30}]}
    alarm = AlarmManager.__new__(AlarmManager)
    alarm._manager = MagicMock()
    alarm._manager._config_helper.get_config.return_value = running
    alarm._manager._config_helper._config_file_path = str(config_file)

    alarm._migrate_codes_to_hashes([])

    hashed = AlarmPinCode.hash_code("1234")
    written = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert written["template"] == [{**panel, "codes": [{"name": "Ja", "code": hashed}]}]
    assert running["template"][0]["codes"][0]["code"] == hashed

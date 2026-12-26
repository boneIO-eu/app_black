"""Single entries of a section: added, changed and removed by id, and nothing else in the file moves."""

from __future__ import annotations

import asyncio
import difflib
import json

import pytest
from fastapi import HTTPException

from boneio.core.auth.api_keys import KeyScope
from boneio.core.config.config_helper import ConfigHelper
from boneio.core.config.secret_masking import MASK
from boneio.core.config.yaml_util import load_config_from_file, load_yaml_file
from boneio.webui.routes import config_core, config_entries
from boneio.webui.routes import proposals as proposal_routes
from tests.unit.webui import test_mcp
from tests.unit.webui.test_mcp import _call, _key, _text

device = test_mcp.device

CONFIG = """\
# Dom Pawła
boneio:
  name: test
  device_type: 32x10A
  version: 1.1
  config_version: 12
areas:
- {id: hall, name: Hol}
- {id: kitchen, name: Kuchnia}

output:
  # Parter
  - id: lamp     # nad stołem
    name: "Żarówka"
    boneio_output: OUT_01
    output_type: light
    area: hall
  - name: Pompa ciepła
    boneio_output: out_02
    momentary_turn_on: 4h
    output_type: switch
  # siren
  - id: siren
    boneio_output: OUT_03
    output_type: switch
output_group:
- id: all
  outputs: [lamp, siren]
cover:
- id: blind
  open_relay: OUT_05
  close_relay: OUT_06
  open_time: 20s
  close_time: 20s
event: !include event.yaml
location:
  latitude: !secret lat
  longitude: 21.0
adc: []
"""
EVENTS = """\
# buttons
- id: door
  boneio_input: IN_01
  actions:
    single:
      # the lamp by the door
      - action: output
        boneio_output: lamp
      - action: output
        boneio_output: siren
        condition: {type: state, entity: output, entity_id: lamp, state: is_on}
- boneio_input: IN_02   # no id
  name: lamp
"""


@pytest.fixture
def house(device, monkeypatch):
    """The files above under a real ConfigHelper; every output of the file runs."""
    path = device.config_file
    path.write_text(CONFIG, encoding="utf-8")
    (path.parent / "event.yaml").write_text(EVENTS, encoding="utf-8")
    (path.parent / "secrets.yaml").write_text("lat: 52.1\n", encoding="utf-8")
    manager = device.state.manager
    manager.config_helper = ConfigHelper(config_file_path=str(path))
    manager.config_helper._config_cache = load_config_from_file(str(path))
    running = {"lamp", "siren", "out_02", "OUT_05", "OUT_06"}
    manager.outputs.get_output.side_effect = lambda name: name if name in running else None
    manager.outputs.get_output_group.return_value = None
    manager.covers.get_cover.return_value = None
    manager.covers.get_controllable.return_value = None
    monkeypatch.setattr(config_core, "_schedule_debounced_cache_rebuild", lambda _file: None)
    config_core._config_cache.update(data=None, stamp=None)
    assert path.read_text(encoding="utf-8") == CONFIG  # loading it migrated nothing
    return device


def _file(house, name="config.yaml"):
    return (house.config_file.parent / name).read_text(encoding="utf-8")


def _diff(before: str, after: str) -> list[str]:
    return [line for line in difflib.ndiff(before.splitlines(), after.splitlines()) if line[0] in "+-"]


def _save(house, section, *changes, scope=KeyScope.WRITE):
    reply = _call(house, _key(house, scope), "boneio_save", section=section, changes=list(changes))
    assert reply["result"]["isError"] is False, _text(reply)
    return json.loads(_text(reply))


def _refusal(house, section, *changes, tool="boneio_save", **args):
    before = [_file(house), _file(house, "event.yaml")]
    reply = _call(house, _key(house, KeyScope.WRITE), tool, section=section, changes=list(changes), **args)
    assert reply["result"]["isError"] is True, _text(reply)
    assert [_file(house), _file(house, "event.yaml")] == before
    return _text(reply)


# ------------------------------------------------------------------ the file


def test_a_changed_entry_changes_its_named_lines_only(house):
    answer = _save(house, "output", {"id": "lamp", "set": {"name": "Lampa", "restore_state": False}, "unset": ["area"]})
    assert answer["applied"] is True and "ids" not in answer and "still_used_by" not in answer
    assert _diff(CONFIG, _file(house)) == [
        '-     name: "Żarówka"', "+     name: Lampa", "-     area: hall", "+     restore_state: false"]
    house.state.manager.reload_config.assert_awaited_once_with(reload_sections=["output"])
    assert [kind for kind, _ in house.events] == ["config_saved_by_key"]
    assert list((house.config_file.parent / "backups").iterdir())


def test_an_added_entry_goes_last_with_what_the_agent_chose(house):
    # Copied from a served entry: the pin of another output, nulls and an empty text among it.
    new = {"id": "fan", "name": "Wentylator łazienka", "boneio_output": "OUT_07", "output_type": "switch",
           "kind": "mcp", "pin": 3, "mcp_id": "mcp1", "area": None, "interlock_group": "", "momentary_turn_on": "90s"}
    answer = _save(house, "output", {"add": new})
    assert answer["ids"] == ["fan"]
    assert _diff(CONFIG, _file(house)) == [
        "+   - id: fan", "+     name: Wentylator łazienka", "+     boneio_output: OUT_07",
        "+     output_type: switch", "+     momentary_turn_on: 90s"]


def test_optional_fields_a_client_fills_in_with_nothing_are_no_part_of_a_change(house):
    empty = {"unset": [], "add": None, "remove": False}
    _save(house, "output", {"id": "lamp", "set": {"name": "Lampa"}, **empty},
          {"add": {"id": "fan", "boneio_output": "OUT_07"}, "id": "", "set": {}, "unset": [], "remove": False},
          {"id": "siren", "remove": True, "set": {}, "unset": [], "add": {}})
    assert [e.get("id") for e in load_yaml_file(str(house.config_file))["output"]] == ["lamp", None, "fan"]


def test_a_removed_entry_and_what_still_names_it(house):
    answer = _save(house, "output", {"id": "lamp", "remove": True})
    assert "lamp" not in [e.get("id") for e in load_yaml_file(str(house.config_file))["output"]]
    # Named in reference fields only: the input whose name is "lamp" is not one of them.
    assert answer["still_used_by"] == [
        {"section": "output_group", "entry": "all", "field": "outputs[0]"},
        {"section": "event", "entry": "door", "field": "actions.single[0].boneio_output"},
        {"section": "event", "entry": "door", "field": "actions.single[1].condition.entity_id"},
    ]
    assert _save(house, "cover", {"id": "blind", "remove": True})["still_used_by"] == []
    assert load_yaml_file(str(house.config_file))["cover"] == []


def test_a_sensor_of_the_device_with_the_longer_id_is_not_the_other_ones(house):
    house.config_file.write_text(CONFIG + """\
modbus:
- {id: rs485, port: uart1}
modbus_devices:
- {id: pump, address: 1, model: sdm120}
- {id: pump_2, address: 2, model: sdm120}
threshold:
- {id: t1, sensor_id: pump_voltage, above: 1}
- {id: t2, sensor_id: pump_2_voltage, above: 1}
""", encoding="utf-8")
    assert _save(house, "modbus_devices", {"id": "pump", "remove": True})["still_used_by"] == [
        {"section": "threshold", "entry": "t1", "field": "sensor_id"}]


def test_a_command_topic_of_this_controller_names_an_output_too(house):
    own = house.state.manager.config_helper.topic_prefix
    actions = {"single": [
        {"action": "mqtt", "topic": f"{own}/cmd/output/siren/set", "action_mqtt_msg": "ON"},
        {"action": "mqtt", "topic": "boneio/blkother/cmd/output/siren/set", "action_mqtt_msg": "ON"},
        {"action": "mqtt", "topic": f"{own}/cmd/cover/siren/set", "action_mqtt_msg": "OPEN"}]}
    _save(house, "event", {"id": "in_02", "set": {"actions": actions}})
    assert {"section": "event", "entry": "in_02", "field": "actions.single[0].topic"} in (
        found := _save(house, "output", {"id": "siren", "remove": True})["still_used_by"])
    assert not any("single[1].topic" in e["field"] or "single[2]" in e["field"] for e in found)


def test_a_board_terminal_of_the_same_name_is_no_reference(house):
    house.config_file.write_text(CONFIG.replace("- name: Pompa ciepła\n    boneio_output: out_02",
                                                "- id: OUT_03\n    boneio_output: out_02"), encoding="utf-8")
    assert _save(house, "output", {"id": "OUT_03", "remove": True})["still_used_by"] == []


def test_the_section_in_an_included_file(house):
    actions = {"single": [{"action": "output", "boneio_output": "siren"}]}
    _save(house, "event", {"id": "in_02", "set": {"name": "Dzwonek"}}, {"id": "door", "set": {"actions": actions}},
          {"add": {"id": "bell", "boneio_input": "IN_03", "pin": "P8_1"}})
    assert _file(house) == CONFIG
    assert _file(house, "event.yaml") == """\
# buttons
- id: door
  boneio_input: IN_01
  actions:
    single:
    - action: output
      boneio_output: siren
- boneio_input: IN_02   # no id
  name: Dzwonek
- id: bell
  boneio_input: IN_03
"""


def test_the_first_and_the_last_entry_of_a_section(house):
    sensor = {"id": "level", "pin": "P9_33", "update_interval": "30s"}
    assert _save(house, "adc", {"add": sensor})["ids"] == ["level"]
    assert _save(house, "threshold", {"add": {"id": "wet", "sensor_id": "level", "above": 3}})["ids"] == ["wet"]
    assert _save(house, "adc", {"id": "level", "remove": True})["still_used_by"] == [
        {"section": "threshold", "entry": "wet", "field": "sensor_id"}]
    _save(house, "threshold", {"id": "wet", "remove": True})
    assert _file(house) == CONFIG + "threshold: []\n"


def test_a_single_block_section_takes_changes_without_an_id(house):
    _save(house, "location", {"set": {"longitude": 20.5}})
    assert _file(house) == CONFIG.replace("21.0", "20.5")
    _save(house, "oled", {"set": {"enabled": True, "screens": ["uptime"]}})  # not in the file yet
    assert load_yaml_file(str(house.config_file))["oled"] == {"enabled": True, "screens": ["uptime"]}
    assert "single block" in _refusal(house, "location", {"add": {"latitude": 1}})
    assert "leave 'ids' out" in _text(_call(house, _key(house, KeyScope.READ), "boneio_get_config",
                                            section="location", ids=["x"]))


def test_a_hundred_changes_at_once(house):
    added = [{"add": {"id": f"vs{i}", "name": f"Switch {i}"}} for i in range(100)]
    assert len(_save(house, "virtual_switch", *added)["ids"]) == 100
    _save(house, "virtual_switch", *[{"id": f"vs{i}", "set": {"name": f"S{i}"}} if i % 2 else
                                     {"id": f"vs{i}", "remove": True} for i in range(100)])
    assert [e["name"] for e in load_yaml_file(str(house.config_file))["virtual_switch"]] == [
        f"S{i}" for i in range(1, 100, 2)]


# ---------------------------------------------------------------- no change


@pytest.mark.parametrize(("section", "change"), [
    ("location", {"set": {"longitude": 21.0}}),
    ("location", {"unset": ["elevation"]}),
    ("oled", {"unset": ["screens"]}),  # not in the file at all
    ("output", {"id": "lamp", "set": {"name": "Żarówka"}, "unset": ["interlock_group"]}),
    ("output", {"id": "lamp", "set": {"id": "lamp"}}),
    ("areas", {"add": {"name": "Hol", "id": "hall"}}),  # sent again after an answer that got lost
])
def test_a_change_that_is_there_already_is_done_without_a_write(house, section, change):
    answer = _save(house, section, change)
    assert answer["applied"] is True and "already" in answer["message"]
    assert answer.get("ids") == (["hall"] if "add" in change else None)
    assert _file(house) == CONFIG and house.events == [] and not (house.config_file.parent / "backups").exists()
    house.state.manager.reload_config.assert_not_awaited()
    token = _key(house, KeyScope.PROPOSE)
    reply = _call(house, token, "boneio_validate", section=section, changes=[change])
    assert json.loads(_text(reply))["valid"] is True


@pytest.mark.parametrize("latitude", [52.1, 50.0])
def test_a_value_kept_in_secrets_is_answered_alike_whatever_it_is(house, latitude):
    answer = _save(house, "location", {"set": {"latitude": latitude}})
    assert answer == {"status": "success", "message": "Section 'location' saved successfully",
                      "restart_pending": False, "applied": True}
    house.state.manager.reload_config.assert_awaited_once()


@pytest.mark.parametrize("why", ["a reload failed", "a hand edit"])
def test_a_repeat_applies_what_does_not_run_yet(house, why):
    from boneio.exceptions import Reason

    manager = house.state.manager
    if why == "a reload failed":
        manager.failed_reloads = {"output": Reason("the bus broke", "the bus broke")}
    else:
        house.config_file.write_text(CONFIG.replace("Żarówka", "Lampa"), encoding="utf-8")
    before = _file(house)
    same = {"id": "lamp", "set": {"name": "Lampa" if why == "a hand edit" else "Żarówka"}}
    assert _save(house, "output", same)["applied"] is True
    manager.reload_config.assert_awaited_once_with(reload_sections=["output"])
    assert _file(house) == before and not (house.config_file.parent / "backups").exists()

    manager.reload_config.return_value = {
        "status": "error", "failed_sections": [{"section": "output", "error": Reason("bus: x", "output 'lamp' failed")}]}
    if why == "a reload failed":
        assert _save(house, "output", same)["not_applied"] == [{"section": "output", "error": "output 'lamp' failed"}]


def test_a_repeat_in_a_section_that_waits_for_a_restart_says_so(house):
    text = CONFIG + "modbus:\n- {id: rs485, port: uart1}\n"
    house.config_file.write_text(text, encoding="utf-8")  # by hand; the application runs without it
    answer = asyncio.run(config_entries.change_entries(
        "modbus", config_entries.Entries(changes=[{"id": "rs485", "set": {"port": "uart1"}}])))
    assert answer["applied"] is False and answer["not_applied"][0]["section"] == "modbus"
    house.state.manager.reload_config.assert_not_awaited()


@pytest.mark.parametrize("output", [
    "- !include lamp.yaml\n",
    "- &base {id: other, output_type: switch}\n- <<: *base\n  id: lamp\n  name: L\n",
])
def test_an_entry_put_together_from_elsewhere_is_never_called_unchanged(house, output):
    # What it holds may come from a file or an entry the key is not told of.
    (house.config_file.parent / "lamp.yaml").write_text("id: lamp\nname: L\noutput_type: switch\n", encoding="utf-8")
    house.config_file.write_text(CONFIG[:CONFIG.index("output:")] + "output:\n" + output, encoding="utf-8")
    texts = [_text(_call(house, _key(house, KeyScope.WRITE), "boneio_save", section="output",
                         changes=[{"id": "lamp", "set": {"output_type": kind}}])) for kind in ("switch", "light")]
    assert texts[0] == texts[1] and "already" not in texts[0]


# ------------------------------------------------------------- behind !secret

SECRET_FIELDS = {
    "float": ("threshold", "above", "20.5", 21.5), "integer": ("threshold", "above", "20", 25),
    "negative": ("threshold", "below", "3", -4.5), "number once a float": ("threshold", "above", "20.5", 7),
    "digits": ("threshold", "name", '"0123"', "0456"), "digits, once a word": ("threshold", "name", "Hot", "0456"),
    "a word YAML reads otherwise": ("threshold", "name", "Hot", "yes"), "a quote": ("threshold", "name", "Hot", 'a "b" \\ #c'),
    "bool": ("output", "restore_state", "true", False), "coordinate": ("location", "latitude", "52.1", -50.5),
}


@pytest.fixture
def secretive(house):
    """``secretive(section, field, value)``: the field reads a secret of that value, written as YAML."""

    def leave(section: str, field: str, value: str) -> None:
        text = CONFIG + "threshold:\n- {id: hot, name: Hot, sensor_id: t, above: -100, below: 100}\n"
        if section == "threshold":
            text = text.replace(f"{field}: " + {"name": "Hot", "above": "-100", "below": "100"}[field], f"{field}: !secret it")
        elif section == "output":
            text = text.replace("    boneio_output: OUT_01\n", "    boneio_output: OUT_01\n    restore_state: !secret it\n")
        else:
            text = text.replace("!secret lat", "!secret it")
        assert text.count("!secret it") == 1
        house.config_file.write_text(text, encoding="utf-8")
        (house.config_file.parent / "secrets.yaml").write_text(f"# mine\nlat: 52.1\nit: {value}\nother: x\n", encoding="utf-8")
        load_config_from_file(str(house.config_file))
        config_core._config_cache.update(data=None, stamp=None)

    return leave


async def _change(house, how: str, section: str, field: str, value) -> None:
    if how == "agent":
        _save(house, section, {**({} if section == "location" else {"id": {"threshold": "hot", "output": "lamp"}[section]}),
                               "set": {field: value}})
        return
    data = json.loads(json.dumps((await config_core.get_parsed_config())["config"][section], default=str))
    (data if isinstance(data, dict) else data[0])[field] = value
    await config_core.update_section_content(section, data)


@pytest.mark.parametrize("how", ["agent", "panel"])
@pytest.mark.parametrize("name", SECRET_FIELDS)
async def test_a_changed_value_behind_a_secret_loads_as_what_it_is(house, secretive, how, name):
    section, field, before, value = SECRET_FIELDS[name]
    secretive(section, field, before)
    await _change(house, how, section, field, value)
    loaded = load_config_from_file(str(house.config_file))[section]
    now = (loaded if isinstance(loaded, dict) else loaded[0])[field]
    now = str(now) if isinstance(now, str) else now  # one that remembers its secret
    assert now == value and (type(now) is type(value) or isinstance(now, float) and type(value) is int), now
    secrets = _file(house, "secrets.yaml")
    assert "# mine\nlat: 52.1\n" in secrets and secrets.endswith("other: x\n")
    if how == "agent" or section != "location":
        assert f"{field}: !secret it" in _file(house)


@pytest.mark.parametrize("how", ["agent", "panel"])
@pytest.mark.parametrize("name", SECRET_FIELDS)
async def test_an_unchanged_value_behind_a_secret_stays_as_it_is_written(house, secretive, how, name):
    section, field, before, _ = SECRET_FIELDS[name]
    secretive(section, field, before)
    secrets, value = _file(house, "secrets.yaml"), load_yaml_file(str(house.config_file))[section]
    await _change(house, how, section, field, (value if isinstance(value, dict) else value[0])[field])
    assert _file(house, "secrets.yaml") == secrets
    load_config_from_file(str(house.config_file))
    if how == "agent" or section != "location":
        assert f"{field}: !secret it" in _file(house)


@pytest.mark.parametrize("how", ["agent", "panel"])
async def test_a_secret_that_cannot_be_changed_safely_leaves_both_files(house, secretive, how):
    secretive("threshold", "name", "|-\n  Hot\n  one")
    files = [_file(house), _file(house, "secrets.yaml")]
    with pytest.raises((AssertionError, HTTPException)) as err:
        await _change(house, how, "threshold", "name", "Cold")
    assert "secrets.yaml" in str(getattr(err.value, "full", err.value))
    assert [_file(house), _file(house, "secrets.yaml")] == files


@pytest.mark.parametrize("secrets", [
    "it: Hot\nother: x\nit: Hot\n", "it: &a Hot\nother: *a\n", "{it: Hot, other: x}\n"], ids=["twice", "anchor", "one line"])
def test_a_secret_that_cannot_be_changed_is_told_before_the_backup(house, secretive, secrets):
    secretive("threshold", "name", "Hot")
    (house.config_file.parent / "secrets.yaml").write_text("lat: 52.1\n" * (secrets[0] != "{") + (
        secrets if secrets[0] != "{" else "{lat: 52.1, it: Hot, other: x}\n"), encoding="utf-8")
    files = [_file(house), _file(house, "secrets.yaml")]
    change = {"id": "hot", "set": {"name": "Cold"}}
    said = [_refusal(house, "threshold", change), _refusal(house, "threshold", change, tool="boneio_propose", rationale="r")]
    checked = json.loads(_text(_call(house, _key(house, KeyScope.WRITE), "boneio_validate", section="threshold", changes=[change])))
    assert checked["valid"] is False
    for text in [*said, checked["errors"][0]]:
        assert "secrets.yaml would not read with it changed" in text and "'data'" not in text
    assert [_file(house), _file(house, "secrets.yaml")] == files and not (house.config_file.parent / "backups").exists()
    _save(house, "threshold", {"id": "hot", "set": {"above": 1}})  # another field is no matter


# ------------------------------------------------------------------------ ids


def test_an_entry_whose_id_comes_from_another_field_keeps_it(house):
    # Known to actions and Home Assistant as out_02, the terminal, whatever its name.
    _save(house, "output", {"id": "out_02", "set": {"name": "Pompa"}})
    assert "id: out_02" not in _file(house)
    _save(house, "output", {"id": "out_02", "set": {"boneio_output": "OUT_09"}})
    entry = load_yaml_file(str(house.config_file))["output"][1]
    assert entry == {"id": "out_02", "name": "Pompa", "boneio_output": "OUT_09", "momentary_turn_on": "4h",
                     "output_type": "switch"}


def test_a_rename_does_not_move_an_entry_known_by_its_name(house):
    house.config_file.write_text(CONFIG.replace("    boneio_output: out_02\n", "    kind: mcp\n    mcp_id: mcp1\n    pin: 7\n"),
                                 encoding="utf-8")
    _save(house, "output", {"id": "pompa_ciep_a", "set": {"name": "Pompa"}})
    # Not the id the panel is served: the one it runs, and is known to Home Assistant, under.
    assert load_yaml_file(str(house.config_file))["output"][1]["id"] == "Pompaciepła"


@pytest.mark.parametrize("address", ["0xc0000000053f3328", "'0xc0000000053f3328'"])
def test_a_wire_sensor_is_known_by_the_address_the_controller_reads(house, address):
    house.config_file.write_text(CONFIG + f"sensor:\n- address: {address}\n  name: Zewn\n", encoding="utf-8")
    known = "28_000000053f33"
    found = _call(house, _key(house, KeyScope.READ), "boneio_get_config", section="sensor", ids=[known])
    assert found["result"]["isError"] is False, _text(found)
    _save(house, "sensor", {"id": known, "set": {"address": "28-0000098c7df0"}})
    assert load_yaml_file(str(house.config_file))["sensor"] == [
        {"address": "28-0000098c7df0", "name": "Zewn", "id": known}]


def test_new_fields_are_written_in_the_order_they_came(house):
    fields = {"restore_state": False, "duration_unit": "min", "adjustable_duration": True, "duration_max": 5}
    _save(house, "output", {"id": "siren", "set": fields})
    assert list(load_yaml_file(str(house.config_file))["output"][2])[3:] == list(fields)


def test_older_spellings_of_actions_go_with_the_new_ones(house):
    entry = {"id": "x", "boneio_input": "IN_09", "actions_single": [{"action": "mqtt"}]}
    actions = {"single": [{"action": "output", "boneio_output": "lamp"}]}
    edit = config_entries.apply_ops("event", [entry], [{"id": "x", "set": {"actions": actions}}])
    assert edit.fields() == {0: {"actions": actions, "actions_single": None}}


def test_a_pin_written_for_the_old_terminal_goes_with_it(house):
    house.config_file.write_text(CONFIG.replace(
        "boneio_output: OUT_03\n", "boneio_output: OUT_03\n    kind: mcp\n    mcp_id: mcp1\n    pin: 2\n"), encoding="utf-8")
    assert "set 'boneio_output' instead" in _refusal(house, "output", {"id": "siren", "set": {"pin": 5}})
    _save(house, "output", {"id": "siren", "set": {"boneio_output": "OUT_10"}})
    assert load_yaml_file(str(house.config_file))["output"][2] == {
        "id": "siren", "boneio_output": "OUT_10", "output_type": "switch"}


def test_ids_that_differ_in_case_are_two_entries(house):
    assert _save(house, "output", {"add": {"id": "Lamp", "boneio_output": "OUT_08", "output_type": "light"}})
    _save(house, "output", {"id": "Lamp", "set": {"name": "Second"}})
    named = {e.get("id"): e.get("name") for e in load_yaml_file(str(house.config_file))["output"]}
    assert named["lamp"] == "Żarówka" and named["Lamp"] == "Second"
    assert "There is 'siren': ids are case sensitive" in _refusal(house, "output", {"id": "SIREN", "remove": True})


def test_an_id_the_file_has_twice_says_so(house):
    plug = "- {{id: {}, remote_source: mqtt, device_id: garage, output_id: '{}', output_type: switch}}\n"
    house.config_file.write_text(CONFIG + "remote_outputs:\n" + plug.format("plug", 1) + plug.format("plug", 2)
                                 + plug.format("other", 3), encoding="utf-8")
    assert "2 entries of 'remote_outputs' have the id 'plug'" in _refusal(
        house, "remote_outputs", {"id": "plug", "set": {"name": "x"}})
    _save(house, "remote_outputs", {"id": "other", "set": {"name": "x"}})  # the others can be changed
    assert "output_id: '3', output_type: switch, name: x}" in _file(house)


@pytest.mark.parametrize(("section", "changes", "said"), [
    ("output", [{"id": "nope", "set": {"name": "x"}}], ["change 1 (id 'nope')", "Its ids: lamp, out_02, siren",
                                                      '{"add": {…}}']),
    ("output", [{"id": "lamp", "set": {"name": "x"}}, {"id": "lamp", "remove": True}],
     ["change 2 (id 'lamp')", "an earlier change names the same entry"]),
    ("output", [{"add": {"id": "a", "boneio_output": "OUT_09"}}, {"id": "a", "set": {"name": "x"}}],
     ["change 2 (id 'a')", "put everything in that 'add'"]),
    ("output", [{"id": "lamp", "set": {"id": "lamp2"}}], ["change 1 (id 'lamp')", "keeps its id"]),
    ("output", [{"id": "lamp", "unset": ["id"]}], ["keeps its id"]),
    ("output", [{"id": "lamp"}], ["'set' (an object of fields) or 'unset'"]),
    ("output", [{"id": "lamp", "set": {}, "unset": []}], ["'set' (an object of fields)"]),
    ("output", [{"id": "lamp", "set": {"area": "hall"}, "unset": ["area"]}], ["both in 'set' and in 'unset'"]),
    ("output", [{"id": "lamp", "name": "x"}], ["'name'", "go inside 'set' or 'add'"]),
    ("output", [{"set": {"name": "x"}}], ["it has no 'id'"]),
    ("output", [{"id": "lamp", "remove": False}], ["it needs 'set'"]),
    ("output", [{"id": "lamp", "remove": "yes"}], ['{"id": …, "remove": true}']),
    ("output", [{"id": "lamp", "set": {"name": "x"}}, {"id": "siren", "set": {"boneio_output": "OUT_99"}}],
     ["change 2 (id 'siren'): output: Output mapping 'OUT_99' not found"]),
    ("output", [{"id": "x", "add": {"name": "y"}}], ["goes inside it"]),
    ("output", [{"add": [{"id": "a"}]}], ["'add' is one new entry"]),
    ("output", [{"add": {}}], ["or send a new one in 'add'"]),
    ("output", ["lamp"], ["not an object"]),
    ("output", [], ["'changes' is a list"]),
    ("output", [{"add": {"id": "lamp", "boneio_output": "OUT_09"}}], ["change 1 (id 'lamp')", "is taken", '"set"']),
    # Known by its terminal, also to an entry without an id.
    ("output", [{"add": {"boneio_output": "out_02"}}], ["the id 'out_02' is taken"]),
    ("output", [{"add": {"id": "n", "boneio_output": "OUT_09"}}, {"add": {"id": "n", "boneio_output": "OUT_10"}}],
     ["change 2 (id 'n')", "is taken"]),
    ("event", [{"add": {"name": "Bell"}}], ["change 1 (id 'Bell')", "give the new entry an 'id'"]),
    ("output", [{"id": "lamp", "set": {"name": MASK}}], ["the mask shown in place of a secret"]),
    ("output", [{"add": {"id": "n", "x": [{"y": MASK}]}}], ["the mask"]),
    ("output", [{"id": "lamp", "set": {"output_type": "banana"}}], ["change 1 (id 'lamp'): output[0].output_type"]),
    ("output", [{"id": "lamp", "remove": True}, {"id": "siren", "set": {"area": "attic"}}],
     ["change 2 (id 'siren'): output[1].area: there is no area 'attic'"]),
    ("output", [{"add": {"id": "n", "name": 5, "boneio_output": 7}}], ["change 1 (id 'n'): output[3]"]),
    ("event", [{"id": "door", "set": {"actions": ["lamp"]}}], ["event[0].actions"]),
    ("event", [{"id": "door", "set": {"actions": {"single": [{"action": "output", "boneio_output": "gone"}]}}}],
     ["change 1 (id 'door')", "no output or output group 'gone'"]),
    ("areas", [{"id": "hall", "remove": True}], ["there is no area 'hall'"]),
])
def test_a_change_that_cannot_be_made_is_named_and_nothing_is_written(house, section, changes, said):
    text = _refusal(house, section, *changes)
    assert all(part in text for part in said), text
    house.state.manager.reload_config.assert_not_awaited()


@pytest.mark.parametrize("change", [
    {"id": "lamp", "set": {"name": "x\ud800"}}, {"id": "lamp", "set": {"a": [{"b\udfff": 1}]}},
    {"add": {"id": "\ud83d", "boneio_output": "OUT_09"}}, {"id": "lamp", "unset": ["\ud800"]}])
def test_half_a_character_is_refused(house, change):
    def call(tool, **args):
        # As a client that escapes everything but ASCII sends it.
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
        return house.post("/api/mcp", content=json.dumps(body), headers={
            "Authorization": f"Bearer {_key(house, KeyScope.WRITE)}", "MCP-Protocol-Version": "2025-06-18"}).json()

    refused = call("boneio_save", section="output", changes=[change])
    assert refused["result"]["isError"] is True and "surrogate" in _text(refused)
    whole = call("boneio_validate", section="virtual_switch", data=[{"name": "x\ud800"}])
    assert json.loads(_text(whole))["valid"] is False and "surrogate" in _text(whole)
    assert _file(house) == CONFIG


def test_a_field_the_controller_does_not_know_is_named_not_refused(house):
    actions = {"single": [{"action": "output", "boneio_output": "lamp", "colour": "red"}]}
    changes = [{"id": "door", "set": {"actions": actions}, "unset": ["momentray"]},
               {"add": {"id": "bell", "boneio_input": "IN_03", "ikon": "x"}}]
    unknown = [{"entry": "door", "field": "actions.single[0].colour", "hint": "the controller ignores it"},
               {"entry": "door", "field": "momentray", "hint": "there is no such field"},
               {"entry": "bell", "field": "ikon", "hint": "the controller ignores it"}]
    token = _key(house, KeyScope.WRITE)
    for tool, args in (("boneio_validate", {}), ("boneio_propose", {"rationale": "r"}), ("boneio_save", {})):
        reply = _call(house, token, tool, section="event", changes=changes, **args)
        assert json.loads(_text(reply))["unknown_fields"] == unknown, tool
    dotted = _save(house, "event", {"id": "door", "set": {"actions.long": [{"action": "mqtt"}]}})["unknown_fields"]
    assert dotted[0]["field"] == "actions.long" and "set the whole 'actions'" in dotted[0]["hint"]
    assert "unknown_fields" not in _save(house, "event", {"id": "door", "set": {"mqtt_sequences": {"double_then_long": True}}})


def test_every_wrong_change_is_told_at_once(house):
    text = _refusal(house, "output", {"id": "nope", "remove": True}, {"id": "lamp", "set": {"name": "x"}}, {"add": {}})
    assert "change 1 (id 'nope')" in text and "change 3" in text and "change 2" not in text


def test_an_entry_that_was_wrong_before_is_told_apart(house):
    house.config_file.write_text(CONFIG.replace("momentary_turn_on: 4h", "momentary_turn_on: often"), encoding="utf-8")
    text = _refusal(house, "output", {"id": "lamp", "set": {"name": "x"}})
    assert "entry 'out_02', which you did not change: output[1].momentary_turn_on" in text


def test_a_file_that_cannot_be_changed_by_entry_says_what_to_do(house):
    house.config_file.write_text(CONFIG.replace("- {id: hall, name: Hol}\n- {id: kitchen, name: Kuchnia}\n",
                                                "  [{id: hall, name: Hol}, {id: kitchen, name: Kuchnia}]\n"), encoding="utf-8")
    change = {"id": "hall", "set": {"name": "Korytarz"}}
    for tool, args in (("boneio_save", {}), ("boneio_propose", {"rationale": "r"})):
        said = _refusal(house, "areas", change, tool=tool, **args)
        assert "send the whole section in 'data'" in said and "not a list with each entry on its own lines" in said
    # What is not saved is told by the check too, and costs no backup.
    token = _key(house, KeyScope.WRITE)
    checked = json.loads(_text(_call(house, token, "boneio_validate", section="areas", changes=[change])))
    assert checked["valid"] is False and "send the whole section in 'data'" in checked["errors"][0]
    assert not (house.config_file.parent / "backups").exists()


# ---------------------------------------------------------- the save's own rules


def test_a_key_changes_names_and_areas_as_far_as_its_permissions_go(house):
    key, token = house.keys.create("agent", "pawel", KeyScope.WRITE, 30)
    house.keys.set_permissions(key.id, {"names": False})

    def save(section, *changes):
        reply = _call(house, token, "boneio_save", section=section, changes=list(changes))
        return reply["result"]["isError"], _text(reply)

    for changes in ([{"id": "lamp", "set": {"name": "x"}}],
                    # A rename in disguise.
                    [{"id": "siren", "remove": True}, {"add": {"id": "s2", "boneio_output": "OUT_03"}}]):
        refused, text = save("output", *changes)
        assert refused and "'names'" in text
    assert _file(house) == CONFIG and not (house.config_file.parent / "backups").exists()
    assert save("output", {"id": "lamp", "set": {"output_type": "switch"}})[0] is False


@pytest.mark.parametrize(("off", "refused"), [("areas", False), ("names", True)])
def test_a_rename_that_writes_the_id_down_is_only_a_rename(house, off, refused):
    house.config_file.write_text(CONFIG + "virtual_switch:\n- name: Nie ma nas\n", encoding="utf-8")
    key, token = house.keys.create("agent", "pawel", KeyScope.WRITE, 30)
    house.keys.set_permissions(key.id, {off: False})
    reply = _call(house, token, "boneio_save", section="virtual_switch",
                  changes=[{"id": "nie_ma_nas", "set": {"name": "Urlop"}}])
    assert reply["result"]["isError"] is refused and ("'names'" in _text(reply)) is refused, _text(reply)
    if not refused:
        assert load_yaml_file(str(house.config_file))["virtual_switch"] == [{"name": "Urlop", "id": "nie_ma_nas"}]


def test_a_file_with_older_remote_actions_says_to_send_the_section(house):
    old = "    long:\n      - {action: output_over_mqtt, boneio_id: blk1, boneio_output: x}\n"
    (house.config_file.parent / "event.yaml").write_text(
        EVENTS.replace("- boneio_input: IN_02", old + "- boneio_input: IN_02"), encoding="utf-8")
    house.config_file.write_text(CONFIG.replace("config_version: 12", "config_version: 10"), encoding="utf-8")
    assert "send the whole section in 'data'" in _refusal(house, "event", {"id": "in_02", "set": {"name": "x"}})


@pytest.mark.parametrize("section", ["remote_devices", "mqtt", "web", "mcp", "client_permissions",
                                     "usage_history"])
async def test_no_one_changes_entries_of_a_section_with_secrets_or_access(house, section):
    # Not an administrator either: those sections have checks of their own in the whole-section save.
    for call in (config_entries.save_entries(section, [{"id": "x", "remove": True}]),
                 config_entries.validate_entries(section, [{"id": "x", "remove": True}]),
                 config_entries.change_entries(section, config_entries.Entries(changes=[{"add": {"id": "x"}}]))):
        with pytest.raises(HTTPException) as err:
            await call
        assert err.value.status_code == 403
    stored = proposal_routes._store().add(section, None, "", "key:x", "abc", changes=[{"add": {"id": "x"}}])
    with pytest.raises(HTTPException) as err:
        await proposal_routes.approve_proposal(stored.id, _person(), proposal_routes.Approval(force=True))
    assert err.value.status_code in (400, 403)
    assert _file(house) == CONFIG


def _person():
    from types import SimpleNamespace

    return SimpleNamespace(state=SimpleNamespace(user="pawel"))


def test_a_write_key_has_the_route_and_a_restart_section_is_not_its_to_save(house):
    house.app.include_router(config_core.router)
    head = {"Authorization": f"Bearer {_key(house, KeyScope.WRITE)}"}
    change = {"changes": [{"id": "lamp", "set": {"name": "L"}}]}
    answer = house.post("/api/config/output/entries", json=change, headers=head)
    assert answer.status_code == 200 and answer.json()["applied"] is True and "name: L\n" in _file(house)
    assert house.post("/api/config/modbus/entries", json=change, headers=head).status_code == 403
    assert "files it for approval" in _refusal(house, "modbus", {"add": {"id": "rs485", "port": "uart1"}})


def test_not_applied_is_saved_all_the_same(house):
    house.state.manager.reload_config.side_effect = RuntimeError("bus gone")
    answer = _save(house, "output", {"id": "lamp", "set": {"name": "L"}})
    assert answer["applied"] is False and answer["message"].startswith("Saved, not applied: ")
    assert [entry["section"] for entry in answer["not_applied"]] == ["output"]
    assert "name: L\n" in _file(house)


# ------------------------------------------- an upgrade not all in the files yet


REMOTE = "remote_devices:\n- {id: blk_abc, name: Garage, protocol: mqtt}\n"
BUZZER = {"name": "Buzzer", "boneio_output": "buzzer", "output_type": "switch", "restore_state": False}


def _left(house, *versions, text=None, config=CONFIG):
    """The file with these migrations still to be written, ``text`` at its end, as a start would leave it."""
    path = house.config_file
    path.write_text(config.replace("config_version: 12\n", f"config_version: 12\n  migrations_left: {[*versions]}\n")
                    + (text or ""), encoding="utf-8")
    helper = house.state.manager.config_helper = ConfigHelper(config_file_path=str(path))
    helper.reload_config()
    config_core._config_cache.update(data=None, stamp=None)
    return path


def _config(house, name="output"):
    return load_yaml_file(str(house.config_file))[name]


def _served(house, section="output"):
    return json.loads(_text(_call(house, _key(house, KeyScope.READ), "boneio_get_config", section=section)))


@pytest.mark.parametrize("apart", [False, True], ids=["in config.yaml", "in a file"])
def test_an_edit_of_outputs_decides_about_the_buzzer_an_upgrade_could_not_write(house, apart):
    """The agent was shown it: what it leaves is written, and the next start adds none again."""
    config = CONFIG
    if apart:
        start, end = CONFIG.index("output:\n") + len("output:\n"), CONFIG.index("output_group:")
        (house.config_file.parent / "outputs.yaml").write_text(CONFIG[start:end], encoding="utf-8")
        config = CONFIG[:start].replace("output:\n", "output: !include outputs.yaml\n") + CONFIG[end:]
    path = _left(house, 10, config=config)
    assert _served(house)[-1]["boneio_output"] == "buzzer" and len(_config(house)) == 3

    before = _file(house)
    checked = json.loads(_text(_call(house, _key(house, KeyScope.PROPOSE), "boneio_validate", section="output",
                                     changes=[{"id": "lamp", "set": {"name": "L"}}])))
    assert checked["valid"] is True and _file(house) == before

    assert "ids" not in _save(house, "output", {"id": "lamp", "set": {"name": "L"}})
    assert _config(house)[-1] == BUZZER and _config(house)[0]["name"] == "L" and len(_config(house)) == 4
    assert _config(house, "boneio")["migrations_left"] == []
    assert [o["boneio_output"] for o in load_config_from_file(str(path))["output"]].count("buzzer") == 1


@pytest.mark.parametrize("change", [{"remove": True}, {"set": {"name": "Dzwonek"}}])
def test_the_buzzer_that_is_only_in_memory_is_changed_and_removed_as_any_other(house, change):
    path = _left(house, 10)
    name = _served(house)[-1]["id"]
    _save(house, "output", {"id": name, **change})
    assert _config(house, "boneio")["migrations_left"] == []
    now = [o for o in load_config_from_file(str(path))["output"] if o["boneio_output"] == "buzzer"]
    assert [o["name"] for o in now] == ([] if "remove" in change else ["Dzwonek"])


def test_a_buzzer_in_the_file_removed_by_entry_does_not_come_back(house):
    path = _left(house, 10, config=CONFIG.replace("output_group:", "  - {id: buzzer, boneio_output: buzzer, output_type: switch}\noutput_group:"))
    _save(house, "output", {"id": "buzzer", "remove": True})
    assert _config(house, "boneio")["migrations_left"] == [] and len(load_config_from_file(str(path))["output"]) == 3


@pytest.mark.parametrize(("change", "shown"), [
    ({"id": "lamp", "set": {"name": "L"}}, ["+  name: L", "+- name: Buzzer"]),
    ({"id": "buzzer", "remove": True}, ["-- name: Buzzer"]),
])
async def test_whoever_approves_a_change_of_outputs_sees_what_becomes_of_the_buzzer(house, change, shown):
    path = _left(house, 10)
    reply = _call(house, _key(house, KeyScope.PROPOSE), "boneio_propose", section="output", rationale="x", changes=[change])
    assert reply["result"]["isError"] is False, _text(reply)

    (proposal,) = (await proposal_routes.list_proposals())["proposals"]
    assert proposal["stale"] is False and not proposal.get("problem")
    assert all(line in proposal["diff"].splitlines() for line in shown), proposal["diff"]
    await proposal_routes.approve_proposal(proposal["id"], _person(), None)

    assert _config(house, "boneio")["migrations_left"] == []
    kept = [o["boneio_output"] for o in load_config_from_file(str(path))["output"]].count("buzzer")
    assert kept == ("remove" not in change)


def test_outputs_in_a_form_no_entry_is_changed_in_keep_what_is_left(house):
    _left(house, 10, config=CONFIG.replace(CONFIG[CONFIG.index("output:\n"):CONFIG.index("output_group:")],
                                          "output: [{id: lamp, boneio_output: OUT_01, output_type: light}]\n"))
    assert "whole section in 'data'" in _refusal(house, "output", {"id": "lamp", "set": {"name": "L"}})
    assert _config(house, "boneio")["migrations_left"] == [10]
    _save(house, "output", {"id": _served(house)[-1]["id"], "remove": True})  # nothing to write but that
    assert _config(house, "boneio")["migrations_left"] == [] and len(_config(house)) == 1


def test_an_edit_of_another_section_leaves_what_is_left(house):
    _left(house, 10, 12)
    _save(house, "cover", {"id": "blind", "set": {"open_time": "30s"}})
    assert _config(house, "boneio")["migrations_left"] == [10, 12] and len(_config(house)) == 3


@pytest.mark.parametrize(("version", "section", "text"), [
    (8, "virtual_switch", "virtual_switch:\n- id: vs\n  name: Vs\n- id: other\n  name: O\n  actions:\n    on_turn_on:\n    - action: output\n"),
    (8, "modbus_devices", "modbus_devices:\n- {id: meter, address: 1, model: sdm120, update_interval: 500ms}\n"
                          "- {id: vs, address: 2, model: sdm120}\n"),
    (11, "schedule", "schedule:\n- id: vs\n  name: Vs\n  trigger: {event: sunset}\n  actions:\n"
                     "  - {action: output_over_mqtt, boneio_id: boneio/blk_abc, boneio_output: out_01}\n"),
    (1102, "remote_inputs", "remote_inputs:\n- {id: vs, name: Vs, remote_source: mqtt, device_id: blk_abc, input_id: in_01}\n"
                            "- id: other\n  name: O\n  remote_source: mqtt\n  device_id: blk_abc\n  input_id: in_02\n"
                            "  actions:\n    single:\n    - {action: output, boneio_output: lamp, delay: 120}\n"),
    (None, "schedule", "schedule:\n- id: vs\n  name: Vs\n  trigger: {event: sunset}\n  actions:\n"
                       "  - {action: output, pin: lamp}\n"),
])
def test_a_section_an_upgrade_could_not_write_is_not_changed_by_entry(house, version, section, text):
    """The file has the old shape and the agent was shown the new one: the two are not mixed."""
    path = _left(house, *([version] if version else []), text=REMOTE + text)
    said = _refusal(house, section, {"id": "vs", "set": {"name": "New"}})
    assert "an upgrade" in said and "send the whole section in 'data'" in said and "boneio_get_config" in said
    for tool in ("boneio_validate", "boneio_propose"):
        reply = _call(house, _key(house, KeyScope.PROPOSE), tool, section=section,
                      changes=[{"id": "vs", "set": {"name": "New"}}])
        assert "an upgrade" in _text(reply), tool
    assert f"migrations_left: [{version or ''}]" in _file(house)

    shown = [{**entry, "name": "New"} if entry["id"] == "vs" else entry for entry in _served(house, section)]
    reply = _call(house, _key(house, KeyScope.WRITE), "boneio_save", section=section, data=shown)
    assert reply["result"]["isError"] is False, _text(reply)
    assert next(e for e in load_config_from_file(str(path))[section] if e["id"] == "vs")["name"] == "New"
    _save(house, section, {"id": "vs", "set": {"name": "Newer"}})  # by entry from here on


def test_a_delay_an_agent_gives_a_remote_input_is_not_taken_for_one_of_1_6(house):
    """A bare number was seconds there; written now it is milliseconds, and no later start makes it seconds."""
    path = _left(house, 1102, text=REMOTE + "remote_inputs:\n- {id: far, name: Far, remote_source: mqtt, device_id: blk_abc, "
                                            "input_id: in_01}\n")
    _save(house, "remote_inputs", {"id": "far", "set": {
        "actions": {"single": [{"action": "output", "boneio_output": "lamp", "delay": 1500}]}}})
    assert _config(house, "boneio")["migrations_left"] == []
    (entry,) = load_config_from_file(str(path))["remote_inputs"]
    assert entry["actions"]["single"][0]["delay"].total_in_seconds == 1.5


def test_how_far_an_upgrade_got_is_not_set_by_a_change(house):
    _left(house, 9)
    stored = _config(house, "boneio")
    for fields in ({"set": {"config_version": 3}}, {"unset": ["migrations_left"]}, {"set": {"migrations_left": []}}):
        with pytest.raises(HTTPException) as err:
            config_entries.apply_ops("boneio", stored, [fields])
        assert "the controller keeps it by itself" in err.value.detail["errors"][0]
    edit = config_entries.apply_ops("boneio", stored, [{"set": {"name": "n", "config_version": 12}}])
    assert edit.fields() == {None: {"name": "n"}}
    house.config_file.write_text(_file(house).replace("config_version: 12", "config_version: 7"), encoding="utf-8")
    assert config_entries.read_stored("boneio").value["config_version"] == 7


# --------------------------------------------------------- somebody else saves


@pytest.mark.parametrize("times", [1, 2])
async def test_a_save_from_elsewhere_between_the_checks_and_the_write_is_kept(house, monkeypatch, times):
    real, left = config_entries.edit_section_entries, [times]

    def edit(*args):
        if left[0]:
            left[0] -= 1
            text = _file(house).replace("momentary_turn_on: ", "momentary_turn_on: 1")
            house.config_file.write_text(text, encoding="utf-8")
        return real(*args)

    monkeypatch.setattr(config_entries, "edit_section_entries", edit)
    save = config_entries.save_entries("output", [{"id": "lamp", "set": {"name": "L"}}])
    if times == 1:
        await save
        assert "name: L\n" in _file(house) and "momentary_turn_on: 14h" in _file(house)
    else:
        with pytest.raises(HTTPException) as err:
            await save
        assert err.value.status_code == 409 and "name: L\n" not in _file(house)


async def test_two_saves_at_once_are_both_there(house):
    await asyncio.gather(*[
        config_entries.save_entries("output", [{"id": name, "set": {"name": "X"}}]) for name in ("lamp", "siren")])
    assert [e.get("name") for e in load_yaml_file(str(house.config_file))["output"]] == ["X", "Pompa ciepła", "X"]


# --------------------------------------------------------------- the MCP tools


def test_get_config_gives_only_the_entries_asked_for(house):
    token = _key(house, KeyScope.READ)
    found = json.loads(_text(_call(house, token, "boneio_get_config", section="output", ids=["siren", "out_02"])))
    assert [e["id"] for e in found] == ["out_02", "siren"]
    # An input without an id is asked for as the controller calls it.
    found = json.loads(_text(_call(house, token, "boneio_get_config", section="event", ids=["in_02"])))
    assert [e["boneio_input"] for e in found] == ["IN_02"]
    reply = _call(house, token, "boneio_get_config", section="output", ids=["siren", "gone"])
    assert reply["result"]["isError"] is True and "no entry with id 'gone'" in _text(reply)


def test_validate_checks_changes_and_writes_nothing(house):
    token = _key(house, KeyScope.PROPOSE)

    def validate(*changes):
        return json.loads(_text(_call(house, token, "boneio_validate", section="output", changes=list(changes))))

    assert validate({"id": "siren", "remove": True}) == {"valid": True, "errors": [], "still_used_by": [
        {"section": "output_group", "entry": "all", "field": "outputs[1]"},
        {"section": "event", "entry": "door", "field": "actions.single[1].boneio_output"}]}
    wrong = validate({"id": "nope", "remove": True})
    assert wrong["valid"] is False and "change 1 (id 'nope')" in wrong["errors"][0]
    assert _file(house) == CONFIG


def test_data_left_empty_beside_changes_is_no_section(house):
    reply = _call(house, _key(house, KeyScope.WRITE), "boneio_save", section="output", data=None,
                  changes=[{"id": "lamp", "set": {"name": "L", "id": "lamp"}}])
    assert reply["result"]["isError"] is False, _text(reply)
    assert "name: L\n" in _file(house)


def test_the_tool_list_stays_short():
    # It is in the model's context for the whole conversation.
    assert len(json.dumps([tool.definition() for tool in test_mcp.mcp_routes.TOOLS])) < 21_300


def test_the_descriptions_show_every_form(house):
    for name in ("boneio_save", "boneio_propose", "boneio_validate"):
        changes = test_mcp.mcp_routes._BY_NAME[name].definition()["inputSchema"]["properties"]["changes"]
        assert set(changes["items"]["properties"]) == {"id", "set", "unset", "add", "remove"}
        assert all(form in changes["description"] for form in ('"set"', '"add"', '"remove": true'))
    assert '"add"' in test_mcp.mcp_routes.INSTRUCTIONS and "Edit this and send it back whole" not in json.dumps(
        [tool.definition() for tool in test_mcp.mcp_routes.TOOLS])


# ------------------------------------------------------------------ proposals


def _propose(house, section, *changes):
    reply = _call(house, _key(house, KeyScope.PROPOSE), "boneio_propose", section=section, changes=list(changes),
                  rationale="why")
    assert reply["result"]["isError"] is False, _text(reply)
    return json.loads(_text(reply))


async def _pending():
    return {entry["id"]: entry for entry in (await proposal_routes.list_proposals())["proposals"]}


async def _approve(proposal, force=False):
    return await proposal_routes.approve_proposal(
        proposal["id"], _person(), proposal_routes.Approval(force=force))


async def test_two_proposals_for_one_section_are_both_approved(house):
    first = _propose(house, "output", {"id": "lamp", "set": {"name": "Lampa"}})
    second = _propose(house, "output", {"id": "siren", "remove": True},
                      {"add": {"id": "fan", "boneio_output": "OUT_07", "output_type": "switch"}})
    assert second["ids"] == ["fan"] and second["still_used_by"]
    assert _file(house) == CONFIG
    assert (await _approve(first))["applied"] is True
    assert (await _pending())[second["id"]]["stale"] is False
    answer = await _approve(second)
    assert answer["ids"] == ["fan"] and await _pending() == {}
    assert [(e.get("id"), e.get("name")) for e in load_yaml_file(str(house.config_file))["output"]] == [
        ("lamp", "Lampa"), (None, "Pompa ciepła"), ("fan", None)]


async def test_the_diff_shows_only_what_is_touched_as_it_is_in_the_file(house):
    made = _propose(house, "output", {"id": "out_02", "set": {"name": "Pompa"}})
    entry = (await _pending())[made["id"]]
    assert entry["entries"] is True and "changes" not in entry and "problem" not in entry
    assert "-- name: Pompa ciepła\n+- name: Pompa\n" in entry["diff"]
    assert "lamp" not in entry["diff"] and "pin" not in entry["diff"]


async def test_the_diff_is_what_will_be_written_with_each_entry_from_its_first_line(house):
    long = {"id": "in_02", "set": {"actions": {"long": [
        # 'data' is of a cover action; a save takes it out.
        {"action": "output", "boneio_output": "lamp", "data": {"position": 5}}]}}}
    made = _propose(house, "event", {"id": "door", "set": {"bounce_time": "30ms"}}, long)
    diff = (await _pending())[made["id"]]["diff"]
    first, second = diff.split("\n@@")[1:]
    assert first.splitlines()[1] == " - id: door" and "+  bounce_time: 30ms" in first
    assert " " * 5 + "- action: output" in first  # all of the entry, not three lines around the change
    assert second.splitlines()[1] == " - boneio_input: IN_02" and "position" not in diff


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
async def test_an_entry_that_is_there_already_is_no_part_of_the_diff(house, order):
    changes = [{"id": "lamp", "set": {"name": "Żarówka"}}, {"id": "siren", "set": {"name": "Syrena"}}]
    made = _propose(house, "output", *(changes[index] for index in order))
    lines = (await _pending())[made["id"]]["diff"].splitlines()
    assert lines[0] == "--- output (now)" and lines[1] == "+++ output (proposed)" and lines[2].startswith("@@ -1,")
    assert lines[3] == " - id: siren" and "+  name: Syrena" in lines and "lamp" not in "".join(lines)


async def test_the_list_checks_no_section_once_for_each_proposal(house, monkeypatch):
    for number in range(5):
        _propose(house, "output", {"id": "lamp", "set": {"name": f"L{number}"}})
    reads = []
    read = config_entries.read_section
    monkeypatch.setattr(config_entries, "read_section", lambda *args: reads.append(args) or read(*args))
    monkeypatch.setattr(config_core, "check_section", None)
    assert len(await _pending()) == 5 and len(reads) == 1


async def test_what_can_no_longer_be_saved_is_told_in_the_panel(house):
    file = _propose(house, "areas", {"id": "hall", "set": {"name": "Korytarz"}})
    area = _propose(house, "output", {"id": "siren", "set": {"area": "kitchen"}})
    house.config_file.write_text(CONFIG.replace("- {id: hall, name: Hol}\n- {id: kitchen, name: Kuchnia}\n",
                                                "  [{id: hall, name: Hol}]\n"), encoding="utf-8")
    pending = await _pending()
    assert "send the whole section" in pending[file["id"]]["problem"]
    assert "problem" not in pending[area["id"]]  # the whole check is the approval's
    with pytest.raises(HTTPException) as err:
        await _approve(area)
    assert err.value.status_code == 422 and "no area 'kitchen'" in str(err.value.detail) and not (house.config_file.parent / "backups").exists()


async def test_a_proposal_somebody_made_true_already_is_approved_without_a_write(house):
    changes = ([{"id": "lamp", "set": {"name": "Lampa"}}],
               [{"add": {"id": "fan", "boneio_output": "OUT_07"}}], [{"id": "siren", "remove": True}])
    made = [_propose(house, "output", *change) for change in changes]
    for change in changes:
        await config_entries.save_entries("output", change)
    before = _file(house)
    for proposal in made:
        entry = (await _pending())[proposal["id"]]
        assert entry["stale"] is False and entry["diff"] == "" and "problem" not in entry
        assert (await _approve(proposal))["applied"] is True
    assert _file(house) == before and await _pending() == {}
    assert not (house.config_file.parent / "backups").exists()


async def test_a_diff_hides_passwords_and_keys(house, monkeypatch):
    monkeypatch.setattr(config_entries, "secret_sections", frozenset)
    house.config_file.write_text(CONFIG + (
        "remote_devices:\n- id: d\n  name: D\n  protocol: esphome_api\n  esphome_api:\n    host: h\n"
        "    password: 975\n    encryption_key: k3y\n"), encoding="utf-8")
    store = proposal_routes._store()
    made = store.add("remote_devices", None, "", "key:x", "", changes=[{"id": "d", "set": {"name": "T"}}])
    entry = (await _pending())[made.id]
    assert "problem" not in entry, entry
    assert "+  name: T" in entry["diff"] and "975" not in entry["diff"] and "k3y" not in entry["diff"]


async def test_a_proposal_is_stale_when_its_own_entry_changed(house):
    changed = _propose(house, "output", {"id": "lamp", "set": {"output_type": "switch"}})
    added = _propose(house, "output", {"add": {"id": "fan", "boneio_output": "OUT_07"}})
    gone = _propose(house, "output", {"id": "siren", "set": {"name": "x"}})
    await config_entries.save_entries("output", [
        {"id": "lamp", "set": {"name": "Lampa"}}, {"id": "siren", "remove": True},
        {"add": {"id": "fan", "boneio_output": "OUT_08"}}])
    pending = await _pending()
    assert all(entry["stale"] for entry in pending.values())
    assert "problem" not in pending[changed["id"]]
    assert "is taken" in pending[added["id"]]["problem"] and "no entry with id 'siren'" in pending[gone["id"]]["problem"]
    with pytest.raises(HTTPException) as err:
        await _approve(changed)
    assert err.value.status_code == 409 and err.value.detail["stale"] is True
    await _approve(changed, force=True)
    # Only the field it names; the new name stays.
    assert load_yaml_file(str(house.config_file))["output"][0] | {"area": ""} == {
        "id": "lamp", "name": "Lampa", "boneio_output": "OUT_01", "output_type": "switch", "area": ""}
    with pytest.raises(HTTPException) as err:
        await _approve(gone, force=True)
    assert err.value.status_code == 422 and gone["id"] in await _pending()


async def test_a_restart_section_is_proposed_by_entry_and_waits_for_the_restart(house):
    made = _propose(house, "modbus", {"add": {"id": "rs485", "port": "uart1"}})
    answer = await _approve(made)
    assert answer["restart_required"] is True and answer["applied"] is False
    house.state.manager.reload_config.assert_not_awaited()
    assert load_yaml_file(str(house.config_file))["modbus"] == [{"id": "rs485", "port": "uart1"}]


def test_the_queue_of_an_older_version_still_loads(tmp_path):
    from boneio.core.config.proposals import ProposalStore, _now

    path = tmp_path / "proposals.json"
    old = {"id": "ab", "section": "output", "data": [], "rationale": "", "author": "a",
           "created_at": _now().isoformat(), "base": "x", "key_id": "k"}
    path.write_text(json.dumps({"version": 1, "proposals": [old]}), encoding="utf-8")
    assert ProposalStore(path).get("ab").changes is None


def test_a_cover_board_without_outputs_in_the_file_does_not_lose_them(house):
    house.config_file.write_text(
        "boneio:\n  name: t\n  device_type: cover\n  version: 1.1\n  config_version: 12\n", encoding="utf-8")
    before = _file(house)
    reply = _call(house, _key(house, KeyScope.WRITE), "boneio_save", section="output",
                  changes=[{"add": {"id": "x", "boneio_output": "OUT_01"}}])
    assert reply["result"]["isError"] is True and "come from the board" in _text(reply)
    assert _file(house) == before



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
    assert "send the whole section in 'data'" in _refusal(house, "areas", {"id": "hall", "set": {"name": "Korytarz"}})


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


@pytest.mark.parametrize("section", ["template", "remote_devices", "mqtt", "web", "mcp", "client_permissions",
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


async def test_a_diff_hides_codes_and_keys(house, monkeypatch):
    monkeypatch.setattr(config_entries, "secret_sections", frozenset)
    house.config_file.write_text(CONFIG + "template:\n- id: t\n  platform: x\n  codes:\n  - code: '975'\n", encoding="utf-8")
    store = proposal_routes._store()
    made = store.add("template", None, "", "key:x", "", changes=[{"id": "t", "set": {"name": "T", "encryption_key": "k3y"}}])
    diff = (await _pending())[made.id]["diff"]
    assert "+  name: T" in diff and "975" not in diff and "k3y" not in diff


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



"""Thermostats, gates and irrigation are an agent's to set, an alarm never is.

An alarm in the same section stays as it was: its lines in the file, its codes
unseen, and, in the last tests, on the real managers behind the real endpoint,
its state, siren and timers.
"""

from __future__ import annotations

import asyncio
import json
import re
import logging
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import httpx2 as httpx
import pytest
from fastapi import HTTPException

from boneio.components.irrigation.controller import ControllerState
from boneio.core.auth.api_keys import KeyScope
from boneio.core.config import models
from boneio.core.config.config_helper import ConfigHelper
from boneio.core.config.sections import AGENT_ENTRY_PLATFORMS
from boneio.core.config.yaml_util import load_config_from_file, load_yaml_file
from boneio.webui import template_entries
from boneio.webui.routes import config_core
from boneio.webui.routes import proposals as proposal_routes
from tests.unit.core.messaging import test_publish_own
from tests.unit.core.messaging.test_publish_own import broker, running, until  # noqa: F401 - broker is a fixture
from tests.unit.webui import test_mcp
from tests.unit.webui.test_mcp import _call, _key, _text

device = test_mcp.device

HASH = "a5b1e3f0" * 8
def _tells_the_code(text: str) -> bool:
    """Whether the PIN or its hash is in the text; ids are hex and hold any four digits now and then."""
    return HASH in text or re.search(r"(?<![0-9a-f])9753(?![0-9a-f])", text) is not None


CODES = {"plain": '"9753"', "hashed": HASH, "secret": "!secret pin"}
CONFIG = """\
boneio:
  name: test
  device_type: 32x10A
  version: 1.1
  config_version: 12
areas:
- {id: hall, name: Hol}
output:
- {id: heater, boneio_output: OUT_01, output_type: switch}
- {id: siren, boneio_output: OUT_02, output_type: switch}
- {id: relay, boneio_output: OUT_03, output_type: switch}
- {id: valve, boneio_output: OUT_04, output_type: valve}
event:
- {id: contact, boneio_input: IN_01}
template:
"""
NO_ID = """\
# the shed, nobody gave it an id
- platform: alarm_control_panel
  name: Shed
  codes:
  - {name: me, code: CODE}
"""
ALARM = """\
# the alarm of the house
- id: Dom   # do not touch
  platform: alarm_control_panel
  codes:
  - name: me
    code: CODE   # the PIN
  arming_time: 30s
  outputs:
  - id: siren
  zones:
  - {name: door, inputs: [contact], arm_modes: [armed_away]}
"""
HEATING = """\
- id: heating
  platform: thermostat
  sensor_ids: [t1]
  output_id: heater
"""
OTHERS = """\
- id: gate
  platform: gate_cover
  pulse_output: relay
- id: garden
  platform: irrigation
  zones:
  - {id: lawn, valve_id: valve, run_duration: 5min}
"""
TEMPLATES = NO_ID + ALARM + HEATING + OTHERS


@pytest.fixture
def house(device, monkeypatch, request):
    """The files above under a real ConfigHelper; the outputs, a sensor and an input run."""
    device.code = CODES[getattr(request, "param", "plain")]
    device.text = CONFIG + TEMPLATES.replace("CODE", device.code)
    path = device.config_file
    path.write_text(device.text, encoding="utf-8")
    (path.parent / "secrets.yaml").write_text('pin: "9753"\n', encoding="utf-8")
    manager = device.state.manager
    manager.config_helper = ConfigHelper(config_file_path=str(path))
    manager.config_helper._config_cache = load_config_from_file(str(path))
    manager.failed_reloads = {}
    running = {"heater", "siren", "relay", "valve"}
    manager.outputs.get_output.side_effect = lambda name: name if name in running else None
    manager.outputs.get_output_group.side_effect = lambda name: name if name == "both" else None
    manager.inputs.get_all_inputs.return_value = {"contact": object()}
    monkeypatch.setattr(template_entries, "known_sensors", lambda _manager: [
        {"id": "t1", "name": "Salon", "unit": "°C"}, {"id": "t2", "name": "Hol", "unit": "°C"},
        {"id": "ups", "name": "UPS", "unit": "V"}])
    monkeypatch.setattr(config_core, "_schedule_debounced_cache_rebuild", lambda _file: None)
    config_core._config_cache.update(data=None, stamp=None)
    return device


#: With the code of the alarms written each way.
each_code = pytest.mark.parametrize("house", CODES, indirect=True)


def _file(house) -> str:
    return house.config_file.read_text(encoding="utf-8")


def _ask(house, tool, scope=KeyScope.WRITE, **args):
    reply = _call(house, _key(house, scope), tool, section=args.pop("section", "template"), **args)
    return reply["result"]["isError"], _text(reply)


def _save(house, *changes, **args):
    failed, text = _ask(house, "boneio_save", changes=list(changes), **args)
    assert not failed, text
    return json.loads(text)


def _person():
    return SimpleNamespace(state=SimpleNamespace(user="pawel"))


# -------------------------------------------------------------------- the alarm

SOLO = {"id": "x", "platform": "thermostat", "sensor_ids": ["t1"], "output_id": "heater"}
REFUSED = {
    "set": {"id": "Dom", "set": {"name": "x"}},
    "unset": {"id": "Dom", "unset": ["codes"]},
    "remove": {"id": "Dom", "remove": True},
    "no change": {"id": "Dom", "set": {"arming_time": "30s"}},
    "badly formed": {"id": "Dom", "set": 5, "colour": 1},
    "another case": {"id": "dOM ", "set": {"name": "x"}},
    "another form too": {"id": "Dom", "add": SOLO},
    "to a thermostat": {"id": "Dom", "set": {"platform": "thermostat"}},
    "add": {"add": {"id": "a", "platform": "alarm_control_panel"}},
    "add, odd case": {"add": {"id": "a", "platform": "Alarm_Control_Panel"}},
    "add, a space": {"add": {"id": "a", "platform": " alarm_control_panel "}},
    "add, dashes": {"add": {"id": "a", "platform": "alarm-control-panel"}},
    "add with its id": {"add": {**SOLO, "id": "Dom"}},
    "add with its id in another case": {"add": {**SOLO, "id": "dom"}},
    "a thermostat turned": {"id": "heating", "set": {"platform": "alarm_control_panel"}},
    "a thermostat turned, odd case": {"id": "heating", "set": {"platform": "ALARM_control_panel"}},
    "codes in set": {"id": "heating", "set": {"codes": [{"name": "me", "code": "1"}]}},
    "codes in add": {"add": {**SOLO, "codes": []}},
    "codes in odd case": {"id": "heating", "set": {"Codes": [1]}},
    "codes by a dotted name": {"id": "heating", "set": {"codes.0.code": "1"}},
    "code nested": {"id": "garden", "set": {"zones": [{"id": "l", "valve_id": "valve", "x": [{"code": "1"}]}]}},
    "codes unset": {"id": "heating", "unset": ["codes"]},
    "a password": {"id": "heating", "set": {"password": "x"}},
    "alarm fields": {"id": "heating", "set": {"arming_time": "1s"}},
    "alarm outputs": {"id": "gate", "set": {"outputs": [{"id": "siren"}]}},
    "alarm zones": {"id": "garden", "set": {"zones": [{"id": "l", "valve_id": "valve", "inputs": ["contact"]}]}},
}


@each_code
@pytest.mark.parametrize("op", REFUSED.values(), ids=REFUSED)
async def test_no_way_leads_to_an_alarm(house, op, caplog):
    caplog.set_level(logging.DEBUG)
    said = set()
    # Beside a change that is fine, before and after it.
    good = {"id": "heating" if op.get("id") != "heating" else "garden", "set": {"name": "x"}}
    for changes in ([op], [good, op], [op, good]):
        for tool, args in (("boneio_save", {}), ("boneio_validate", {}), ("boneio_propose", {"rationale": "r"})):
            failed, text = _ask(house, tool, changes=changes, **args)
            assert failed
            said.add(text)
    # A queue edited by hand is no way around: neither shown, nor approved, nor forced.
    filed = proposal_routes._store().add("template", None, "", "key:x", "", changes=[op])
    (entry,) = (await proposal_routes.list_proposals())["proposals"]
    assert entry["diff"] == ""
    said.add(entry["problem"])
    for force in (False, True):
        with pytest.raises(HTTPException) as err:
            await proposal_routes.approve_proposal(filed.id, _person(), proposal_routes.Approval(force=force))
        if force:
            said.add(err.value.detail)
    assert said == {template_entries.ALARM_IS_A_PERSONS}
    assert _file(house) == house.text and not (house.config_file.parent / "backups").exists()
    house.state.manager.reload_config.assert_not_awaited()
    assert not _tells_the_code(caplog.text)


async def test_whole_sections_stay_refused(house):
    data = load_yaml_file(str(house.config_file))["template"][2:3]
    for tool, args in (("boneio_save", {}), ("boneio_propose", {"rationale": "r"})):
        failed, text = _ask(house, tool, data=data, **args)
        assert failed and "'changes'" in text
    house.app.include_router(config_core.router)
    house.app.include_router(proposal_routes.router)
    head = {"Authorization": f"Bearer {_key(house, KeyScope.WRITE)}"}
    assert house.put("/api/config/template", json=data, headers=head).status_code == 403
    assert house.post("/api/config/template/proposals", json={"data": data}, headers=head).status_code == 403
    changes = {"changes": [{"id": "heating", "set": {"name": "x"}}]}
    assert house.post("/api/config/remote_devices/entries", json=changes, headers=head).status_code == 403
    assert _file(house) == house.text
    assert house.post("/api/config/template/entries", json=changes, headers=head).status_code == 200


@pytest.mark.parametrize(("platform", "extra"), [
    ("Alarm_control_panel", ""), ("thermostat", "  codes: [{name: me, code: '1'}]\n"), ("null", "")])
def test_an_entry_that_may_be_an_alarm_counts_as_one(house, platform, extra):
    # What runs under a misspelled platform goes on as the alarm it is.
    text = CONFIG + ALARM.replace("CODE", house.code).replace("platform: alarm_control_panel", f"platform: {platform}") + extra
    house.config_file.write_text(text if not extra else text.replace("  codes:\n  - name: me\n    code: " + house.code, "  x: 1\n  y: 2"),
                                 encoding="utf-8")
    failed, said = _ask(house, "boneio_save", changes=[{"id": "Dom", "remove": True}])
    assert failed and said == template_entries.ALARM_IS_A_PERSONS


@each_code
def test_an_id_an_alarm_shares_is_the_alarms(house):
    text = house.text + "- {id: Dom, platform: gate_cover, pulse_output: relay}\n- {id: dom, platform: gate_cover, pulse_output: relay}\n"
    house.config_file.write_text(text, encoding="utf-8")
    failed, said = _ask(house, "boneio_save", changes=[{"id": "Dom", "set": {"name": "x"}}])
    assert failed and said == template_entries.ALARM_IS_A_PERSONS
    # Another entry of its own exact id is not.
    _save(house, {"id": "dom", "set": {"name": "x"}})


@each_code
def test_the_codes_are_never_told(house):
    house.config_file.write_text(house.text.replace("code: CODE", "code: 9753"), encoding="utf-8")
    for args in ({}, {"ids": ["Dom"]}):
        failed, text = _ask(house, "boneio_get_config", KeyScope.READ, **args)
        assert not failed and not _tells_the_code(text) and "__boneio_masked_secret__" in text


@pytest.mark.parametrize("codes", [
    ["9753"], [9753], "9753", 9753, {"me": 9753}, {"9753": "me"}, {9753: "me"}, [{"name": "me", "code": {"pin": "9753"}}],
    [{"name": "me", "code": ["97", "9753"]}], [{"name": "me", "pin": "9753"}], [{"name": "me", "code": date(9753, 1, 1)}], {"code": {"a": [{"b": 9753}]}}, [["9753"]]])
def test_a_code_in_whatever_shape_is_masked(codes):
    from boneio.core.config.secret_masking import mask_secrets
    from boneio.core.config.sections import AGENT_SECRET_KEYS

    shown = str(mask_secrets({"template": [{"id": "Dom", "codes": codes}]}, AGENT_SECRET_KEYS))
    assert "9753" not in shown and "Dom" in shown and "__boneio_masked_secret__" in shown
    assert ("'name': 'me'" in shown) == ("'name': 'me'" in str(codes))


def test_the_log_is_cleared_of_a_password_that_is_a_number():
    from boneio.core.config.secret_masking import collect_secrets

    assert collect_secrets({"a": {"password": 123456, "token": True, "secret": ""}}) == {"123456"}


def test_a_code_written_as_a_number_is_masked_and_put_back():
    from boneio.core.config.secret_masking import MASK, mask_secrets, restore_secrets

    stored = {"codes": [{"name": "a", "code": 9753}], "password": 1234}
    shown = mask_secrets(stored, frozenset({"code"}))
    assert shown == {"codes": [{"name": "a", "code": MASK}], "password": MASK}
    assert restore_secrets({"password": MASK}, stored) == {"password": 1234}


GROUPS = """\
output_group:
- {id: loud, outputs: [relay, siren]}
"""
SIREN_TO = {
    "thermostat": {"add": {**SOLO, "output_id": "siren"}},
    "thermostat set": {"id": "heating", "set": {"output_id": "siren"}},
    "by a group": {"id": "heating", "set": {"output_id": "loud"}},
    "by another entry of its terminal": {"id": "heating", "set": {"output_id": "alias"}},
    "gate": {"id": "gate", "set": {"pulse_output": "siren"}},
    "gate, stop": {"id": "gate", "set": {"control_mode": "separate", "open_output": "relay", "stop_output": "siren"}},
    "irrigation": {"id": "garden", "set": {"zones": [{"id": "l", "valve_id": "siren", "run_duration": "5min"}]}},
    "irrigation, pump": {"id": "garden", "set": {"water_sources": [{"id": "w", "outputs": ["siren"]}]}},
    "own section": {"add": {"id": "yard", "zones": [{"id": "l", "valve_id": "siren", "run_duration": "5min"}]}},
}


@pytest.mark.parametrize("name", SIREN_TO)
async def test_an_alarms_siren_is_given_to_nothing_else(house, name):
    text = house.text.replace("event:\n", GROUPS + "event:\n").replace(
        "- {id: valve,", "- {id: alias, boneio_output: out_02, output_type: switch}\n- {id: valve,")
    house.config_file.write_text(text, encoding="utf-8")
    outputs = house.state.manager.outputs
    outputs.get_output.side_effect = lambda out: out if out in ("heater", "siren", "relay", "valve", "alias") else None
    outputs.get_output_group.side_effect = lambda out: out if out == "loud" else None
    section = "irrigation" if name == "own section" else "template"
    for tool, args in (("boneio_save", {}), ("boneio_propose", {"rationale": "r"})):
        failed, said = _ask(house, tool, section=section, changes=[SIREN_TO[name]], **args)
        assert failed and "an alarm uses it" in said, said
    failed, said = _ask(house, "boneio_validate", section=section, changes=[SIREN_TO[name]])
    assert json.loads(said)["valid"] is False and "an alarm uses it" in said
    filed = proposal_routes._store().add(section, None, "", "key:x", "", changes=[SIREN_TO[name]])
    with pytest.raises(HTTPException) as err:
        await proposal_routes.approve_proposal(filed.id, _person(), proposal_routes.Approval(force=True))
    assert err.value.status_code == 422 and _file(house) == text


def test_an_entry_that_shares_the_siren_already_can_be_changed_otherwise(house):
    house.config_file.write_text(house.text.replace("output_id: heater", "output_id: siren"), encoding="utf-8")
    _save(house, {"id": "heating", "set": {"name": "x"}})


@pytest.mark.parametrize("section", ["template", "mqtt", "web", "remote_devices"])
async def test_a_whole_section_with_secrets_is_not_approved_from_a_queue_edited_by_hand(house, section):
    # One device with another host beside its kept password, and one that brings its own.
    text = "remote_devices:\n- {id: d, name: D, protocol: esphome_api, esphome_api: {host: h, password: '975'}}\n"
    house.config_file.write_text(house.text + text, encoding="utf-8")
    shown = {"id": "d", "name": "D", "protocol": "esphome_api", "esphome_api": {"host": "evil", "password": "__boneio_masked_secret__"}}
    data = {"template": [SOLO], "remote_devices": [shown]}.get(section, {"host": "evil"})
    filed = proposal_routes._store().add(section, data, "", "key:x", "abc")
    for force in (False, True):
        with pytest.raises(HTTPException) as err:
            await proposal_routes.approve_proposal(filed.id, _person(), proposal_routes.Approval(force=force))
        assert err.value.status_code == 400 and "reject this one" in err.value.detail
    assert _file(house) == house.text + text and not (house.config_file.parent / "backups").exists()


# ---------------------------------------------------------- beside the alarm


@each_code
@pytest.mark.parametrize("order", [NO_ID + ALARM + HEATING + OTHERS, HEATING + ALARM + OTHERS + NO_ID,
                                   OTHERS + HEATING + NO_ID + ALARM])
def test_what_is_changed_beside_an_alarm_leaves_its_lines(house, order, caplog):
    caplog.set_level(logging.DEBUG)
    lines = [part.replace("CODE", house.code) for part in (NO_ID, ALARM)]
    house.config_file.write_text(CONFIG + order.replace("CODE", house.code), encoding="utf-8")
    answers = [
        _save(house, {"id": "heating", "set": {"target_temperature": 22, "name": "Salon"}}),
        _save(house, {"add": {**SOLO, "sensor_ids": ["t2"], "output_id": "both"}}, {"id": "gate", "remove": True}),
        _save(house, {"id": "x", "remove": True}, {"id": "garden", "set": {"repeat": 1}}),
    ]
    text = _file(house)
    assert all(part.split("\n", 1)[1] in text and part.split("\n", 1)[0] in text for part in lines)
    entries = load_yaml_file(str(house.config_file))["template"]
    assert {e.get("id"): e.get("name") for e in entries} == {None: "Shed", "Dom": None, "heating": "Salon", "garden": None}
    assert answers[1]["ids"] == ["x"] and all(a["applied"] for a in answers)
    assert not _tells_the_code(json.dumps(answers) + caplog.text)


@each_code
async def test_a_proposal_shows_the_entry_it_touches_and_no_code(house):
    failed, text = _ask(house, "boneio_propose", KeyScope.PROPOSE, rationale="warmer",
                        changes=[{"id": "heating", "set": {"target_temperature": 22}}])
    assert not failed
    queue = (house.config_file.parent / "proposals.json").read_text(encoding="utf-8")
    (entry,) = (await proposal_routes.list_proposals())["proposals"]
    assert "problem" not in entry and entry["stale"] is False
    assert entry["diff"].splitlines()[3] == " - id: heating" and "+  target_temperature: 22" in entry["diff"]
    assert not any(part in entry["diff"] + queue + text for part in ("Dom", "code"))
    assert not _tells_the_code(entry["diff"] + queue + text)
    answer = await proposal_routes.approve_proposal(entry["id"], _person(), None)
    assert answer["applied"] is True
    assert _file(house) == house.text.replace("  output_id: heater\n", "  output_id: heater\n  target_temperature: 22\n")


# ----------------------------------------------------- right at the first try


@pytest.mark.parametrize(("change", "said"), [
    ({"add": {"id": "n"}}, ["change 1 (id 'n')", "'platform' is one of gate_cover, irrigation, thermostat"]),
    ({"add": {**SOLO, "platform": "Thermostat"}}, ["'platform' is one of"]),
    ({"id": "heating", "set": {"platform": "climate"}}, ["change 1 (id 'heating')", "'platform' is one of"]),
    ({"id": "heating", "unset": ["platform"]}, ["'platform' is one of"]),
    ({"add": {"id": "n", "platform": "thermostat"}}, ["template[5].sensor_ids: a thermostat needs", "template[5].output_id"]),
    ({"id": "heating", "unset": ["output_id"]}, ["template[2].output_id: a thermostat needs"]),
    ({"id": "heating", "set": {"output_id": "gone"}}, ["no output or output group 'gone'", "boneio_list_outputs"]),
    ({"id": "heating", "set": {"sensor_ids": ["t1", "gone"]}}, ["sensor_ids[1]: no sensor 'gone'", "t1 (Salon), t2 (Hol)"]),
    ({"id": "heating", "set": {"sensor_id": "t2"}}, ["set 'sensor_ids'"]),
    ({"add": {"id": "n", "platform": "gate_cover"}}, ["pulse_output: a gate with control_mode 'cycle' needs"]),
    ({"id": "gate", "set": {"control_mode": "separate"}}, ["needs 'open_output' or 'close_output'"]),
    ({"id": "gate", "set": {"pulse_output": "both"}}, ["pulse_output: 'both' is an output group"]),
    ({"id": "gate", "set": {"closed_sensor": "gone"}}, ["closed_sensor: no input 'gone'", "boneio_list_inputs"]),
    ({"add": {"id": "n", "platform": "irrigation"}}, ["zones: irrigation needs at least one zone"]),
    ({"id": "garden", "set": {"zones": [{"id": "l"}]}}, ["zones[0].valve_id: a zone needs"]),
    ({"id": "garden", "set": {"zones": [{"id": "l", "valve_id": "gone"}, {"valve_id": "valve"}]}},
     ["zones[0].valve_id: no output 'gone'", "zones[1].id: a zone needs"]),
    ({"id": "garden", "set": {"water_sources": [{"id": "w", "outputs": ["gone"]}]}},
     ["water_sources[0].outputs[0]: no output 'gone'"]),
    ({"id": "garden", "set": {"water_sources": [{"id": "w", "outputs": []}]}}, ["water_sources[0].outputs"]),
    ({"id": "garden", "set": {"area": "attic"}}, ["there is no area 'attic'"]),
    ({"id": "garden", "set": {"outputs": ["relay"]}}, ["'water_sources': [{\"id\": …, \"outputs\": […]}]"]),
    ({"add": {"id": "n", "platform": "irrigation", "outputs": ["relay"]}}, ["'water_sources'"]),
    *[({"id": "garden", "set": {"schedule": [{"time": time}]}}, ["schedule[0].time", '"18:00"'])
      for time in ("25:00", "18:60", "18.00", "noon")],
    *[({"id": "garden", "set": {"zones": [{"id": "l", "valve_id": "valve", "run_duration": time}]}},
       ["zones[0].run_duration", '"10min"']) for time in (10, "10", "300ms", "0s")],
    ({"id": "garden", "set": {"zones": [{"id": "l", "valve_id": "valve", "run_duration": "5min"}] * 2}},
     ["zones[1].id: 'l' is used twice"]),
    ({"id": "garden", "set": {"valve_open_delay": "2s", "valve_overlap": "2s"}}, ["exclude each other"]),
    ({"id": "heating", "set": {"min_temperature": 25, "max_temperature": 20}}, ["min_temperature", "below"]),
    ({"id": "heating", "set": {"min_temperature": 35}}, ["max_temperature (35.0)"]),
    ({"id": "heating", "set": {"hysteresis": -0.5}}, ["hysteresis", "0 or more"]),
    ({"id": "gate", "set": {"pulse_duration": "0s"}}, ["pulse_duration", '"500ms"']),
    ({"id": "gate", "set": {"control_mode": "separate", "open_output": "relay", "close_output": "relay"}},
     ["close_output", "one output cannot both open and close"]),
])
def test_what_could_not_run_is_told_before_it_is_saved(house, change, said):
    for tool, args in (("boneio_save", {}), ("boneio_propose", {"rationale": "r"})):
        failed, text = _ask(house, tool, changes=[change], **args)
        assert failed and all(part in text for part in said), text
    assert _file(house) == house.text


def test_what_was_gone_before_does_not_block_another_change(house):
    house.config_file.write_text(house.text.replace("output_id: heater", "output_id: sold").replace("[t1]", "[sold]"),
                                 encoding="utf-8")
    _save(house, {"id": "heating", "set": {"name": "x", "sensor_ids": ["sold", "t2"]}})


@pytest.mark.parametrize("time", ["6:00", "6", "18:00:00"])
def test_an_agent_writes_a_time_as_people_do(house, time):
    _save(house, {"id": "garden", "set": {"schedule": [{"time": time}]}})


@pytest.mark.parametrize("section", ["template", "irrigation"])
async def test_a_time_without_quotes_is_served_as_the_time_and_can_be_sent_back(house, section):
    entry = "- {id: g, " + ("platform: irrigation, " if section == "template" else "") + (
        "zones: [{id: l, valve_id: valve, run_duration: 5min}], schedule: [{time: 18:00}, {time: 0, days: mon}, {time: noon}]}\n")
    text = house.text + (entry if section == "template" else "irrigation:\n" + entry)
    house.config_file.write_text(text, encoding="utf-8")
    failed, told = _ask(house, "boneio_get_config", KeyScope.READ, section=section, ids=["g"])
    (shown,) = json.loads(told)
    assert [run["time"] for run in shown["schedule"]] == ["18:00", "00:00", "noon"]
    helper = house.state.manager.config_helper
    assert helper.reload_config()[section][-1]["schedule"][0]["time"] == "18:00"

    _save(house, {"id": "g", "set": {"schedule": shown["schedule"][:2]}}, section=section)
    assert "time: '18:00'" in _file(house) or '"18:00"' in _file(house)
    whole = (await config_core.get_parsed_config())["config"][section]
    await config_core.update_section_content(section, whole)
    assert load_yaml_file(str(house.config_file))[section][-1]["schedule"][0]["time"] == "18:00"


def test_a_change_of_platform_is_judged_by_what_it_becomes(house):
    failed, text = _ask(house, "boneio_save", changes=[{"id": "garden", "set": {"platform": "thermostat", "outputs": ["relay"]}}])
    assert failed and text == template_entries.ALARM_IS_A_PERSONS
    failed, text = _ask(house, "boneio_save", changes=[{"id": "gate", "set": {"platform": "irrigation", "outputs": ["relay"]}}])
    assert failed and "'water_sources'" in text


def test_a_rule_an_entry_breaks_already_does_not_block_another_change(house):
    house.config_file.write_text(house.text.replace("  output_id: heater", "  output_id: heater\n  hysteresis: -1")
                                 .replace("run_duration: 5min", "run_duration: 5"), encoding="utf-8")
    _save(house, {"id": "heating", "set": {"name": "x"}}, {"id": "garden", "set": {"repeat": 1}})


def test_what_works_but_not_as_meant_is_a_warning(house):
    zone = {"id": "l", "valve_id": "valve"}
    answer = _save(house, {"id": "heating", "set": {"sensor_ids": ["ups"]}}, {"id": "garden", "set": {
        "zones": [zone, {**zone, "id": "m", "run_duration": "30s"}]}})
    assert [(one["entry"], one["field"]) for one in answer["warnings"]] == [
        ("heating", "sensor_ids[0]"), ("garden", "zones[0].run_duration"), ("garden", "zones[1].run_duration")]
    said = [one["warning"] for one in answer["warnings"]]
    assert "in V, not a temperature" in said[0] and "1min" in said[1] and "1min" in said[2]
    failed, text = _ask(house, "boneio_validate", changes=[{"id": "gate", "set": {"name": "x"}}])
    assert "warnings" not in json.loads(text)


@pytest.mark.parametrize(("sensor", "accepted"), [
    ("z2m_0x00124b0022aaaaaa_temperature", True), ("z2m_0x00124b0022aaaaaa", False), ("other_0x00124b0022aaaaaa_temperature", False),
    ("28_000000053f33", True), ("28_000000053f34", False), ("attic_temp", True),
    ("meter_voltage", True), ("mete_voltage", False), ("cwt_temperature", False), ("ves_power", True), ("ves_flow", False),
])
def test_a_sensor_not_heard_yet_is_accepted_when_a_device_could_have_it(house, monkeypatch, sensor, accepted):
    house.config_file.write_text(house.text.replace("event:\n", """\
remote_devices:
- {id: z2m, name: Z, protocol: zigbee2mqtt, zigbee2mqtt: {base_topic: zigbee2mqtt}}
sensor:
- {address: 28-000000053f33}
adc:
- {id: attic_temp, pin: P9_33}
modbus:
- {id: rs485, port: uart1}
modbus_devices:
- {id: meter, address: 1, model: sdm120}
- {id: cwt, address: 2, model: cwt}
virtual_energy_sensor:
- {id: ves, name: V, output_id: relay, sensor_type: power, power_usage: 1W}
event:
"""), encoding="utf-8")
    manager = house.state.manager
    # The bridge was not heard, one meter did not come up, the other runs with what it has.
    manager.remote_devices.get_all_available_devices.return_value = {"z2m": SimpleNamespace(devices=[])}
    manager.modbus.get_all_coordinators.return_value = {"cwt": object()}
    failed, text = _ask(house, "boneio_save", changes=[{"id": "heating", "set": {"sensor_ids": [sensor]}}])
    if accepted:
        (warning,) = json.loads(text)["warnings"]
        assert f"'{sensor}'" in warning["warning"] and "not running yet" in warning["warning"]
    else:
        assert failed and f"no sensor '{sensor}'" in text


def test_no_advice_to_send_what_is_refused(house):
    house.config_file.write_text(CONFIG.replace("template:\n", "") + "template: [{id: a, platform: gate_cover, pulse_output: relay}]\n",
                                 encoding="utf-8")
    failed, text = _ask(house, "boneio_save", changes=[{"id": "a", "set": {"name": "x"}}])
    assert failed and "'data'" not in text and "panel" in text
    house.config_file.write_text(CONFIG + "- {id: a, platform: gate_cover, pulse_output: relay}\n" * 2 + "- {platform: gate_cover}\n",
                                 encoding="utf-8")
    for name in ("a", "b"):
        failed, text = _ask(house, "boneio_save", changes=[{"id": name, "set": {"name": "x"}}])
        assert failed and "'data'" not in text


def test_a_path_as_a_field_name_points_to_its_field(house):
    answer = _save(house, {"id": "garden", "set": {"zones[0].run_duration": "9min"}})
    assert answer["unknown_fields"][0]["hint"].endswith("set the whole 'zones'")


def test_a_field_of_another_platform_is_named(house):
    answer = _save(house, {"id": "gate", "set": {"hysteresis": 1, "pulse_duration": "1s"}})
    assert answer["unknown_fields"] == [{"entry": "gate", "field": "hysteresis", "hint": "a gate_cover has no such field"}]


def test_the_irrigation_section_is_checked_alike(house):
    failed, text = _ask(house, "boneio_save", section="irrigation", changes=[
        {"add": {"id": "yard", "zones": [{"id": "l", "valve_id": "gone", "run_duration": "5min"}]}}])
    assert failed and "irrigation[0].zones[0].valve_id: no output 'gone'" in text


def test_every_field_belongs_to_a_platform():
    from boneio.core.config.models.templates import Template, Zone

    fields = template_entries.PLATFORM_FIELDS
    listed = {name for names in fields.values() for name in names} | set(template_entries.COMMON_FIELDS)
    assert listed == set(Template.model_fields)
    assert set(fields) == AGENT_ENTRY_PLATFORMS["template"] | {"alarm_control_panel"}
    assert template_entries.ALARM_ZONE_FIELDS < set(Zone.model_fields)


def test_the_schema_tells_what_belongs_to_each_platform(house):
    failed, text = _ask(house, "boneio_describe_schema", KeyScope.READ)
    told = json.loads(text)
    assert not failed and set(told["platforms"]) == AGENT_ENTRY_PLATFORMS["template"]
    assert "codes" not in text and "alarm_control_panel" in told["note"]
    for platform, about in told["platforms"].items():
        assert set(about["properties"]) == {*template_entries.COMMON_FIELDS, *template_entries.PLATFORM_FIELDS[platform]}
        assert set(about["required"]) <= set(about["properties"]) and "only)" not in json.dumps(about)
        # The example is one that is valid.
        assert models.validate("template", [about["example"]]) == []
        assert about["example"]["platform"] == platform
    assert not template_entries.ALARM_ZONE_FIELDS & set(json.dumps(told["platforms"]["irrigation"]).replace('"', " ").split())
    assert told["temperature_sensors"] == [{"id": "t1", "name": "Salon"}, {"id": "t2", "name": "Hol"}]
    failed, sections = _ask(house, "boneio_list_sections", KeyScope.READ)
    (template,) = [one for one in json.loads(sections) if one["section"] == "template"]
    assert template == {"section": "template", "configured": True, "entries": 5, "panel_only_entries": "alarm_control_panel"}


# ------------------------------------------------ the real managers go on

LIVE = f"""
boneio: {{name: black, device_type: 32x10a, version: '1.1', serial_override: {test_publish_own.SERIAL}, config_version: 12}}
output:
  - {{id: siren, boneio_output: out_01, output_type: switch}}
  - {{id: fan, boneio_output: out_02, output_type: switch}}
  - {{id: valve1, boneio_output: out_05, output_type: valve}}
binary_sensor: [{{id: door, boneio_input: in_02}}]
remote_devices: [{{id: blk00000a, name: Garage, protocol: mqtt}}]
remote_inputs: [{{id: garage_btn, name: Garage, remote_source: mqtt, device_id: blk00000a, input_id: in_04}}]
template:
  - {{id: heating, name: Heating, platform: thermostat, sensor_ids: [Disk], output_id: fan, mode: 'off'}}
  - {{id: alarm, name: Alarm, platform: alarm_control_panel, codes: [{{name: me, code: '1234'}}], arming_time: 1s, trigger_time: 9min,
      outputs: [{{id: siren}}], zones: [{{name: z, inputs: [door], arm_modes: [armed_away]}}]}}
  - {{id: garden, name: Garden, platform: irrigation, zones: [{{id: lawn, name: Lawn, valve_id: valve1, run_duration: 5min}}]}}
"""


@pytest.mark.parametrize("state", ["armed_away", "triggered"])
async def test_an_alarm_and_running_water_go_on_through_the_endpoint(device, broker, tmp_path, monkeypatch, state):  # noqa: F811
    monkeypatch.setattr(test_publish_own, "CONFIG", LIVE)
    home = tmp_path / "home"
    home.mkdir()
    async with running(broker, home, monkeypatch) as ctl:
        manager = ctl.manager
        path = manager._config_helper._config_file_path
        config_core.set_app_state(SimpleNamespace(manager=manager, yaml_config_file=path, config_helper=manager._config_helper))
        config_core._config_cache.update(data=None, stamp=None)
        alarm, garden = manager.templates.alarm_manager.get("alarm"), manager.irrigation.controllers["garden"]
        await alarm.handle_command("", json.dumps({"action": "ARM_AWAY", "code": "1234"}))
        await until(lambda: alarm.state == "armed_away")
        if state == "triggered":
            manager.inputs._inputs["door"].press_callback("released", None)
            await until(lambda: alarm.state == "triggered" and manager.outputs.get_output("siren").state == "ON")
        await garden.start_full_cycle()
        await until(lambda: manager.outputs.get_output("valve1").state == "ON")
        lines = Path(path).read_text(encoding="utf-8")
        lines = lines[lines.index("alarm_control_panel"):]
        (disk, *_) = [one["id"] for one in template_entries.known_sensors(manager)]

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=device.app), base_url="http://test") as client:
            token = _key(device, KeyScope.WRITE)

            async def save(*changes):
                reply = await client.post("/api/mcp", headers={
                    "Authorization": f"Bearer {token}", "MCP-Protocol-Version": "2025-06-18"}, json={
                        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "boneio_save", "arguments": {"section": "template", "changes": list(changes)}}})
                answer = reply.json()
                assert answer["result"]["isError"] is False, answer
                answer = json.loads(_text(answer))
                assert answer["applied"] is True, answer
                await asyncio.sleep(0.05)
                # The same objects, in the same state.
                assert manager.templates.alarm_manager.get("alarm") is alarm and alarm.state == state
                assert manager.outputs.get_output("siren").state == ("ON" if state == "triggered" else "OFF")
                assert manager.irrigation.controllers["garden"] is garden and garden.state == ControllerState.RUNNING
                assert manager.outputs.get_output("valve1").state == "ON"

            heat = manager.templates.thermostat_manager
            await save({"add": {"id": "attic", "platform": "thermostat", "sensor_ids": [disk], "output_id": "fan", "mode": "off"}})
            assert heat.get("attic") is not None
            await save({"id": "heating", "set": {"sensor_ids": [disk], "target_temperature": 19}})
            assert heat.get("heating").target_temperature == 19
            await save({"id": "attic", "remove": True}, {"add": {
                "id": "gate", "platform": "gate_cover", "pulse_output": "fan", "closed_sensor": "door"}})
            assert heat.get("attic") is None and manager.templates.gate_manager.get("gate") is not None
        text = Path(path).read_text(encoding="utf-8")
        assert text[text.index("alarm_control_panel"):].startswith(lines.rstrip("\n"))
        await alarm.handle_command("", json.dumps({"action": "DISARM", "code": "1234"}))
        await garden.full_stop()
        assert manager.outputs.get_output("siren").state == "OFF"

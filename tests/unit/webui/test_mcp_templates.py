"""Thermostats, gates and irrigation are an agent's to set, an alarm never is.

An alarm in the same section stays as it was: its lines in the file, its codes
unseen, and, in the last tests, on the real managers behind the real endpoint,
its state, siren and timers.
"""

from __future__ import annotations

import asyncio
import json
import logging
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


@pytest.fixture(params=CODES)
def house(device, monkeypatch, request):
    """The files above with a code written each way, under a real ConfigHelper; the outputs, a sensor and an input run."""
    device.code = CODES[request.param]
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
    assert "9753" not in caplog.text and HASH not in caplog.text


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


def test_an_id_an_alarm_shares_is_the_alarms(house):
    text = house.text + "- {id: Dom, platform: gate_cover, pulse_output: relay}\n- {id: dom, platform: gate_cover, pulse_output: relay}\n"
    house.config_file.write_text(text, encoding="utf-8")
    failed, said = _ask(house, "boneio_save", changes=[{"id": "Dom", "set": {"name": "x"}}])
    assert failed and said == template_entries.ALARM_IS_A_PERSONS
    # Another entry of its own exact id is not.
    _save(house, {"id": "dom", "set": {"name": "x"}})


def test_the_codes_are_never_told(house):
    house.config_file.write_text(house.text.replace("code: CODE", "code: 9753"), encoding="utf-8")
    for args in ({}, {"ids": ["Dom"]}):
        failed, text = _ask(house, "boneio_get_config", KeyScope.READ, **args)
        assert not failed and "9753" not in text and HASH not in text and "__boneio_masked_secret__" in text


def test_a_code_written_as_a_number_is_masked_and_put_back():
    from boneio.core.config.secret_masking import MASK, mask_secrets, restore_secrets

    stored = {"codes": [{"id": "a", "code": 9753}], "password": 1234}
    shown = mask_secrets(stored, frozenset({"code"}))
    assert shown == {"codes": [{"id": "a", "code": MASK}], "password": MASK}
    assert restore_secrets({"password": MASK}, stored) == {"password": 1234}


# ---------------------------------------------------------- beside the alarm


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
    assert "9753" not in json.dumps(answers) + caplog.text and HASH not in json.dumps(answers) + caplog.text


async def test_a_proposal_shows_the_entry_it_touches_and_no_code(house):
    failed, text = _ask(house, "boneio_propose", KeyScope.PROPOSE, rationale="warmer",
                        changes=[{"id": "heating", "set": {"target_temperature": 22}}])
    assert not failed
    queue = (house.config_file.parent / "proposals.json").read_text(encoding="utf-8")
    (entry,) = (await proposal_routes.list_proposals())["proposals"]
    assert "problem" not in entry and entry["stale"] is False
    assert entry["diff"].splitlines()[3] == " - id: heating" and "+  target_temperature: 22" in entry["diff"]
    assert not any(part in entry["diff"] + queue + text for part in ("Dom", "9753", HASH, "code"))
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

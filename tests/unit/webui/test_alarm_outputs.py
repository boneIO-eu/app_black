"""No API key changes an output an alarm turns on, or puts it to another use; a person does both.

Through the real routes and the real MCP tools, with real keys, on real files.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
import yaml

from boneio.core.auth.api_keys import KeyScope
from boneio.core.config.config_helper import ConfigHelper
from boneio.core.config.yaml_util import load_config_from_file, load_yaml_file
from boneio.webui import template_entries
from boneio.webui.routes import config_core, learn, remote_add
from boneio.webui.routes import proposals as proposal_routes
from boneio.webui.routes.config import router as config_router
from tests.unit.webui import test_mcp
from tests.unit.webui.test_mcp import _call, _key, _text

device = test_mcp.device

CONFIG = """\
boneio:
  name: test
  device_type: 32x10A
  version: 1.1
  config_version: 12
areas:
- {id: hall, name: Hol}
pcf8575:
- {id: pcf1, address: 0x20}
- {id: pcf2, address: 0x21}
output:
- {id: lamp, boneio_output: OUT_01, output_type: light, area: hall}
- id: siren
  name: Syrena
  boneio_output: OUT_02
  output_type: switch
  momentary_turn_on: 240min
  interlock_group: loud_only
- {id: spare, boneio_output: OUT_03, output_type: switch}
- {id: bell, kind: pcf, pcf_id: pcf1, pin: 3, output_type: switch}
output_group:
- {id: both, outputs: [lamp, siren]}
- {id: quiet, outputs: [lamp, spare]}
cover:
- {id: horn, open_relay: siren, close_relay: spare, open_time: 20s, close_time: 20s}
virtual_switch:
- {id: panic, name: Panic, actions: {on_turn_on: [{action: output, boneio_output: both, action_output: "ON"}]}}
- {id: party, name: Party}
remote_devices:
- {id: blkfar, name: Far, protocol: mqtt, device_type: boneio_black}
- {id: far_api, name: Far, protocol: boneio_api, device_type: boneio_black, boneio_api: {host: 10.0.0.9, serial: blkfar}}
remote_outputs:
- {id: far_siren, remote_source: mqtt, device_id: blkfar, output_id: out_07}
- {id: far_lamp, remote_source: mqtt, device_id: blkfar, output_id: out_08}
event:
- id: button
  boneio_input: IN_01
  actions:
    single:
    - {action: output, boneio_output: lamp}
    long:
    - {action: output, boneio_output: siren, action_output: "ON"}
- {id: other, boneio_input: IN_02}
template:
- id: house
  platform: alarm_control_panel
  codes: [{name: me, code: "9753"}]
  outputs: [{id: siren}, {id: far_siren}, {id: bell}]
  zones:
  - {name: door, inputs: [contact], arm_modes: [armed_away]}
- {id: heating, platform: thermostat, sensor_ids: [t1], output_id: spare}
"""
ALARMED = "an alarm uses it"


@pytest.fixture
def house(device, monkeypatch):
    path = device.config_file
    path.write_text(CONFIG, encoding="utf-8")
    manager = device.state.manager
    manager.config_helper = ConfigHelper(config_file_path=str(path))
    manager.config_helper._config_cache = load_config_from_file(str(path))
    manager.failed_reloads = {}
    running = {"lamp", "siren", "spare", "bell", "far_siren", "far_lamp", "OUT_02", "out_02"}
    manager.outputs.get_output.side_effect = lambda name: SimpleNamespace(id=name) if name in running else None
    manager.outputs.get_output_group.side_effect = lambda name: name if name in ("both", "quiet") else None
    manager.covers.get_controllable.side_effect = lambda name: name if name == "horn" else None
    manager.virtual_switches.get.side_effect = lambda name: name if name in ("panic", "party") else None
    monkeypatch.setattr(template_entries, "known_sensors", lambda _manager: [{"id": "t1", "name": "Hol", "unit": "°C"}])
    monkeypatch.setattr(config_core, "_schedule_debounced_cache_rebuild", lambda _file: None)
    config_core._config_cache.update(data=None, stamp=None)
    for router in (learn.router, remote_add.router, proposal_routes.router, config_router):
        device.app.include_router(router)
    assert path.read_text(encoding="utf-8") == CONFIG
    return device


def _file(house) -> str:
    return house.config_file.read_text(encoding="utf-8")


def _ask(house, tool, section, scope=KeyScope.WRITE, **args):
    reply = _call(house, _key(house, scope), tool, section=section, **args)
    return reply["result"]["isError"], _text(reply)


def _shown(house, section):
    return json.loads(_ask(house, "boneio_get_config", section)[1])


def _save(house, section, *changes, **args):
    failed, text = _ask(house, "boneio_save", section, **({"changes": list(changes)} if changes else args))
    assert not failed, text
    return json.loads(text)


def _refused(house, section, because=ALARMED, **what) -> str:
    """The change is refused in every way a key can ask for it, in words that tell of the alarm no more than that."""
    before, said = _file(house), []
    for tool, args in (("boneio_save", {}), ("boneio_propose", {"rationale": "r"})):
        failed, text = _ask(house, tool, section, **what, **args)
        assert failed and because in text, text
        said.append(text)
    told = json.loads(_ask(house, "boneio_validate", section, **what)[1])
    assert told["valid"] is False and because in str(told["errors"])
    assert _file(house) == before and not proposal_routes._store().list()
    assert ("house" not in said[0] or "house" in str(what)) and "9753" not in said[0] and "door" not in said[0]
    return said[0]


def _person(house, method, path, **body):
    return house.request(method, path, headers={"Authorization": f"Bearer {house.admin}"}, **body)


SIREN_ON = {"action": "output", "boneio_output": "siren", "action_output": "ON"}
PWM = {"name": "x", "open_time": "20s", "close_time": "20s"}
REFUSED = {
    # The output itself
    "name": ("output", {"id": "siren", "set": {"name": "Lampa"}}, "siren"),
    "area": ("output", {"id": "siren", "set": {"area": "hall"}}, "siren"),
    "type": ("output", {"id": "siren", "set": {"momentary_turn_on": "1s"}}, "momentary_turn_on"),
    "terminal": ("output", {"id": "siren", "set": {"boneio_output": "OUT_09"}}, "siren"),
    "removed": ("output", {"id": "siren", "remove": True}, "siren"),
    "a twin": ("output", {"add": {"id": "twin", "boneio_output": "out_02", "output_type": "switch"}}, "siren"),
    "a twin beside another expander": (
        "output", {"add": {"id": "twin", "boneio_output": "OUT_02", "pcf_id": "pcf9", "output_type": "switch"}}, "siren"),
    "another moved there": ("output", {"id": "spare", "set": {"boneio_output": "OUT_02"}}, "spare"),
    "a twin by its pin": (
        "output", {"add": {"id": "twin", "kind": "pcf", "pcf_id": "pcf1", "pin": 3, "output_type": "switch"}}, "bell"),
    "interlock": ("output", {"id": "lamp", "set": {"interlock_group": ["x", "loud_only"]}}, "loud_only"),
    "interlock, remote": ("remote_outputs", {"id": "far_lamp", "set": {"interlock_group": "loud_only"}}, "loud_only"),
    "remote": ("remote_outputs", {"id": "far_siren", "set": {"name": "x"}}, "far_siren"),
    "remote, removed": ("remote_outputs", {"id": "far_siren", "remove": True}, "far_siren"),
    "remote, a twin": ("remote_outputs", {"add": {"id": "t", "remote_source": "mqtt", "device_id": "blkfar",
                                                  "output_id": "OUT_07"}}, "far_siren"),
    "remote, a twin over the other link": ("remote_outputs", {"add": {
        "id": "t", "remote_source": "boneio_api", "device_id": "far_api", "output_id": "out_07"}}, "far_siren"),
    # What it works through
    "expander": ("pcf8575", {"id": "pcf1", "set": {"address": 0x22}}, "pcf1"),
    "expander removed": ("pcf8575", {"id": "pcf1", "remove": True}, "pcf1"),
    "expander doubled": ("pcf8575", {"add": {"id": "pcf3", "address": 0x20}}, "pcf3"),
    "expander, another kind at its address": ("pca9685", {"add": {"id": "x", "address": 0x20}}, "bell"),
    "expander, another kind at the board's": ("pcf8575", {"add": {"id": "x", "address": 35}}, "siren"),
    "expander id, a blank after it": (
        "output", {"add": {"id": "twin", "kind": "pcf", "pcf_id": "pcf1 ", "pin": 3, "output_type": "switch"}}, "bell"),
    # What refers to it
    "button": ("event", {"id": "other", "set": {"actions": {"single": [SIREN_ON]}}}, "siren"),
    "button, a group": (
        "event", {"id": "other", "set": {"actions": {"single": [{**SIREN_ON, "boneio_output": "both"}]}}}, "both"),
    "button, a cover on it": (
        "event", {"id": "other", "set": {"actions": {"single": [{"action": "cover", "boneio_cover": "horn"}]}}}, "horn"),
    "button, a switch that turns it on": ("event", {"id": "other", "set": {"actions": {"single": [
        {"action": "virtual_switch", "boneio_virtual_switch": "panic"}]}}}, "panic"),
    "button, turned round": ("event", {"id": "button", "set": {"actions": {
        "single": [{"action": "output", "boneio_output": "lamp"}], "long": [{**SIREN_ON, "action_output": "OFF"}]}}}, "siren"),
    "button, on another click": ("event", {"id": "button", "set": {"actions": {"single": [SIREN_ON]}}}, "siren"),
    "sensor": ("binary_sensor", {"add": {"id": "b", "boneio_input": "IN_05", "actions": {"pressed": [SIREN_ON]}}}, "siren"),
    "sensor, beside its actions": ("binary_sensor", {"add": {
        "id": "b", "boneio_input": "IN_05", "actions_pressed": [SIREN_ON]}}, "siren"),
    "threshold": ("threshold", {"add": {"id": "hot", "sensor_id": "t1", "above": 1, "actions": {"pressed": [SIREN_ON]}}},
                  "siren"),
    "schedule": ("schedule", {"add": {"id": "s", "name": "s", "trigger": {"type": "time", "at": "18:00"},
                                      "actions": [SIREN_ON]}}, "siren"),
    "virtual switch": ("virtual_switch", {"id": "party", "set": {"actions": {"on_turn_on": [SIREN_ON]}}}, "siren"),
    "remote button": ("remote_inputs", {"add": {"id": "r", "name": "r", "remote_source": "mqtt", "device_id": "blkfar",
                                                "input_id": "in_1", "actions": {"single": [SIREN_ON]}}}, "siren"),
    "a condition": ("event", {"id": "other", "set": {"actions": {"single": [{
        "action": "output", "boneio_output": "lamp",
        "condition": {"type": "state", "entity": "output", "entity_id": "siren", "state": "is_on"}}]}}}, "siren"),
    "group": ("output_group", {"id": "quiet", "set": {"outputs": ["lamp", "Siren"]}}, "Siren"),
    "a new group": ("output_group", {"add": {"id": "g", "outputs": ["far_siren"]}}, "far_siren"),
    "cover": ("cover", {"add": {**PWM, "id": "c", "open_relay": "spare", "close_relay": "siren"}}, "siren"),
    "thermostat": ("template", {"id": "heating", "set": {"output_id": "both"}}, "both"),
    "irrigation": ("irrigation", {"add": {"id": "g", "zones": [{"id": "z", "valve_id": "bell", "run_duration": "5min"}]}},
                   "bell"),
}


@pytest.mark.parametrize("name", REFUSED)
def test_no_change_of_a_key_reaches_an_alarms_output(house, name):
    section, change, named = REFUSED[name]
    text = _refused(house, section, changes=[change])
    assert named in text and ("change 1" in text or "remove" in change), text


@pytest.mark.parametrize("topic", [
    "{own}/cmd/output/siren/set", "{own}/cmd/group/both/set", "{own}/cmd/cover/horn/set",
    "{own}/cmd/virtual_switch/panic/set", "boneio/blkfar/cmd/output/out_07/set"])
def test_nor_by_the_topic_that_switches_it(house, topic):
    own = house.state.manager.config_helper.topic_prefix
    actions = {"single": [{"action": "mqtt", "topic": topic.format(own=own), "action_mqtt_msg": "ON"}]}
    _refused(house, "event", changes=[{"id": "other", "set": {"actions": actions}}])
    actions["single"][0]["topic"] = f"{own}/cmd/output/lamp/set"
    _save(house, "event", {"id": "other", "set": {"actions": actions}})


def test_nor_by_the_topic_of_a_device_behind_a_bridge(house):
    ieee = "0x00124b0012345678"
    text = CONFIG.replace("device_id: blkfar, output_id: out_07", f"device_id: bridge, output_id: {ieee}/state").replace(
        "remote_source: mqtt, device_id: bridge", "remote_source: zigbee2mqtt, device_id: bridge").replace("remote_devices:\n",
        "remote_devices:\n- {id: bridge, name: Z, protocol: zigbee2mqtt, device_type: zigbee2mqtt}\n")
    house.config_file.write_text(text, encoding="utf-8")
    manager = house.state.manager
    manager.remote_devices.get_device.return_value._by_ieee = {ieee: SimpleNamespace(friendly_name="Horn upstairs")}
    for topic in (f"zigbee2mqtt/{ieee}/set", "zigbee2mqtt/Horn upstairs/set"):
        action = {"action": "mqtt", "topic": topic, "action_mqtt_msg": "ON"}
        _refused(house, "event", changes=[{"id": "other", "set": {"actions": {"single": [action]}}}])


def test_an_action_a_schedule_has_is_not_turned_round(house):
    entry = {"id": "test", "name": "Test", "trigger": {"type": "time", "at": "12:00"},
             "actions": [{"action": "output", "boneio_output": "lamp"}, SIREN_ON]}
    house.config_file.write_text(CONFIG + yaml.safe_dump({"schedule": [entry]}, sort_keys=False), encoding="utf-8")
    _save(house, "schedule", {"id": "test", "set": {"name": "Próba", "actions": [SIREN_ON]}})
    _refused(house, "schedule", changes=[{"id": "test", "set": {"actions": [{**SIREN_ON, "action_output": "OFF"}]}}])


@pytest.mark.parametrize("topic", ["{own}/cmd/alarm/house/set", "{own}/CMD/Alarm/other/set", "boneio/blkfar/cmd/alarm/x/set"])
def test_nothing_new_is_sent_to_an_alarm(house, topic):
    # Whatever it is sent: some of it takes no code, and an alarm may have none.
    action = {"action": "mqtt", "topic": topic.format(own=house.state.manager.config_helper.topic_prefix)}
    for text in ("TRIGGER", "DISARM", '{"action": "ARM_AWAY"}'):
        actions = [{**action, "action_mqtt_msg": text}]
        said = _refused(house, "schedule", "an alarm takes commands there", changes=[{"add": {
            "id": "s", "name": "s", "trigger": {"type": "time", "at": "03:00"}, "actions": actions}}])
        assert "schedule[0].actions[0].topic" in said
    _refused(house, "event", "an alarm takes commands there",
             changes=[{"id": "other", "set": {"actions": {"single": actions}}}])
    # An alarm that turns on nothing is one as well.
    house.config_file.write_text(CONFIG.replace("  outputs: [{id: siren}, {id: far_siren}, {id: bell}]\n", ""), encoding="utf-8")
    _refused(house, "event", "an alarm takes commands there",
             changes=[{"id": "other", "set": {"actions": {"single": actions}}}])


@pytest.mark.parametrize("topic", ["cover/gate/set", "climate/heat2/mode/set", "climate/heat2/temperature/set",
                                   "irrigation/garden/zone/z/set", "irrigation/yard/set", "schedule/drill/set"])
def test_nor_by_the_topic_of_what_switches_it(house, topic):
    text = CONFIG + """\
- {id: gate, platform: gate_cover, control_mode: cycle, pulse_output: siren}
- {id: heat2, platform: thermostat, sensor_ids: [t1], output_id: both}
- {id: garden, platform: irrigation, zones: [{id: z, valve_id: siren, run_duration: 5min}]}
irrigation:
- {id: yard, zones: [{id: z, valve_id: siren, run_duration: 5min}]}
schedule:
- {id: drill, name: Drill, trigger: {type: time, at: "12:00"}, enabled: false, actions: [{action: output, boneio_output: siren}]}
"""
    house.config_file.write_text(text, encoding="utf-8")
    own = house.state.manager.config_helper.topic_prefix
    action = {"action": "mqtt", "topic": f"{own}/cmd/{topic}", "action_mqtt_msg": "ON"}
    _refused(house, "event", changes=[{"id": "other", "set": {"actions": {"single": [action]}}}])


CAN = "- {id: slave, name: S, protocol: can, device_type: boneio_black, can: {serial: d53361e9}}\n"


def _remote_siren(house, devices, **siren):
    """The far siren as another entry of ``remote_outputs``."""
    text = CONFIG.replace("remote_outputs:\n", f"{devices}remote_outputs:\n").replace(
        "{id: far_siren, remote_source: mqtt, device_id: blkfar, output_id: out_07}", json.dumps({"id": "far_siren", **siren}))
    assert text.count("far_siren") == CONFIG.count("far_siren")
    house.config_file.write_text(text, encoding="utf-8")


def _hear_the_slave(house):
    """The slave told that its output number 3 is called out_04."""
    manager = house.state.manager
    manager.remote_devices.get_device.side_effect = lambda name: SimpleNamespace(node_id=2) if name == "slave" else None
    outputs = [SimpleNamespace(id="out_04", index=3), SimpleNamespace(id="out_05", index=4)]
    manager.canopen.nodes = {2: SimpleNamespace(description=SimpleNamespace(outputs=outputs))}


@pytest.mark.parametrize("heard", [True, False])
@pytest.mark.parametrize("named", ["3", "out_04"])
def test_an_output_on_can_is_the_same_by_its_number_its_id_and_over_mqtt(house, named, heard):
    mqtt = "- {id: blk3361e9, name: S, protocol: mqtt, device_type: boneio_black}\n"
    api = "- {id: a, name: S, protocol: boneio_api, device_type: boneio_black, boneio_api: {host: h, serial: BLK_3361E9}}\n"
    _remote_siren(house, CAN + mqtt + api, remote_source="can", device_id="slave", output_id=named)
    if heard:
        _hear_the_slave(house)
    for source, device, output in (("can", "slave", "3"), ("can", "slave", "03"), ("can", "slave", "out_04"),
                                   ("mqtt", "blk3361e9", "out_04"), ("boneio_api", "a", "out_04")):
        said = _refused(house, "remote_outputs", changes=[{"add": {
            "id": "twin", "remote_source": source, "device_id": device, "output_id": output}}])
        assert "far_siren" in said
    own = house.state.manager.config_helper.topic_prefix
    for topic in ("boneio/blk3361e9/cmd/output/out_04/set", f"{own}/cmd/can_output/can_slave_out_04/set"):
        action = {"action": "mqtt", "topic": topic, "action_mqtt_msg": "ON"}
        _refused(house, "event", changes=[{"id": "other", "set": {"actions": {"single": [action]}}}])
    if heard:
        _save(house, "remote_outputs", *({"add": {"id": f"t{n}", "remote_source": source, "device_id": device, "output_id": n}}
                                         for source, device, n in (("can", "slave", "4"), ("mqtt", "blk3361e9", "out_05"))))


def test_an_output_with_a_topic_of_its_own_is_known_by_that_topic(house):
    panel = "- {id: panel, name: P, protocol: mqtt, device_type: generic}\n"
    topic = "n64/c4/cmd/out/1"
    _remote_siren(house, panel, remote_source="mqtt", device_id="panel", output_id="out1", command_topic=topic, payload_on="1")

    def press(to):
        action = {"action": "mqtt", "topic": to, "action_mqtt_msg": "1"}
        return {"id": "other", "set": {"actions": {"single": [action]}}}

    def twin(name, to):
        return {"add": {"id": name, "remote_source": "mqtt", "device_id": "panel", "output_id": name, "command_topic": to}}

    _refused(house, "event", changes=[press(topic)])
    _refused(house, "remote_outputs", changes=[twin("out2", topic)])
    _refused(house, "remote_outputs", changes=[{"id": "far_siren", "set": {"command_topic": "n64/c4/cmd/out/2"}}])
    # Another output of the panel, whose topic begins the same.
    _save(house, "event", press(f"{topic}0"))
    _save(house, "remote_outputs", twin("out10", f"{topic}0"))


@pytest.mark.parametrize("topic", [
    "{own}/cmd/output/siren/set", "{own}/cmd/group/both/set", "boneio/blkfar/cmd/output/out_07/set", "{own}/cmd/alarm/house/set"])
def test_no_output_is_given_a_topic_that_switches_an_alarms(house, topic):
    to = topic.format(own=house.state.manager.config_helper.topic_prefix)
    house.config_file.write_text(CONFIG.replace("remote_outputs:\n", (
        "- {id: panel, name: P, protocol: mqtt, device_type: generic}\nremote_outputs:\n")), encoding="utf-8")
    _refused(house, "remote_outputs", changes=[{"add": {
        "id": "twin", "remote_source": "mqtt", "device_id": "panel", "output_id": "x", "command_topic": to}}])


@pytest.mark.parametrize("named", ["0", "main"])
def test_the_whole_of_a_wled_is_each_of_its_segments(house, named):
    devices = ("- {id: w, name: W, protocol: wled, device_type: wled, wled: {host: 10.0.0.5}}\n"
               "- {id: again, name: W, protocol: wled, device_type: wled, wled: {host: 10.0.0.5}}\n"
               "- {id: w2, name: W, protocol: wled, device_type: wled, wled: {host: 10.0.0.6}}\n")
    _remote_siren(house, devices, remote_source="wled", device_id="w", output_id=named, output_type="light")
    twin = {"id": "twin", "remote_source": "wled", "output_type": "light"}
    for device, output in (("w", "0"), ("w", "00"), ("w", "main"), ("again", "0")):
        _refused(house, "remote_outputs", changes=[{"add": {**twin, "device_id": device, "output_id": output}}])
    _save(house, "remote_outputs", {"add": {**twin, "device_id": "w2", "output_id": "0"}})
    if named == "0":
        _save(house, "remote_outputs", {"add": {**twin, "id": "t1", "device_id": "w", "output_id": "1"}})


@pytest.mark.parametrize("other", ["192.168.1.50", "kitchen.local"])
def test_another_device_with_an_output_called_alike_is_another(house, other):
    # Whether it is told by a name or by an address.
    devices = "".join(f"- {{id: {name}, name: N, protocol: esphome_api, device_type: esphome, esphome_api: {{host: {host}}}}}\n"
                      for name, host in (("box", "Siren-box.local"), ("kitchen", other), ("again", "siren-box.local.")))
    _remote_siren(house, devices, remote_source="esphome_api", device_id="box", output_id="relay_01")
    house.config_file.write_text(_file(house).replace("- {id: far_lamp,", (
        "- {id: kitchen_lamp, remote_source: esphome_api, device_id: kitchen, output_id: relay_01}\n- {id: far_lamp,")), encoding="utf-8")
    old = house.state.manager.outputs.get_output.side_effect
    house.state.manager.outputs.get_output.side_effect = lambda name: name if name == "kitchen_lamp" else old(name)

    def button(**action):
        return {"id": "other", "set": {"actions": {"single": [action]}}}

    _save(house, "remote_outputs", {"id": "kitchen_lamp", "set": {"name": "Lampa"}})
    _save(house, "event", button(action="output", boneio_output="kitchen_lamp"))
    _save(house, "event", button(action="mqtt", topic="kitchen/switch/relay_01/command", action_mqtt_msg="ON"))
    _refused(house, "remote_outputs", changes=[{"add": {
        "id": "twin", "remote_source": "esphome_api", "device_id": "again", "output_id": "relay_01"}}])
    for topic in ("box/switch/relay_01/command", "box/light/relay_01/command", "siren-box/light/relay_01/command"):
        _refused(house, "event", changes=[button(action="mqtt", topic=topic, action_mqtt_msg="ON")])


@pytest.mark.parametrize("kind", ["wled", "esphome"])
def test_no_key_adds_another_device_of_the_kind_an_alarm_uses(house, monkeypatch, kind):
    # It may be the same one by another address: nothing here can tell, and nothing is asked.
    from boneio.webui.routes import remote_devices

    protocol, called = ("wled", "WLED") if kind == "wled" else ("esphome_api", "ESPHome")
    devices = f"- {{id: w, name: W, protocol: {protocol}, device_type: {kind}, {protocol}: {{host: 127.0.0.1}}}}\n"

    async def scan(timeout=3.0):
        raise AssertionError("no scan")

    async def found(_request):
        return {"name": "New"}

    for each in ("wled", "esphome"):
        monkeypatch.setattr(remote_devices, f"scan_{each}_network", scan)
        monkeypatch.setattr(remote_devices, f"discover_{each}", found)
    _remote_siren(house, devices, remote_source=protocol, device_id="w", output_id="0", output_type="light")
    text = _file(house)
    for host in ("127.1", "localhost", "strip.lan", "strip.local"):
        for scope in (KeyScope.WRITE, KeyScope.PROPOSE):
            reply = _call(house, _key(house, scope), "boneio_add_discovered_device", kind=kind, host=host, name="New")
            said = _text(reply)
            assert reply["result"]["isError"] and f"an alarm uses an output of a device of the kind {called}" in said, said
            assert "in the panel" in said and "siren" not in said
    assert _file(house) == text and not proposal_routes._store().list()
    # One of the other kind is another; and a person adds what they like.
    other = "esphome" if kind == "wled" else "wled"
    reply = _call(house, _key(house, KeyScope.WRITE), "boneio_add_discovered_device", kind=other, host="10.0.0.7", name="Other")
    assert not reply["result"]["isError"], _text(reply)
    reply = _person(house, "POST", "/api/remote-devices/add-discovered", json={"kind": kind, "host": "strip.lan", "name": "New"})
    assert reply.status_code == 200, reply.text


def test_a_device_of_a_kind_no_alarm_uses_is_added(house, monkeypatch):
    from boneio.webui.routes import remote_devices

    async def found(_request):
        return {"name": "New"}

    monkeypatch.setattr(remote_devices, "discover_wled", found)
    house.config_file.write_text(CONFIG.replace("remote_outputs:\n", (
        "- {id: w, name: W, protocol: wled, device_type: wled, wled: {host: 10.0.0.5}}\nremote_outputs:\n")), encoding="utf-8")
    reply = _call(house, _key(house, KeyScope.WRITE), "boneio_add_discovered_device", kind="wled", host="10.0.0.6", name="New")
    assert not reply["result"]["isError"], _text(reply)


@pytest.mark.parametrize("alarm_on", ["can", "network"])
def test_a_boneio_black_of_the_alarm_is_not_added_again_by_its_other_link(house, alarm_on):
    # On CAN it goes by its MAC address, elsewhere by a serial that a restored backup or a person may have set.
    manager = house.state.manager
    manager.canopen.nodes = {
        2: SimpleNamespace(kind="black", serial="d53361e9", description=None),
        3: SimpleNamespace(kind="edge_input4", serial="0000abcd", description=None)}
    manager.remote_devices.get_autodiscovered_device.side_effect = lambda name: SimpleNamespace(
        to_dict=lambda: {"id": name, "name": name})
    if alarm_on == "can":
        _remote_siren(house, CAN.replace("d53361e9", "d5000001"), remote_source="can", device_id="slave", output_id="out_04")
        closed, free = {"kind": "boneio", "device_id": "blk0ld001"}, {"kind": "can_black", "serial": "d53361e9"}
    else:
        closed, free = {"kind": "can_black", "serial": "d53361e9"}, {"kind": "boneio", "device_id": "blk0ld001"}
    token = _key(house, KeyScope.WRITE)
    reply = _call(house, token, "boneio_add_discovered_device", **closed)
    assert reply["result"]["isError"] and "an alarm uses an output of a device of the kind boneIO Black" in _text(reply), _text(reply)
    for what in (free, {"kind": "edge_input4", "serial": "0000abcd"}):
        reply = _call(house, token, "boneio_add_discovered_device", **what)
        assert not reply["result"]["isError"], _text(reply)


def test_an_output_of_this_controller_by_way_of_itself(house):
    own = house.state.manager.config_helper.topic_prefix.removeprefix("boneio/")
    text = CONFIG.replace("remote_outputs:\n", f"- {{id: {own}, name: Me, protocol: mqtt, device_type: boneio_black}}\nremote_outputs:\n")
    house.config_file.write_text(text, encoding="utf-8")
    _refused(house, "remote_outputs", changes=[{"add": {
        "id": "twin", "remote_source": "mqtt", "device_id": own, "output_id": "siren"}}])


@pytest.mark.parametrize("outputs", ["[siren, bell]", "{id: siren}", "siren", "[{ID: siren}]", "[{id: siren, type: nonsense}]",
                                     "[{type: siren}, {id: ' siren '}]"])
def test_an_alarm_written_otherwise_keeps_its_outputs(house, outputs):
    house.config_file.write_text(CONFIG.replace("[{id: siren}, {id: far_siren}, {id: bell}]", outputs), encoding="utf-8")
    _refused(house, "output", changes=[{"id": "siren", "set": {"name": "x"}}])


def test_an_alarm_that_goes_on_as_it_was_keeps_its_outputs(house):
    # Its entry does not read, or is gone and not reloaded yet.
    house.config_file.write_text(CONFIG.replace("[{id: siren}, {id: far_siren}, {id: bell}]", "7"), encoding="utf-8")
    house.state.manager.templates.alarm_manager.items = [SimpleNamespace(named_outputs=[("siren", "siren")])]
    _refused(house, "output", changes=[{"id": "siren", "set": {"name": "x"}}])


STATE = {"type": "state", "state": "is_on"}


def test_what_only_reads_what_switches_it_is_a_keys(house):
    house.config_file.write_text(CONFIG + "location: {latitude: 52.0, longitude: 17.0}\n", encoding="utf-8")
    house.state.manager.covers.get_cover.side_effect = lambda name: SimpleNamespace(facade_azimuth=180) if name == "horn" else None
    lamp = {"action": "output", "boneio_output": "lamp"}
    for condition in ({**STATE, "entity": "virtual_switch", "entity_id": "panic"}, {**STATE, "entity": "output", "entity_id": "both"},
                      {**STATE, "entity": "cover", "entity_id": "horn", "state": "is_open"}):
        _save(house, "event", {"id": "other", "set": {"actions": {"single": [{**lamp, "condition": condition}]}}})
    _save(house, "schedule", {"add": {"id": "s", "name": "s", "trigger": {"type": "sun", "event": "facade_sun_enter", "cover": "horn"},
                                      "condition": {**STATE, "entity": "virtual_switch", "entity_id": "panic"}, "actions": [lamp]}})


def test_another_output_called_as_the_terminal_of_the_siren_is_another(house):
    # An output with an id of its own is found by that alone, never by its terminal.
    text = CONFIG.replace("{id: spare, boneio_output: OUT_03,", "{id: out_02, boneio_output: OUT_03,").replace("spare", "out_02")
    house.config_file.write_text(text, encoding="utf-8")
    _save(house, "output", {"id": "out_02", "set": {"name": "Kitchen"}})
    _save(house, "event", {"id": "other", "set": {"actions": {"single": [{"action": "output", "boneio_output": "out_02"}]}}})


def test_an_output_without_an_id_is_known_by_its_terminal(house):
    house.config_file.write_text(CONFIG.replace("{id: bell, kind: pcf, pcf_id: pcf1, pin: 3,", "{boneio_output: OUT_05,").replace(
        "{id: bell}", "{id: OUT_05}"), encoding="utf-8")
    _refused(house, "output_group", changes=[{"id": "quiet", "set": {"outputs": ["out_05"]}}])
    _refused(house, "output", changes=[{"id": "OUT_05", "set": {"name": "x"}}])


# ------------------------------------------------------- what makes it run

RUNS = CONFIG + """\
- {id: heat2, platform: thermostat, sensor_ids: [t1], output_id: siren}
schedule:
- name: Night
  trigger: {type: time, at: "22:00"}
  actions:
  - {action: output, boneio_output: siren, action_output: "OFF"}
- name: Lights
  trigger: {type: time, at: "21:00"}
  actions:
  - {action: output, boneio_output: lamp}
threshold:
- id: hot
  sensor_id: t1
  above: 30
  actions:
    pressed:
    - {action: output, boneio_output: siren, action_output: "ON"}
binary_sensor:
- id: contact
  boneio_input: IN_09
  actions:
    pressed:
    - {action: virtual_switch, boneio_virtual_switch: panic}
remote_inputs:
- id: far
  name: Far
  remote_source: mqtt
  device_id: blkfar
  input_id: in_1
  actions:
    single:
    - {action: output, boneio_output: siren}
"""
MOMENTS = {
    "schedule, time": ("schedule", {"id": "night", "set": {"trigger": {"type": "time", "at": "03:00"}}}, "trigger"),
    "schedule, off": ("schedule", {"id": "night", "set": {"enabled": False}}, "enabled"),
    "schedule, condition": ("schedule", {"id": "night", "set": {"condition": {
        "type": "time", "after": "10:00", "before": "12:00"}}}, "condition"),
    "threshold, value": ("threshold", {"id": "hot", "set": {"above": -100}}, "above"),
    "threshold, sensor": ("threshold", {"id": "hot", "set": {"sensor_id": "t2"}}, "sensor_id"),
    "threshold, hysteresis": ("threshold", {"id": "hot", "set": {"hysteresis": 5}}, "hysteresis"),
    "button, terminal": ("event", {"id": "button", "set": {"boneio_input": "IN_07"}}, "boneio_input"),
    "button, press time": ("event", {"id": "button", "set": {"long_press_duration": "100ms"}}, "long_press_duration"),
    "sensor, inverted": ("binary_sensor", {"id": "contact", "set": {"inverted": True}}, "inverted"),
    "remote input": ("remote_inputs", {"id": "far", "set": {"input_id": "in_2"}}, "input_id"),
    "virtual switch": ("virtual_switch", {"id": "panic", "set": {"initial": True}}, "initial"),
    "thermostat": ("template", {"id": "heat2", "set": {"target_temperature": 30}}, "target_temperature"),
}


@pytest.mark.parametrize("name", MOMENTS)
def test_what_makes_it_run_is_not_changed(house, name):
    house.config_file.write_text(RUNS, encoding="utf-8")
    section, change, field = MOMENTS[name]
    said = _refused(house, section, changes=[change])
    assert f"].{field}: it says when" in said and "change 1" in said


def test_what_says_nothing_of_the_moment_stays_free(house):
    house.config_file.write_text(RUNS, encoding="utf-8")
    lamp = {"action": "output", "boneio_output": "lamp"}
    for section, name, actions in (
        ("schedule", "night", [{**SIREN_ON, "action_output": "OFF"}, lamp]),
        ("threshold", "hot", {"pressed": [lamp, SIREN_ON], "released": [lamp]}),
        ("event", "button", {"double": [lamp], "long": [SIREN_ON]})):
        area = {} if section == "schedule" else {"area": "hall"}
        _save(house, section, {"id": name, "set": {"name": "x", "actions": actions, **area}})
    _save(house, "template", {"id": "heat2", "set": {"name": "x", "area": "hall"}})
    # With the action taken out, now or before, it is an entry as any other.
    _save(house, "threshold", {"id": "hot", "set": {"above": 1, "actions": {"pressed": [lamp]}}})
    _save(house, "threshold", {"id": "hot", "set": {"above": 2}})
    _save(house, "event", {"id": "button", "remove": True})
    _save(house, "template", {"id": "heat2", "set": {"output_id": "spare", "target_temperature": 25}})


def test_a_schedule_known_by_its_name_alone_is_renamed_either_way(house):
    for how in ("data", "changes"):
        house.config_file.write_text(RUNS, encoding="utf-8")
        listed = _shown(house, "schedule")
        what = {"data": [{**listed[0], "name": "Noc"}, listed[1]]} if how == "data" else {
            "changes": [{"id": "night", "set": {"name": "Noc"}}]}
        failed, text = _ask(house, "boneio_save", "schedule", **what)
        assert not failed and "Noc" in _file(house), text
    house.config_file.write_text(RUNS, encoding="utf-8")
    _refused(house, "schedule", data=[{**listed[0], "name": "Noc", "trigger": {"type": "time", "at": "03:00"}}, listed[1]])


def test_every_section_goes_back_as_it_was_shown(house):
    house.config_file.write_text(RUNS, encoding="utf-8")
    for section in ("output", "event", "output_group", "cover", "virtual_switch", "remote_outputs", "schedule", "threshold",
                    "binary_sensor", "remote_inputs", "pcf8575", "areas"):
        _save(house, section, data=_shown(house, section))


@pytest.mark.parametrize("how", ["changes", "data", "approved", "approved data", "discovered"])
def test_an_alarm_set_while_the_way_back_is_made_counts(house, monkeypatch, how):
    text = _file(house)
    house.config_file.write_text(text.replace("[{id: siren}, {id: far_siren}, ", "["), encoding="utf-8")
    from boneio.webui.routes import config_backups

    async def restore_point(_why):
        house.config_file.write_text(_file(house).replace("outputs: [{id: bell}", "outputs: [{id: siren}, {id: far_siren}, {id: bell}"),
                                     encoding="utf-8")
        return True

    outputs = [o for o in _shown(house, "output") if o["id"] != "siren"]
    what = {"data": outputs} if "data" in how else {"changes": [{"id": "siren", "remove": True}]}
    if how == "discovered":
        house.config_file.write_text(_file(house).replace(
            "- {id: blkfar, name: Far, protocol: mqtt, device_type: boneio_black}\n", ""), encoding="utf-8")
        house.state.manager.remote_devices.get_autodiscovered_device.return_value = SimpleNamespace(
            to_dict=lambda: {"id": "blkfar", "name": "Far"})
        monkeypatch.setattr(config_backups, "restore_point", restore_point)
        reply = _call(house, _key(house, KeyScope.WRITE), "boneio_add_discovered_device", kind="boneio", device_id="blkfar")
        assert reply["result"]["isError"] and ALARMED in _text(reply), _text(reply)
        assert "name: Far, protocol: mqtt" not in _file(house) and "protocol: mqtt" not in _file(house)
        return
    if how.startswith("approved"):
        filed = json.loads(_ask(house, "boneio_propose", "output", rationale="r", **what)[1])["id"]
        monkeypatch.setattr(config_backups, "restore_point", restore_point)
        reply = _person(house, "POST", f"/api/proposals/{filed}/approve")
        assert (reply.status_code, ALARMED in reply.text) == (422, True), reply.text
    else:
        monkeypatch.setattr(config_backups, "restore_point", restore_point)
        failed, said = _ask(house, "boneio_save", "output", **what)
        assert failed and ALARMED in said, said
    assert _file(house) == text


MEANWHILE = {
    "the output": ("output", {"id": "lamp", "set": {"name": "Lampa"}}, "name: Syrena", "name: Sygnał"),
    "its action": ("event", {"id": "other", "set": {"name": "Lampa"}}, "long:\n    - {action: output, boneio_output: siren, action_output: \"ON\"}",
                   "long:\n    - {action: output, boneio_output: siren, action_output: \"OFF\"}"),
}


@pytest.mark.parametrize("what", MEANWHILE)
def test_what_a_person_changes_of_it_meanwhile_does_not_stop_another_change(house, monkeypatch, what):
    section, change, before, after = MEANWHILE[what]
    calls = []

    async def back_up_for(_key, _section):
        calls.append(1)
        house.config_file.write_text(_file(house).replace(before, after), encoding="utf-8")

    monkeypatch.setattr(config_core, "back_up_for", back_up_for)
    _save(house, section, change)
    assert after in _file(house) and "Lampa" in _file(house) and len(calls) == 1


def test_a_whole_section_does_not_undo_what_a_person_changed_of_it_meanwhile(house, monkeypatch):
    outputs = [{**o, "name": "Lampa"} if o["id"] == "lamp" else o for o in _shown(house, "output")]

    async def back_up_for(_key, _section):
        house.config_file.write_text(_file(house).replace("name: Syrena", "name: Sygnał"), encoding="utf-8")

    monkeypatch.setattr(config_core, "back_up_for", back_up_for)
    failed, said = _ask(house, "boneio_save", "output", data=outputs)
    assert failed and "changed while this was being saved" in said and "read" in said
    assert "Sygnał" in _file(house) and "Lampa" not in _file(house)


def test_a_device_is_added_beside_what_a_person_changes_meanwhile(house, monkeypatch):
    from boneio.webui.routes import config_backups

    house.state.manager.remote_devices.get_autodiscovered_device.return_value = SimpleNamespace(
        to_dict=lambda: {"id": "blknew", "name": "New"})

    async def restore_point(_why):
        house.config_file.write_text(_file(house).replace("{id: blkfar, name: Far,", "{id: blkfar, name: Barn,"), encoding="utf-8")
        return True

    monkeypatch.setattr(config_backups, "restore_point", restore_point)
    reply = _call(house, _key(house, KeyScope.WRITE), "boneio_add_discovered_device", kind="boneio", device_id="blknew")
    assert not reply["result"]["isError"], _text(reply)
    assert "name: Barn" in _file(house) and "blknew" in _file(house)


def test_an_action_in_an_older_form_is_no_way_round(house):
    for action in ({"action": "output", "pin": "siren"},
                   {"action": "output_over_mqtt", "boneio_id": "blkfar", "boneio_output": "out_07"},
                   {"action": "remote_output", "remote_device": "blkfar", "output_id": "out_07"}):
        for what in ({"changes": [{"id": "other", "set": {"actions": {"single": [action]}}}]},
                     {"data": [{"id": "other", "boneio_input": "IN_02", "actions_single": [action]}]}):
            for tool in ("boneio_save", "boneio_propose"):
                failed, text = _ask(house, tool, "event", rationale="r", **what)[0], ""
                assert failed, (action, what, text)
    assert _file(house) == CONFIG


def test_a_whole_section_is_judged_alike(house):
    outputs = _shown(house, "output")
    _refused(house, "output", data=[o for o in outputs if o["id"] != "siren"])
    _refused(house, "output", data=[{**o, "name": "x"} if o["id"] == "siren" else o for o in outputs])
    _refused(house, "output", data=[*outputs, {"id": "t", "boneio_output": "OUT_02", "output_type": "light"}])
    _refused(house, "output_group", data=[{"id": "quiet", "outputs": ["SIREN"]}])
    _refused(house, "pcf8575", data=[{"id": "pcf2", "address": 0x21}])
    _refused(house, "irrigation", data=[{"id": "g", "zones": [{"id": "z", "valve_id": "siren", "run_duration": "5min"}]}])


def test_the_board_is_not_changed_under_it(house):
    # A key cannot save these two; it may only propose them.
    for section, changes in (("boneio", [{"set": {"version": 0.8}}]),
                             ("mcp23017", [{"add": {"id": "mcp_left", "address": 0x27}}])):
        failed, text = _ask(house, "boneio_propose", section, changes=changes, rationale="r")
        assert failed and ALARMED in text, text
    assert not _ask(house, "boneio_propose", "boneio", changes=[{"set": {"name": "x"}}], rationale="r")[0]


def test_what_is_beside_it_stays_a_keys(house):
    outputs = _shown(house, "output")
    _save(house, "output", data=[{**o, "name": "Lampa"} if o["id"] == "lamp" else o for o in reversed(outputs)])
    # As it stands in the file, without what the board and the models fill in.
    _save(house, "output", data=[{**o, "restore_state": False} if o["id"] == "lamp" else o
                                 for o in load_yaml_file(str(house.config_file))["output"]])
    _save(house, "output", {"id": "lamp", "set": {"boneio_output": "OUT_09"}},
          {"add": {"id": "fan", "boneio_output": "OUT_10", "output_type": "switch", "interlock_group": "other"}})
    _save(house, "pcf8575", {"id": "pcf2", "set": {"address": 0x22}})
    _save(house, "remote_outputs", {"id": "far_lamp", "set": {"name": "x"}})
    _save(house, "event", {"id": "other", "set": {"actions": {"single": [
        {"action": "output", "boneio_output": "quiet"}]}}})
    _save(house, "template", {"id": "heating", "set": {"output_id": "lamp"}})


def test_what_refers_to_it_already_stays_or_goes(house):
    long = [SIREN_ON]
    _save(house, "event", {"id": "button", "set": {"name": "B", "actions": {
        "single": [{"action": "output", "boneio_output": "spare"}], "long": [{"action": "output", "boneio_output": "lamp"}, *long]}}})
    entries = _shown(house, "event")
    entries[0]["actions"]["double"] = [{"action": "output", "boneio_output": "lamp"}]
    _save(house, "event", data=entries)
    _save(house, "output_group", {"id": "both", "set": {"outputs": ["siren", "lamp", "spare"], "name": "Both"}})
    _save(house, "cover", {"id": "horn", "set": {"open_time": "10s"}})
    _save(house, "event", {"id": "button", "unset": ["actions"]})
    _save(house, "output_group", {"id": "both", "set": {"outputs": ["lamp"]}})
    _save(house, "cover", {"id": "horn", "remove": True})
    # Taken away, it is not a key's to put back; nor is the group closed any more.
    _refused(house, "event", changes=[{"id": "button", "set": {"actions": {"long": long}}}])
    _save(house, "event", {"id": "other", "set": {"actions": {"single": [{"action": "output", "boneio_output": "both"}]}}})


def test_an_alarm_that_names_what_is_not_there_waits_for_a_person(house):
    house.config_file.write_text(CONFIG.replace("{id: bell}", "{id: Horn2}"), encoding="utf-8")
    _refused(house, "output", changes=[{"add": {"id": "horn2", "boneio_output": "OUT_11", "output_type": "switch"}}])


def test_an_output_known_by_its_name_alone_is_known(house):
    # It is served with an id made up of its name, and runs under the name itself.
    text = CONFIG.replace("{id: bell, kind", "{name: Duża syrena, kind").replace("{id: bell}", "{id: Duzasyrena}")
    house.config_file.write_text(text, encoding="utf-8")
    outputs = _shown(house, "output")
    assert outputs[3]["id"] == "du_a_syrena"
    _save(house, "output", data=[{**o, "name": "L"} if o["id"] == "lamp" else o for o in outputs])
    _save(house, "output", {"id": "lamp", "set": {"name": "M"}})
    _refused(house, "output", changes=[{"id": "du_a_syrena", "set": {"momentary_turn_on": "1s"}}])
    _refused(house, "output_group", changes=[{"id": "quiet", "set": {"outputs": ["Duża syrena"]}}])


@pytest.mark.parametrize("twin", [
    {"boneio_output": "buzzer"}, {"kind": "buzzer"},
    {"kind": "buzzer", "pin": 5, "sysfs_path": "/sys/class/leds/boneio:buzzer/brightness"}])
def test_there_is_one_buzzer(house, twin):
    text = CONFIG.replace("{id: bell, kind: pcf, pcf_id: pcf1, pin: 3,", "{id: bell, boneio_output: buzzer,")
    house.config_file.write_text(text, encoding="utf-8")
    _refused(house, "output", changes=[{"add": {"id": "beep", "output_type": "switch", **twin}}])
    _save(house, "pcf8575", {"add": {"id": "pcf3", "address": 0x24}})
    _save(house, "pca9685", {"add": {"id": "pca1", "address": 0x40}})


def test_without_an_alarm_nothing_is_closed(house):
    house.config_file.write_text(CONFIG.replace("  outputs: [{id: siren}, {id: far_siren}, {id: bell}]\n", ""), encoding="utf-8")
    _save(house, "output", {"id": "siren", "set": {"name": "x"}})
    _save(house, "event", {"id": "other", "set": {"actions": {"single": [SIREN_ON]}}})


def test_the_routes_themselves_refuse_a_key(house):
    key = {"Authorization": f"Bearer {_key(house, KeyScope.WRITE)}"}
    outputs = [{**o, "name": "x"} if o["id"] == "siren" else o for o in _shown(house, "output")]
    change = {"changes": [{"id": "siren", "set": {"name": "x"}}]}
    for method, path, body in (("PUT", "", outputs), ("POST", "/entries", change), ("POST", "/proposals", change),
                               ("POST", "/proposals", {"data": outputs})):
        reply = house.request(method, f"/api/config/output{path}", json=body, headers=key)
        assert reply.status_code == 422 and ALARMED in reply.text, (path, reply.text)
    reply = house.post("/api/config/output/validate", json=outputs, headers=key)
    assert reply.json()["valid"] is False and ALARMED in reply.text
    # The panel's own ways of writing are none of a key's.
    for method, path in (("POST", "/api/config/quick-action"), ("PUT", "/api/config/quick-action"),
                         ("POST", "/api/config/input-bindings"), ("POST", "/api/config/remote_outputs/append"),
                         ("POST", "/api/config/import_yaml")):
        assert house.request(method, path, json={}, headers=key).status_code == 403, path
    assert _file(house) == CONFIG


def test_a_person_is_not_limited(house):
    outputs = [{**o, "name": "x"} if o["id"] == "siren" else o for o in _shown(house, "output")]
    assert _person(house, "POST", "/api/config/output/validate", json=outputs).json() == {"valid": True, "errors": []}
    assert _person(house, "PUT", "/api/config/output", json=outputs).status_code == 200
    for section, change in (("output", {"id": "siren", "set": {"name": "y"}}),
                            ("event", {"id": "other", "set": {"actions": {"single": [SIREN_ON]}}}),
                            ("template", {"id": "heating", "set": {"output_id": "siren"}})):
        reply = _person(house, "POST", f"/api/config/{section}/entries", json={"changes": [change]})
        assert reply.status_code == 200, reply.text
    # Nor by what a person files, such as the answer of an agent whose key only reads.
    filed = _person(house, "POST", "/api/config/output/proposals", json={"changes": [{"id": "siren", "set": {"name": "z"}}]})
    assert _person(house, "POST", f"/api/proposals/{filed.json()['proposal']['id']}/approve").status_code == 200
    assert "z" in _file(house)


@pytest.mark.parametrize("what", ["changes", "data"])
def test_what_waited_while_the_alarm_was_set_is_not_approved(house, what):
    text = _file(house)
    house.config_file.write_text(text.replace("[{id: siren}, ", "["), encoding="utf-8")
    changes = [{"id": "siren", "set": {"name": "x"}}]
    sent = {"changes": changes} if what == "changes" else {
        "data": [{**o, "name": "x"} if o["id"] == "siren" else o for o in _shown(house, "output")]}
    failed, said = _ask(house, "boneio_propose", "output", rationale="r", **sent)
    assert not failed, said
    house.config_file.write_text(text, encoding="utf-8")
    for force in (False, True):
        reply = _person(house, "POST", f"/api/proposals/{json.loads(said)['id']}/approve", json={"force": force})
        assert (reply.status_code, ALARMED in reply.text) == (422, True), reply.text
    assert _file(house) == text and not (house.config_file.parent / "backups").exists()


def test_a_discovered_device_does_not_take_the_place_of_the_outputs(house, monkeypatch):
    house.config_file.write_text(CONFIG.replace("- {id: blkfar, name: Far, protocol: mqtt, device_type: boneio_black}\n", ""),
                                 encoding="utf-8")
    found = SimpleNamespace(to_dict=lambda: {"id": "blkfar", "name": "Far"})
    house.state.manager.remote_devices.get_autodiscovered_device.return_value = found
    for scope in (KeyScope.WRITE, KeyScope.PROPOSE):
        reply = _call(house, _key(house, scope), "boneio_add_discovered_device", kind="boneio", device_id="blkfar")
        assert reply["result"]["isError"] and ALARMED in _text(reply), _text(reply)
    reply = _person(house, "POST", "/api/remote-devices/add-discovered", json={"kind": "boneio", "device_id": "blkfar"})
    assert reply.status_code == 200, reply.text


def test_a_key_does_not_switch_it_to_show_it(house, monkeypatch):
    class Relay(SimpleNamespace):
        async def async_turn_on(self):
            self.calls.append("on")

        async def async_turn_off(self):
            self.calls.append("off")

    relays = {name: Relay(id=name, name=name, output_type="light", state="OFF", calls=[]) for name in ("siren", "lamp")}
    house.state.manager.outputs.get_output.side_effect = relays.get
    house.state.manager.outputs.get_all_outputs.return_value = relays
    token = _key(house, KeyScope.WRITE)
    listed = {o["id"]: o["identify"] for o in json.loads(_text(_call(house, token, "boneio_list_outputs")))["outputs"]}
    assert ALARMED in listed["siren"] and listed["lamp"] == "allowed"
    reply = _call(house, token, "boneio_identify_output", output_id="siren", seconds=1, allow_switch=True)
    assert reply["result"]["isError"] and ALARMED in _text(reply)
    path = "/api/learn/outputs/siren/identify"
    assert ALARMED in house.post(path, json={"seconds": 1}, headers={"Authorization": f"Bearer {token}"}).text
    assert relays["siren"].calls == []
    shown = _person(house, "GET", "/api/learn/outputs").json()["outputs"]
    assert {o["identify"] for o in shown} == {"allowed"}
    assert _person(house, "POST", path, json={"seconds": 1}).status_code == 200 and relays["siren"].calls

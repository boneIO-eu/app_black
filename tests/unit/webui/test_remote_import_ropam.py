"""Importing a Ropam panel's Home Assistant file as remote inputs and outputs.

The fixtures of test_mcp.py - the routes behind the real auth middleware, a
config file on disk holding a device with a password, a mocked manager - with
the remote-devices routes mounted beside the MCP endpoint.
"""

from __future__ import annotations

import pytest
import yaml

from boneio.core.auth.api_keys import KeyScope
from boneio.webui.routes import config_core, remote_add
from boneio.webui.routes import proposals as proposal_routes
from tests.unit.webui import test_mcp
from tests.unit.webui.test_mcp import _call, _key, _text

device = test_mcp.device
neighbours = test_mcp.neighbours

TEMPLATE = "{%if value_json.tmp == 1 or value_json.val == 1%} 1 {%-else%} 0 {%-endif%}"
FILE = f"""\
neogsm64ipc4:
  default_config:
  mqtt:
    binary_sensor:
      - name: "PIR Pracownia"
        state_topic: "n64/c4/in2"
        payload_on: "1"
        payload_off: "0"
        device_class: opening
        value_template: "{TEMPLATE}"
      - name: "Okno Spiżarnia"
        state_topic: "n64/c4/in3"
        payload_on: "1"
        payload_off: "0"
        device_class: opening
        value_template: "{TEMPLATE}"
    switch:
      - name: "Lampa Ogród"
        state_topic: "n64/c4/out1"
        command_topic: "n64/c4/cmd/out/1"
        payload_on: "1"
        payload_off: "0"
        state_on: "1"
        state_off: "0"
        availability:
          - topic: "n64/c4/stat"
            payload_available: "online"
            payload_not_available: "offline"
    sensor:
      - name: ""
        state_topic: "n64/c4/ai1"
"""
OUT1 = {"id": "ropam_c4_out1", "name": "Lampa Ogród", "remote_source": "mqtt", "device_id": "ropam_c4",
        "output_id": "out1", "topic": "n64/c4/out1", "command_topic": "n64/c4/cmd/out/1", "payload_on": "1",
        "payload_off": "0", "availability_topic": "n64/c4/stat", "show_in_ha": False}
BASE = "/api/remote-devices/import/ropam"


@pytest.fixture
def panel(neighbours):
    neighbours.app.include_router(remote_add.router)
    neighbours.headers["Authorization"] = f"Bearer {neighbours.admin}"
    return neighbours


def _stored(panel) -> dict:
    return yaml.safe_load(panel.config_file.read_text(encoding="utf-8"))


def _with_inputs(panel, inputs: list[dict]) -> None:
    """remote_inputs already configured, on disk and as the panel reads it."""
    stored = _stored(panel)
    stored["remote_inputs"] = inputs
    panel.config_file.write_text(yaml.safe_dump(stored, sort_keys=False, allow_unicode=True), encoding="utf-8")
    config_core._config_cache["data"]["remote_inputs"] = inputs


def test_the_preview_lists_everything_ticked_and_saves_nothing(panel):
    before = panel.config_file.read_text(encoding="utf-8")
    reply = panel.post(f"{BASE}/preview", json={"content": FILE})
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["device"] == {"id": "ropam_c4", "name": "Ropam c4", "protocol": "mqtt", "device_type": "generic"}
    assert body["device_exists"] is False
    assert body["skipped"] == {"sensor": 1}
    rows = {r["input_id"]: r for r in body["inputs"]}
    assert [(r["kind"], r["selected"], r["exists"]) for r in rows.values()] == [
        ("binary_sensor", True, False), ("binary_sensor", True, False), ("switch", True, False)]
    assert rows["in2"]["id"] == "ropam_c4_in2" and rows["in2"]["device_class"] == "motion"
    assert panel.config_file.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("name", ["Syrena Ogród", "Sygnalizator zewn.", "SSWiN alarm", "Siren"])
def test_an_output_that_sounds_is_added_only_when_chosen(panel, name):
    file = FILE.replace("Lampa Ogród", name)
    rows = {r["input_id"]: r for r in panel.post(f"{BASE}/preview", json={"content": file}).json()["inputs"]}
    assert rows["out1"]["selected"] is False and rows["in2"]["selected"] is True
    assert panel.post(BASE, json={"content": file}).status_code == 200
    assert "remote_outputs" not in _stored(panel)
    assert panel.post(BASE, json={"content": file, "selected": ["out1"]}).status_code == 200
    assert _stored(panel)["remote_outputs"] == [{**OUT1, "name": name}]


def test_what_is_ticked_and_the_device_are_saved_and_the_neighbour_keeps_its_password(panel):
    reply = panel.post(BASE, json={"content": FILE, "selected": ["in2", "out1"]})
    assert reply.status_code == 200, reply.text
    assert reply.json()["saved"] is True
    stored = _stored(panel)
    assert stored["remote_devices"][0]["esphome_api"]["password"] == "s3cret"
    assert stored["remote_devices"][-1] == {"id": "ropam_c4", "name": "Ropam c4", "protocol": "mqtt",
                                            "device_type": "generic"}
    assert stored["remote_inputs"] == [
        {"id": "ropam_c4_in2", "name": "PIR Pracownia", "remote_source": "mqtt", "device_id": "ropam_c4",
         "input_id": "in2", "topic": "n64/c4/in2", "value_key": "val", "payload_on": "1", "payload_off": "0",
         "device_class": "motion", "show_in_ha": False},
    ]
    assert stored["remote_outputs"] == [OUT1]
    panel.state.manager.reload_config.assert_awaited()


def test_importing_the_same_file_again_adds_nothing(panel):
    assert panel.post(BASE, json={"content": FILE}).status_code == 200
    saved = panel.config_file.read_text(encoding="utf-8")
    assert [i["input_id"] for i in _stored(panel)["remote_inputs"]] == ["in2", "in3"]  # the lines, as previewed
    panel.state.manager.reload_config.reset_mock()

    preview = panel.post(f"{BASE}/preview", json={"content": FILE}).json()
    assert preview["device_exists"] is True
    assert [r["exists"] for r in preview["inputs"]] == [True, True, True]
    reply = panel.post(BASE, json={"content": FILE, "selected": ["in2", "in3", "out1"]})
    assert reply.status_code == 200 and reply.json()["added"] == []
    assert panel.config_file.read_text(encoding="utf-8") == saved
    panel.state.manager.reload_config.assert_not_awaited()


def test_an_output_imported_as_an_input_before_gets_its_output_beside_it(panel):
    # As 1.7.0 did it: the panel is there already, and the state of its output is an input with actions.
    stored = _stored(panel)
    stored["remote_devices"].append({"id": "ropam_c4", "name": "Alarm", "protocol": "mqtt", "device_type": "generic"})
    panel.config_file.write_text(yaml.safe_dump(stored, sort_keys=False, allow_unicode=True), encoding="utf-8")
    config_core._config_cache["data"]["remote_devices"] = stored["remote_devices"]
    before = {"id": "ropam_c4_out1", "name": "Syrena", "remote_source": "mqtt", "device_id": "ropam_c4",
              "input_id": "out1", "topic": "n64/c4/out1",
              "actions": {"pressed": [{"action": "mqtt", "topic": "dom/alarm", "action_mqtt_msg": "wyje"}]}}
    _with_inputs(panel, [before])
    reply = panel.post(BASE, json={"content": FILE, "selected": ["out1"]})
    assert reply.status_code == 200, reply.text
    after = _stored(panel)
    assert after["remote_devices"] == stored["remote_devices"] and after["remote_inputs"] == [before]
    assert after["remote_outputs"] == [{**OUT1, "id": "ropam_c4_out1_2"}]


def test_an_input_already_there_is_left_as_it_is_and_a_taken_id_gets_a_suffix(panel):
    mine = {"id": "alarm_pracownia", "name": "Moja czujka", "remote_source": "mqtt", "device_id": "ropam_c4",
            "input_id": "in2", "topic": "n64/c4/in2", "value_key": "val",
            "actions": {"pressed": [{"action": "mqtt", "topic": "dom/alarm", "action_mqtt_msg": "ruch"}]}}
    other = {"id": "ropam_c4_in3", "name": "Inny", "remote_source": "mqtt", "device_id": "inny",
             "input_id": "x", "topic": "dom/inny"}
    _with_inputs(panel, [mine, other])
    reply = panel.post(BASE, json={"content": FILE, "selected": ["in2", "in3"]})
    assert reply.status_code == 200, reply.text
    inputs = _stored(panel)["remote_inputs"]
    assert inputs[:2] == [mine, other]
    assert [(i["id"], i["topic"]) for i in inputs[2:]] == [("ropam_c4_in3_2", "n64/c4/in3")]


@pytest.mark.parametrize(
    ("content", "says"),
    [
        ("mqtt: !include ropam.yaml\n", "not YAML"),
        ("binary_sensor: [", "not YAML"),
        ("[" * 100_000, "not YAML"),
        ("homeassistant:\n  name: Dom\n", "no mqtt"),
        ("mqtt:\n  binary_sensor:\n    - name: X\n", "state_topic"),
        ("mqtt:\n  binary_sensor:\n    - name: {a: 1}\n      state_topic: n64/c4/in1\n", "name"),
        ("#" * (600 * 1024), "larger than"),
    ],
)
@pytest.mark.parametrize("path", [BASE, f"{BASE}/preview"])
def test_a_file_that_cannot_be_imported_is_refused_with_the_reason(panel, path, content, says):
    before = panel.config_file.read_text(encoding="utf-8")
    reply = panel.post(path, json={"content": content})
    assert reply.status_code == 422 and says in reply.json()["detail"]
    assert panel.config_file.read_text(encoding="utf-8") == before


def test_an_input_the_file_does_not_have_is_refused(panel):
    reply = panel.post(BASE, json={"content": FILE, "selected": ["in2", "in99"]})
    assert reply.status_code == 422 and "in99" in reply.json()["detail"]
    assert "remote_inputs" not in _stored(panel)


def test_a_propose_key_files_the_import_for_approval(panel):
    token = _key(panel, KeyScope.PROPOSE)
    reply = panel.post(BASE, json={"content": FILE, "rationale": "Czujki z centrali"},
                       headers={"Authorization": f"Bearer {token}"})
    assert reply.status_code == 200, reply.text
    filed = {p.section: p for p in proposal_routes._store().list()}
    assert set(filed) == {"remote_devices", "remote_outputs", "remote_inputs"}
    assert [o["command_topic"] for o in filed["remote_outputs"].data] == ["n64/c4/cmd/out/1"]
    assert filed["remote_devices"].data[-1]["id"] == "ropam_c4"
    assert [i["input_id"] for i in filed["remote_inputs"].data] == ["in2", "in3"]
    assert filed["remote_inputs"].rationale == "Czujki z centrali"
    assert "ropam" not in panel.config_file.read_text(encoding="utf-8")


def test_a_write_key_saves_and_a_read_key_may_not_import(panel):
    read = panel.post(BASE, json={"content": FILE}, headers={"Authorization": f"Bearer {_key(panel, KeyScope.READ)}"})
    assert read.status_code == 403
    write = panel.post(BASE, json={"content": FILE}, headers={"Authorization": f"Bearer {_key(panel, KeyScope.WRITE)}"})
    assert write.status_code == 200 and write.json()["saved"] is True
    assert len(_stored(panel)["remote_inputs"]) == 2


def test_an_agent_imports_the_file_through_mcp(panel):
    reply = _call(panel, _key(panel, KeyScope.WRITE), "boneio_import_ropam", content=FILE, selected=["in3"])
    assert reply["result"]["isError"] is False, _text(reply)
    assert [i["id"] for i in _stored(panel)["remote_inputs"]] == ["ropam_c4_in3"]
    filed = _call(panel, _key(panel, KeyScope.PROPOSE), "boneio_import_ropam", content=FILE)
    assert filed["result"]["isError"] is False, _text(filed)
    pending = {p.section: p.data for p in proposal_routes._store().list()}  # the device is there already
    assert set(pending) == {"remote_inputs", "remote_outputs"}
    assert [i["input_id"] for i in pending["remote_inputs"]] == ["in3", "in2"]

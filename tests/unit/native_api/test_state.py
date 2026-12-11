"""An entity's state and availability, read from what the controller really publishes."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from boneio.core.native_api.entities import (
    Skipped,
    available,
    decode_state,
    describe,
    parse_discovery_topic,
    parse_template,
)

from .conftest import REPO

P = "boneio/blk_test01"


def _entity(catalogue, helper, name):
    return describe(*catalogue[name], helper)


def test_a_switch_is_on_off_or_unknown(catalogue, helper):
    e = _entity(catalogue, helper, "switch_output")
    topic = f"{P}/output/out1"
    assert decode_state(e, {topic: {"state": "ON"}}) == {"on": True}
    assert decode_state(e, {topic: json.dumps({"state": "OFF"})}) == {"on": False}
    assert decode_state(e, {topic: {"state": "half"}}) == {"on": None}
    assert decode_state(e, {}) == {"on": None}


def test_an_input_reads_pressed_and_released(catalogue, helper):
    e = _entity(catalogue, helper, "binary_input_area")
    assert decode_state(e, {f"{P}/input/in2": "pressed"}) == {"on": True}
    assert decode_state(e, {f"{P}/input/in2": b"released"}) == {"on": False}


def test_a_modbus_binary_sensor_compares_its_number_as_text(catalogue, helper):
    e = _entity(catalogue, helper, "modbus_binary")
    topic = e.config["state_topic"]
    assert decode_state(e, {topic: {"compressor": 1}}) == {"on": True}
    assert decode_state(e, {topic: {"compressor": 0}}) == {"on": False}


def test_a_dimmed_led_reads_brightness_on_255_whatever_its_scale(catalogue, helper):
    led = _entity(catalogue, helper, "led_output")  # 0-65535
    assert decode_state(led, {f"{P}/output/out3": json.dumps({"state": "ON", "brightness": 32768})}) == {
        "on": True, "brightness": 128,
    }
    remote = _entity(catalogue, helper, "led_remote")  # 0-255
    assert decode_state(remote, {f"{P}/output/lamp": {"state": "ON", "brightness": 128}}) == {
        "on": True, "brightness": 128,
    }
    slave = _entity(catalogue, helper, "can_output_led")  # the slave's 0-255, published times 257
    assert decode_state(slave, {f"{P}/can_output/can_s1_led1": json.dumps({"state": "ON", "brightness": 128 * 257})}) == {
        "on": True, "brightness": 128,
    }
    plain = _entity(catalogue, helper, "light_output")
    assert decode_state(plain, {f"{P}/output/out2": {"state": "ON"}}) == {"on": True}


def test_a_cover_reads_state_position_and_tilt_from_two_topics(catalogue, helper):
    e = _entity(catalogue, helper, "cover_tilt")
    payloads = {f"{P}/cover/c2/state": "open", f"{P}/cover/c2/pos": json.dumps({"position": 40, "tilt": 70})}
    assert decode_state(e, payloads) == {"state": "open", "position": 40, "tilt": 70}
    plain = _entity(catalogue, helper, "cover")
    assert decode_state(plain, {f"{P}/cover/c1/state": "closing"}) == {"state": "closing", "position": None}
    slave = _entity(catalogue, helper, "can_cover_tilt")
    assert decode_state(slave, {f"{P}/can_cover/can_s1_blind/state": "closed",
                                f"{P}/can_cover/can_s1_blind/pos": '{"position": 0, "tilt": 30}'}) == {
        "state": "closed", "position": 0, "tilt": 30,
    }


def test_a_gate_reads_its_state_and_attributes(catalogue, helper):
    e = _entity(catalogue, helper, "gate")
    assert decode_state(e, {f"{P}/cover/gate1/state": "opening",
                            f"{P}/cover/gate1/attributes": json.dumps({"sensor_open": True})}) == {
        "state": "opening", "attributes": {"sensor_open": True},
    }


def test_a_valve_is_open_or_closed(catalogue, helper):
    e = _entity(catalogue, helper, "valve_output")
    assert decode_state(e, {f"{P}/output/out4": {"state": "ON"}}) == {"open": True}
    assert decode_state(e, {f"{P}/output/out4": {"state": "OFF"}}) == {"open": False}


def test_a_raw_adc_reading_is_a_number(catalogue, helper):
    e = _entity(catalogue, helper, "adc")
    assert decode_state(e, {f"{P}/adc/adc1": str(3.3)}) == {"value": 3.3}
    assert decode_state(e, {f"{P}/adc/adc1": "12"}) == {"value": 12}


def test_unknown_readings_are_null_and_text_stays_text(catalogue, helper):
    e = _entity(catalogue, helper, "temp")
    for unknown in ("", "unknown", "None", None):
        assert decode_state(e, {f"{P}/sensor/temp1": {"state": unknown}}) == {"value": None}
    schedule = _entity(catalogue, helper, "schedule_sensor")
    assert decode_state(schedule, {f"{P}/schedule/morning": {"state": "ON", "next_fire": "2026-12-12T06:00:00"}}) == {
        "value": "2026-12-12T06:00:00",
    }


def test_a_modbus_value_is_rounded_as_its_template_says(catalogue, helper):
    e = _entity(catalogue, helper, "modbus_sensor")
    assert e.config["value_template"].endswith("| round(2) }}")
    block = {"voltage_phase1": 230.456, "voltage_phase2": 229.1}
    assert decode_state(e, {e.config["state_topic"]: block}) == {"value": 230.46}


def test_a_modbus_number_and_select_read_their_value(catalogue, helper):
    number = _entity(catalogue, helper, "modbus_number")
    select = _entity(catalogue, helper, "modbus_select")
    assert decode_state(number, {number.config["state_topic"]: {"heatingsetpoint": 45}}) == {"value": 45}
    assert decode_state(select, {select.config["state_topic"]: {"operatingmode": "Heating"}}) == {"value": "Heating"}


def test_a_thermostat_and_a_heat_pump_read_every_field(catalogue, helper):
    climate = _entity(catalogue, helper, "climate")
    payload = {"mode": "heat", "action": "heating", "target_temperature": 21.5, "current_temperature": 19.8}
    assert decode_state(climate, {f"{P}/climate/th1": payload}) == {
        "mode": "heat", "target_temperature": 21.5, "current_temperature": 19.8, "action": "heating",
    }
    pump = {"mode": "heat", "action": "idle", "target_temperature": 35, "current_temperature": 30.5,
            "dhw_mode": "heat_pump", "dhw_target": 50, "dhw_current": 47.2}
    heat_pump = _entity(catalogue, helper, "modbus_climate")
    heater = _entity(catalogue, helper, "modbus_water_heater")
    topic = f"{P}/modbus/lg/heat_pump"
    assert decode_state(heat_pump, {topic: pump}) == {
        "mode": "heat", "target_temperature": 35, "current_temperature": 30.5, "action": "idle",
    }
    assert decode_state(heater, {topic: pump}) == {
        "mode": "heat_pump", "target_temperature": 50, "current_temperature": 47.2,
    }


def test_an_alarm_reads_its_state_and_attributes(catalogue, helper):
    e = _entity(catalogue, helper, "alarm")
    assert decode_state(e, {f"{P}/alarm/alarm1/state": "armed_home",
                            f"{P}/alarm/alarm1/attributes": json.dumps({"code_failed_attempts": 0})}) == {
        "state": "armed_home", "attributes": {"code_failed_attempts": 0},
    }
    lock = _entity(catalogue, helper, "alarm_lock")
    assert decode_state(lock, {f"{P}/alarm/alarm1/code_lock": "ON"}) == {"on": True, "attributes": None}


def test_an_update_carries_its_versions_and_progress_without_the_picture(catalogue, helper):
    e = _entity(catalogue, helper, "update")
    published = {
        "installed_version": "1.7.0", "latest_version": "1.7.1", "title": "boneIO Black Firmware",
        "release_url": "https://example.invalid/1.7.1", "release_summary": "Fixes",
        "entity_picture": "http://boneio.eu/logo_fb_circle.png", "in_progress": False, "update_percentage": None,
    }
    assert decode_state(e, {f"{P}/update/state": json.dumps(published)}) == {
        k: v for k, v in published.items() if k != "entity_picture"
    }


def test_attributes_come_whole_even_from_the_state_topic(catalogue, helper):
    cpu = _entity(catalogue, helper, "cpu")
    published = {"state": 12.5, "load_1m": 0.4}
    assert decode_state(cpu, {f"{P}/sensor/cpu_usage": published}) == {"value": 12.5, "attributes": published}
    valve = _entity(catalogue, helper, "irrigation_valve")
    zone = {"state": "ON", "remaining": 120}
    assert decode_state(valve, {f"{P}/irrigation/garden/zone/lawn": json.dumps(zone)}) == {
        "open": True, "attributes": zone,
    }
    migration = _entity(catalogue, helper, "migration")
    assert decode_state(migration, {f"{P}/migration/state": {"state": "OFF"}}) == {"on": False, "attributes": None}


def test_events_and_buttons_have_no_state(catalogue, helper):
    for name in ("event_input", "security_event", "irrigation_event", "irrigation_button", "modbus_button"):
        assert decode_state(_entity(catalogue, helper, name), {}) is None, name


def test_a_broken_json_payload_reads_as_unknown_not_an_error(catalogue, helper):
    e = _entity(catalogue, helper, "cover_tilt")
    assert decode_state(e, {f"{P}/cover/c2/state": "open", f"{P}/cover/c2/pos": "{not json"}) == {
        "state": "open", "position": None, "tilt": None,
    }
    cpu = _entity(catalogue, helper, "cpu")
    assert decode_state(cpu, {f"{P}/sensor/cpu_usage": b"\xff\xfe"}) == {"value": None, "attributes": None}
    assert decode_state(cpu, {f"{P}/sensor/cpu_usage": "[1, 2]"}) == {"value": None, "attributes": None}


def test_a_topic_is_parsed_once_however_many_fields_read_it(catalogue, helper, monkeypatch):
    e = _entity(catalogue, helper, "modbus_climate")
    calls = []
    real = json.loads
    monkeypatch.setattr(json, "loads", lambda text: calls.append(text) or real(text))
    parsed: dict = {}
    pump = json.dumps({"mode": "heat", "action": "idle", "target_temperature": 35, "current_temperature": 30})
    decode_state(e, {f"{P}/modbus/lg/heat_pump": pump}, parsed)
    decode_state(_entity(catalogue, helper, "modbus_water_heater"), {f"{P}/modbus/lg/heat_pump": pump}, parsed)
    assert len(calls) == 1


def test_a_modbus_entity_is_unavailable_until_its_device_says_online(catalogue, helper):
    e = _entity(catalogue, helper, "modbus_sensor")
    topic = f"{P}/modbus/sdm/state"
    assert not available(e, {})
    assert available(e, {topic: "online"})
    assert not available(e, {topic: "offline"})


def test_a_can_slave_output_needs_the_slave_online(catalogue, helper):
    e = _entity(catalogue, helper, "can_output_led")
    assert e.availability == (f"{P}/can/0000abcd/state",)
    assert available(e, {f"{P}/can/0000abcd/state": b"online", f"{P}/state": "offline"})
    assert not available(e, {f"{P}/state": "online"})


def test_an_entity_on_the_controller_only_is_always_available(catalogue, helper):
    e = _entity(catalogue, helper, "switch_output")
    assert e.availability == ()
    assert available(e, {}) and available(e, {f"{P}/state": "offline"})


def test_every_entity_reads_every_field_from_a_topic_it_names(catalogue, helper):
    for name, (platform, payload) in catalogue.items():
        try:
            e = describe(platform, payload, helper)
        except Skipped:
            continue
        topics = {v for k, v in e.config.items() if k.endswith("_topic") and isinstance(v, str)}
        assert {f.topic for f in e.fields} <= topics, name


def test_every_static_template_in_the_code_parses():
    sources = [REPO / "boneio/integration/homeassistant.py", *(REPO / "boneio/modbus/entities").rglob("*.py")]
    found = set()
    for path in sources:
        for literal in re.findall(r"\{\{ ?value_json[^}]*\}\}", path.read_text(encoding="utf-8")):
            if "{self." in literal or "%s" in literal:
                continue
            found.add(literal)
            parse_template(literal)
    assert "{{ value_json | tojson }}" in found and "{{ value_json.state }}" in found


def test_every_modbus_filter_in_the_definitions_is_a_round():
    def filters(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "ha_filter":
                    yield value
                else:
                    yield from filters(value)
        elif isinstance(node, list):
            for item in node:
                yield from filters(item)

    for path in (REPO / "boneio/modbus/devices").rglob("*.json"):
        for value in filters(json.loads(path.read_text(encoding="utf-8"))):
            assert value in (None, "") or re.fullmatch(r"round\(\d+\)", value), (path.name, value)


def test_every_entity_of_every_modbus_definition_is_read(helper):
    """The Modbus templates are built from register names at run time: only the real devices show them all."""
    from boneio.modbus.coordinator import ModbusCoordinator

    found = []

    def send_message(topic, payload, retain=False, qos=0):
        parsed = parse_discovery_topic(topic, helper.ha_discovery_prefix, helper.serial_number)
        if parsed and payload:
            found.append((parsed[0], payload))

    manager = SimpleNamespace(config_helper=helper, _message_bus=SimpleNamespace(send_message=send_message),
                              event_bus=MagicMock(), append_task=lambda *a, **k: None)
    definitions = sorted((REPO / "boneio/modbus/devices").rglob("*.json"))
    for index, path in enumerate(definitions):
        ModbusCoordinator(
            modbus=MagicMock(), address="1", model=path.stem, sensors_filters={}, manager=manager,
            id=f"dev{index}", name=path.stem,
        )._send_discovery_for_all_registers()
    assert len(definitions) > 30 and len(found) > 1000
    for platform, payload in found:
        try:
            e = describe(platform, payload, helper)
        except Skipped as err:
            assert (platform, err.reason) == ("text_sensor", "platform"), payload["unique_id"]
            continue
        assert e.fields or platform == "button", payload["unique_id"]


@pytest.mark.parametrize(("template", "parsed"), [
    (None, (None, None)),
    ("{{ value_json | tojson }}", ("*", None)),
    ("{{ value_json.state }}", ("state", None)),
    ("{{ value_json.voltage_phase1 | round(2) }}", ("voltage_phase1", 2)),
])
def test_a_template_names_a_key_and_its_rounding(template, parsed):
    assert parse_template(template) == parsed


def test_an_unknown_template_skips_the_entity_and_says_why(catalogue, helper):
    platform, payload = catalogue["temp"]
    payload = payload | {"value_template": "{{ value_json.state | float * 2 }}"}
    with pytest.raises(Skipped) as err:
        describe(platform, payload, helper)
    assert err.value.reason == "template"
    assert payload["unique_id"] in str(err.value) and "float * 2" in str(err.value)

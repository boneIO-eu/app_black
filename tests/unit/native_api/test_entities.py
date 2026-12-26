"""Entities and their devices, described from the discovery payloads the controller really builds."""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from boneio.core.native_api.entities import (
    PLATFORMS,
    Skipped,
    controller_device,
    describe,
    parse_discovery_topic,
)
from boneio.integration import homeassistant
from boneio.version import __version__

from .conftest import load_test_server, make_helper


def _recorder(helper):
    """A manager whose message bus keeps every discovery payload: (platform, object id, payload)."""
    found: list[tuple[str, str, dict[str, Any]]] = []

    def send_message(topic, payload, retain=False, qos=0):
        parsed = parse_discovery_topic(topic, helper.ha_discovery_prefix, helper.serial_number)
        if parsed and payload:
            found.append((*parsed, payload))

    bus = SimpleNamespace(send_message=send_message)
    manager = SimpleNamespace(
        config_helper=helper, _message_bus=bus, event_bus=MagicMock(), append_task=lambda *a, **k: None,
    )
    return manager, found


def test_every_shape_is_described_or_skipped_for_a_reason(catalogue, helper):
    skipped = {}
    for name, (platform, payload) in catalogue.items():
        try:
            describe(platform, payload, helper)
        except Skipped as err:
            skipped[name] = err.reason
    assert skipped == {"modbus_text": "platform", "remote_output": "remote"}


def test_every_builder_is_in_the_catalogue_or_refused(helper):
    server = load_test_server()
    called = set()

    def watch(frame, event, arg):
        code = frame.f_code
        if event == "call" and code.co_filename == homeassistant.__file__ and code.co_name.endswith("_message"):
            called.add(code.co_name)

    sys.setprofile(watch)
    try:
        server.profile(helper)
    finally:
        sys.setprofile(None)

    builders = {n for n in dir(homeassistant) if n.endswith("_message") and not n.startswith("_")}
    assert called - {"ha_availabilty_message", "_modbus_heat_pump_message", "_ha_controller_alarm_message"} == server.USED_BUILDERS
    # The base every builder calls, and one nothing in the controller calls.
    assert builders - server.USED_BUILDERS == {"ha_availabilty_message", "ha_sensor_availabilty_message"}


def test_the_platform_comes_from_the_topic_not_the_entity_id(catalogue, helper):
    platform, payload = catalogue["modbus_binary"]
    assert payload["default_entity_id"].startswith("number.")
    assert describe(platform, payload, helper).platform == "binary_sensor"


def test_a_platform_outside_the_protocol_is_skipped(catalogue, helper):
    platform, payload = catalogue["modbus_text"]
    assert platform not in PLATFORMS
    with pytest.raises(Skipped) as err:
        describe(platform, payload, helper)
    assert err.value.reason == "platform"


def test_a_payload_without_its_metadata_or_id_is_unmarked(catalogue, helper):
    platform, payload = catalogue["switch_output"]
    for broken in ({k: v for k, v in payload.items() if k != "_boneio"},
                   {k: v for k, v in payload.items() if k != "unique_id"}):
        with pytest.raises(Skipped) as err:
            describe(platform, broken, helper)
        assert err.value.reason == "unmarked"


def test_a_dimmable_light_and_a_tilting_cover_say_so(catalogue, helper):
    assert describe(*catalogue["led_output"], helper).public["brightness"] is True
    assert describe(*catalogue["light_output"], helper).public["brightness"] is False
    tilting = describe(*catalogue["cover_tilt"], helper).public
    assert (tilting["position"], tilting["tilt"]) == (True, True)
    plain = describe(*catalogue["cover"], helper).public
    assert (plain["position"], plain["tilt"]) == (True, False)
    gate = describe(*catalogue["gate"], helper).public
    assert (gate["position"], gate["tilt"]) == (False, False)


def test_optional_fields_are_present_only_when_the_entity_has_them(catalogue, helper):
    temp = describe(*catalogue["temp"], helper).public
    assert temp["device_class"] == "temperature" and temp["unit"] == "°C"
    assert temp["state_class"] == "measurement" and temp["entity_category"] == "diagnostic"
    assert "icon" not in temp
    switch = describe(*catalogue["switch_output"], helper).public
    assert not {"device_class", "unit", "state_class", "entity_category", "icon"} & set(switch)
    assert all(v is not None for k, v in switch.items() if k not in ("area", "name"))


def test_platform_fields(catalogue, helper):
    number = describe(*catalogue["modbus_number"], helper).public
    assert (number["min"], number["max"], number["mode"]) == (5.0, 60.0, "box")
    assert describe(*catalogue["irrigation_source"], helper).public["options"] == ["well", "mains"]
    assert describe(*catalogue["event_input"], helper).public["event_types"] == [
        "single", "double", "long", "double_then_long",
    ]
    climate = describe(*catalogue["climate"], helper).public
    assert (climate["modes"], climate["min_temp"], climate["max_temp"], climate["temp_step"]) == (
        ["off", "heat"], 5.0, 30.0, 0.5,
    )
    heater = describe(*catalogue["modbus_water_heater"], helper).public
    assert heater["modes"] == ["off", "heat_pump"] and "temp_step" not in heater
    group = describe(*catalogue["group_light"], helper).public
    assert group["members"] == ["boneio_blk_test01_outputout1", "boneio_blk_test01_outputout2"]


def test_an_input_is_on_the_controller_unless_it_has_an_area(catalogue, helper):
    plain = describe(*catalogue["event_input"], helper)
    assert plain.device == controller_device(helper) and plain.public["device"] == "blk_test01"
    with_area = describe(*catalogue["binary_input_area"], helper)
    assert with_area.device == {
        "id": "blk_test01_input_in2", "name": "Window", "kind": "child", "parent": "blk_test01", "area": "salon",
    }
    assert with_area.public["area"] == "salon"


def test_an_area_the_configuration_does_not_have_is_no_area(catalogue, helper):
    helper.set_areas([{"id": "hall", "name": "Hall"}])
    window = describe(*catalogue["binary_input_area"], helper)
    assert window.public["area"] is None
    # An input is on the controller unless it has an area, and it has none now.
    assert window.device == controller_device(helper)


def test_an_output_and_its_duration_share_one_child_device(catalogue, helper):
    output = describe(*catalogue["switch_output"], helper)
    duration = describe(*catalogue["duration"], helper)
    assert output.device["id"] == duration.device["id"] == "blk_test01_output_out1"
    # The child is named after its main entity, whose id is the shorter.
    assert duration.id.startswith(output.id)
    assert output.device["name"] == "Out 1"


def test_templates_groups_and_irrigation_have_a_device_of_their_own(catalogue, helper):
    assert describe(*catalogue["gate"], helper).device["id"] == "blk_test01_template_gate1"
    alarm = describe(*catalogue["alarm"], helper).device
    assert alarm == describe(*catalogue["alarm_lock"], helper).device | {"name": alarm["name"]}
    assert alarm["id"] == "blk_test01_template_alarm1"
    assert describe(*catalogue["group_switch"], helper).device["id"] == "blk_test01_group_g2"
    ids = {describe(*catalogue[n], helper).device["id"] for n in catalogue if n.startswith("irrigation_")}
    assert ids == {"blk_test01_irrigation_garden"}


def test_the_rest_lies_on_the_controller(catalogue, helper):
    for name in ("adc", "temp", "ina", "cpu", "sun", "sun_up", "energy", "schedule_switch", "schedule_sensor",
                 "update", "migration", "security", "security_event", "supply", "overheat", "virtual_switch"):
        entity = describe(*catalogue[name], helper)
        assert entity.device == controller_device(helper), name
        assert entity.via is None and entity.availability == ()


def test_a_modbus_device_is_a_via_device_whose_id_carries_the_serial(catalogue, helper):
    e = describe(*catalogue["modbus_sensor"], helper)
    assert e.device["id"] == "blk_test01_modbus_sdm" and e.device["kind"] == "via"
    assert e.device["parent"] == "blk_test01" and e.via is None
    assert e.public["dynamic"] is True and e.public["source"] == "modbus"
    assert e.availability == ("boneio/blk_test01/modbus/sdm/state",)


def test_every_entity_of_a_modbus_device_describes_one_via_device(helper):
    """Builders disagree on the device block (the controller's model, an area in the name), the device does not."""
    manager, found = _recorder(helper)
    from boneio.modbus.coordinator import ModbusCoordinator

    coordinator = ModbusCoordinator(
        modbus=MagicMock(), address="1", model="lg-therma-v-r290", sensors_filters={}, manager=manager,
        id="lg", name="Heat pump", area="salon",
    )
    coordinator._send_discovery_for_all_registers()
    devices = [describe(platform, payload, helper).device for platform, _, payload in found]
    assert len(found) > 50
    base = {"id": "blk_test01_modbus_lg", "name": "Heat pump", "kind": "via", "parent": "blk_test01", "area": "salon"}
    assert all({k: d[k] for k in base} == base for d in devices), {d["name"] for d in devices}
    # Model and maker come only from the device's own block, so they never contradict.
    assert {(d.get("model"), d.get("manufacturer")) for d in devices} - {(None, None)} == {("LG Therma V R290", "LG")}
    assert not any("serial" in d for d in devices)


def test_a_can_slave_output_is_a_child_of_the_slave(catalogue, helper):
    e = describe(*catalogue["can_output_led"], helper)
    assert e.device == {
        "id": "blk_test01_can_s1_led1", "name": "Desk lamp", "kind": "child", "parent": "blk_test01_can_s1",
        "area": None,
    }
    assert e.via == {
        "id": "blk_test01_can_s1", "name": "Garage controller", "kind": "via", "parent": "blk_test01",
        "area": None, "model": "boneIO Black", "manufacturer": "boneIO", "sw_version": "1.7.0",
    }
    assert e.availability == ("boneio/blk_test01/can/0000abcd/state",)
    assert describe(*catalogue["can_cover_tilt"], helper).via == e.via


def test_a_can_slave_input_lies_on_the_slave(catalogue, helper):
    e = describe(*catalogue["can_slave_input"], helper)
    slave = describe(*catalogue["can_output_led"], helper).via
    assert e.device["id"] == slave["id"] and e.device["name"] == slave["name"] and e.via is None


def test_an_input_on_a_can_input_module_lies_on_the_module(catalogue, helper):
    e = describe(*catalogue["can_module_input"], helper)
    assert e.device == {"id": "blk_test01_can_cim1", "name": "cim1", "kind": "via", "parent": "blk_test01",
                        "area": None}
    assert e.public["source"] == "can" and e.public["dynamic"] is True
    assert e.availability == ("boneio/blk_test01/can/0000c1a0/state",)


def test_a_dimmable_light_on_a_remote_can_device_lies_under_it(catalogue, helper):
    e = describe(*catalogue["led_remote"], helper)
    assert e.device["id"] == "blk_test01_can_mod1_lamp" and e.via["id"] == "blk_test01_can_mod1"


def test_an_alarm_never_carries_its_code(catalogue, helper):
    e = describe(*catalogue["alarm"], helper)
    assert "REMOTE_CODE" not in json.dumps(e.public)
    assert (e.public["code_required"], e.public["code_arm_required"], e.public["code_disarm_required"]) == (
        True, True, True,
    )
    assert e.public["supported_features"] == ["arm_home", "arm_away", "arm_night", "trigger"]


def test_every_entity_id_carries_the_serial(catalogue, helper):
    for name, (platform, payload) in catalogue.items():
        if platform not in PLATFORMS or payload["_boneio"]["source"] == "remote":
            continue
        e = describe(platform, payload, helper)
        assert "blk_test01" in e.id, name
        assert e.device["id"].startswith("blk_test01"), name


def test_two_controllers_never_share_an_entity_or_device_id():
    seen: dict[str, set[str]] = {}
    for serial in ("blk_a", "blk_b"):
        helper = make_helper(serial)
        ids = set()
        for platform, _, payload in load_test_server().profile(helper).values():
            try:
                e = describe(platform, payload, helper)
            except Skipped:
                continue
            ids |= {e.id, e.device["id"], *([e.via["id"]] if e.via else [])}
        seen[serial] = ids
    assert seen["blk_a"] and not seen["blk_a"] & seen["blk_b"]


def test_in_child_device_mode_a_nameless_entity_takes_its_device_s_name():
    helper = make_helper(ha_child_devices=True)
    catalogue = load_test_server().profile(helper)
    platform, _, payload = catalogue["switch_output"]
    assert payload["name"] is None
    e = describe(platform, payload, helper)
    assert e.public["name"] == e.device["name"] == "Out 1"


def test_the_controller_device_says_what_it_knows(helper):
    assert controller_device(helper) == {
        "id": "blk_test01", "name": "black", "kind": "controller", "parent": None, "area": None,
        "model": "boneIO Black", "sw_version": __version__,
    }
    known = make_helper(network_info={"mac": "8c:1f:64:a2:b3:c4"})
    assert controller_device(known)["serial"] == known.real_serial == "blka2b3c4"


def test_describe_keeps_its_own_copy(catalogue, helper):
    platform, payload = catalogue["cover_tilt"]
    e = describe(platform, payload, helper)
    payload["name"] = "Changed"
    assert e.config["name"] == "Kitchen blind"


def test_a_foreign_discovery_topic_is_not_ours(helper):
    assert parse_discovery_topic("homeassistant/switch/blk_other/x/config", "homeassistant", "blk_test01") is None
    assert parse_discovery_topic("homeassistant/switch/blk_test01/x/state", "homeassistant", "blk_test01") is None
    assert parse_discovery_topic("other/switch/blk_test01/x/config", "homeassistant", "blk_test01") is None
    assert parse_discovery_topic("homeassistant/switch/blk_test01/x/config", "homeassistant", "blk_test01") == (
        "switch", "x",
    )


def test_the_doc_snapshot_is_what_describe_makes(catalogue, helper, doc_examples):
    snapshot = doc_examples["snapshot"]
    devices = {d["id"]: d for d in snapshot["devices"]}
    documented = {e["id"]: e for e in snapshot["entities"]}
    for name in ("cover_tilt", "can_output_led"):
        e = describe(*catalogue[name], helper)
        expected = {k: v for k, v in documented[e.id].items() if k not in ("state", "available")}
        assert e.public == expected
        assert e.device == devices[e.device["id"]]
        if e.via:
            assert e.via == devices[e.via["id"]]
    assert set(controller_device(helper)) == set(devices["blk_test01"]) - {"serial"}


async def test_every_entity_of_a_real_lg_coordinator_is_described(helper, monkeypatch):
    monkeypatch.setenv("BONEIO_DEV", "1")
    monkeypatch.setenv("BONEIO_MODBUS_SIM", "1")
    from boneio.modbus.client import Modbus
    from boneio.modbus.coordinator import ModbusCoordinator
    from boneio.modbus.simulator import SimulatedClient

    modbus = Modbus(port="/dev/sim", timeout=0.1, inter_device_delay=0)
    assert isinstance(modbus.client, SimulatedClient)
    manager, found = _recorder(helper)
    coordinator = ModbusCoordinator(
        modbus=modbus, address="1", model="lg-therma-v-r290", sensors_filters={}, manager=manager, id="lg", name="LG",
    )
    modbus.client.add_device(1, coordinator._definition)

    await coordinator.async_update(timestamp=1.0)

    assert {platform for platform, _, _ in found} >= {"sensor", "binary_sensor", "number", "select", "switch",
                                                       "button", "climate", "water_heater"}
    for platform, object_id, payload in found:
        try:
            describe(platform, payload, helper)
        except Skipped as err:
            assert (platform, err.reason) == ("text_sensor", "platform"), object_id

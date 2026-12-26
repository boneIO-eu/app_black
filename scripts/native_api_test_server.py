#!/usr/bin/env python3
"""A boneIO Black without hardware, for trying the native API.

``profile`` is every kind of entity a controller announces, each built by the
code that announces it on a real controller: the discovery builders, called as
the managers call them, and the managers' own announcing code where it adds to
what a builder makes (inputs, CAN devices, Modbus devices).

``build`` puts it behind the controller's own application, socket, native API
bus and key store; only the controller behind the bus is a stand-in. Run it,
one process per controller, each with its own serial and port::

    python scripts/native_api_test_server.py --serial blk_test01 --port 8701

It prints a key of the kind ``integration`` for that instance, and serves on
127.0.0.1 only, without TLS. Its outputs, groups, covers and input with an
area can be moved between areas and areas renamed, as on a controller: the
change is written to ``config.yaml`` in the instance's working directory.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import secrets
import signal
import sys
import tempfile
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

# The package of this checkout, not one installed elsewhere.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from boneio.const import BINARY_SENSOR, EVENT_ENTITY, PAUSE, VIRTUAL_SWITCH
from boneio.core.auth.api_keys import ApiKeyStore, KeyScope
from boneio.core.auth.models import Role
from boneio.core.auth.store import USERS_FILENAME, UserStore
from boneio.core.cause import caused
from boneio.core.config.config_helper import ConfigHelper
from boneio.core.config.yaml_util import load_yaml_file
from boneio.core.manager.can_slave_ha import CANSlaveEntities, slave_device
from boneio.core.manager.inputs import InputManager
from boneio.core.manager.outputs import _remote_meta
from boneio.core.messaging.dispatch import PRIVATE_META_KEY
from boneio.hardware.can.description import DescribedCover, DescribedOutput, SlaveDescription
from boneio.integration.homeassistant import (
    ha_adc_sensor_availabilty_message,
    ha_alarm_code_lock_message,
    ha_alarm_panel_availability_message,
    ha_climate_availability_message,
    ha_cover_availabilty_message,
    ha_cover_with_tilt_availabilty_message,
    ha_gate_cover_availability_message,
    ha_group_availabilty_message,
    ha_irrigation_button_message,
    ha_irrigation_event_message,
    ha_irrigation_main_switch_message,
    ha_irrigation_number_message,
    ha_irrigation_select_message,
    ha_irrigation_switch_message,
    ha_irrigation_timestamp_sensor_message,
    ha_irrigation_valve_message,
    ha_led_availabilty_message,
    ha_light_availabilty_message,
    ha_migration_alert_availability_message,
    ha_output_duration_number_message,
    ha_overheat_alert_availability_message,
    ha_schedule_sensor_message,
    ha_schedule_switch_message,
    ha_security_alert_availability_message,
    ha_security_event_message,
    ha_sensor_ina_availabilty_message,
    ha_sensor_system_availabilty_message,
    ha_sensor_temp_availabilty_message,
    ha_sun_binary_sensor_message,
    ha_supply_alert_availability_message,
    ha_sun_sensor_message,
    ha_switch_availabilty_message,
    ha_update_availability_message,
    ha_valve_availabilty_message,
    ha_virtual_energy_sensor_availabilty_message,
)
from boneio.modbus.coordinator import ModbusCoordinator
from boneio.version import __version__

if TYPE_CHECKING:
    from fastapi import FastAPI

    from boneio.core.messaging.composite import CompositeMessageBus
    from boneio.core.native_api.bus import NativeApiBus

_LOGGER = logging.getLogger("native_api_test_server")

#: The discovery builders ``profile`` calls, directly or through the code that
#: announces with them. The two left out make no entity of their own:
#: ``ha_availabilty_message`` is the base of all the others, and nothing in the
#: controller calls ``ha_sensor_availabilty_message``.
USED_BUILDERS = frozenset({
    "ha_adc_sensor_availabilty_message",
    "ha_alarm_code_lock_message",
    "ha_alarm_panel_availability_message",
    "ha_button_availabilty_message",
    "ha_climate_availability_message",
    "ha_cover_availabilty_message",
    "ha_cover_with_tilt_availabilty_message",
    "ha_event_availabilty_message",
    "ha_binary_sensor_availabilty_message",
    "ha_gate_cover_availability_message",
    "ha_group_availabilty_message",
    "ha_irrigation_button_message",
    "ha_irrigation_event_message",
    "ha_irrigation_main_switch_message",
    "ha_irrigation_number_message",
    "ha_irrigation_select_message",
    "ha_irrigation_switch_message",
    "ha_irrigation_timestamp_sensor_message",
    "ha_irrigation_valve_message",
    "ha_led_availabilty_message",
    "ha_light_availabilty_message",
    "ha_migration_alert_availability_message",
    "ha_output_duration_number_message",
    "ha_schedule_sensor_message",
    "ha_schedule_switch_message",
    "ha_security_alert_availability_message",
    "ha_security_event_message",
    "ha_supply_alert_availability_message",
    "ha_overheat_alert_availability_message",
    "ha_sensor_ina_availabilty_message",
    "ha_sensor_system_availabilty_message",
    "ha_sensor_temp_availabilty_message",
    "ha_sun_binary_sensor_message",
    "ha_sun_sensor_message",
    "ha_switch_availabilty_message",
    "ha_update_availability_message",
    "ha_valve_availabilty_message",
    "ha_virtual_energy_sensor_availabilty_message",
    "modbus_availabilty_message",
    "modbus_button_availabilty_message",
    "modbus_climate_availability_message",
    "modbus_numeric_availabilty_message",
    "modbus_polling_switch_message",
    "modbus_select_availabilty_message",
    "modbus_sensor_availabilty_message",
    "modbus_water_heater_availability_message",
})

#: Modbus devices of the profile: (device id, definition). The heat pump has
#: every writable kind of entity; the meter rounds its readings; the
#: recuperator has a text sensor.
MODBUS_DEVICES = (("sdm", "sdm630"), ("lg", "lg-therma-v-r290"), ("airpack", "thessla"))

#: Entity of a Modbus device per profile name: (platform, object id).
MODBUS_PICKS = {
    "modbus_sensor": ("sensor", "sdm_voltagephase1"),
    "modbus_polling": ("switch", "lg_polling"),
    "modbus_climate": ("climate", "lg_heat_pump"),
    "modbus_water_heater": ("water_heater", "lg_dhw"),
    "modbus_button": ("button", "lg_startdhwdisinfection"),
    "modbus_select": ("select", "lg_operatingmode"),
    "modbus_number": ("number", "lg_heatingsetpoint"),
    "modbus_switch": ("switch", "lg_heatingcooling"),
    "modbus_binary": ("binary_sensor", "lg_compressor"),
    "modbus_text": ("text_sensor", "airpack_specialfunction"),
}


class _Announcer:
    """Stands in for the manager: keeps what is announced instead of sending it."""

    def __init__(self, helper: ConfigHelper) -> None:
        self.config_helper = helper
        self._config_helper = helper
        self.announced: list[tuple[str, str, dict[str, Any]]] = []
        self.sent: list[tuple[str, Any]] = []
        self._message_bus = self
        self.event_bus = MagicMock()

    def publish_ha_discovery(self, id: str, ha_type: str, payload: dict[str, Any]) -> None:
        self.announced.append((ha_type, id, payload))

    def send_message(self, topic: str, payload: Any, retain: bool = False, qos: int = 0) -> None:
        self.sent.append((topic, payload))

    def append_task(self, *args: Any, **kwargs: Any) -> None:
        """A coordinator schedules its polling here; the profile polls nothing."""

    def last(self) -> tuple[str, str, dict[str, Any]]:
        return self.announced[-1]


def _modbus_entities(helper: ConfigHelper) -> dict[str, tuple[str, str, dict[str, Any]]]:
    """The entities each Modbus device of the profile announces, as its coordinator announces them."""
    announcer = _Announcer(helper)
    for device_id, model in MODBUS_DEVICES:
        coordinator = ModbusCoordinator(
            modbus=MagicMock(), address="1", model=model, sensors_filters={},
            manager=announcer, id=device_id, name=model.upper(),
        )
        coordinator._send_discovery_for_all_registers()
    announced = {
        (topic.split("/")[1], topic.split("/")[3]): payload
        for topic, payload in announcer.sent
        if topic.endswith("/config")
    }
    return {name: (*pick, announced[pick]) for name, pick in MODBUS_PICKS.items()}


#: The areas the stand-in starts with, and the area of each item a client may
#: move, by (source, id): what ``profile`` announces and ``config.yaml`` holds.
_AREA_LIST = [{"id": "salon", "name": "Salon"}]
_AREAS: dict[tuple[str, str], str | None] = {
    ("output", "out1"): None, ("output", "out2"): "salon", ("output", "out3"): None, ("output", "out4"): None,
    ("group", "g1"): None, ("group", "g2"): None, ("cover", "c1"): None, ("cover", "c2"): "salon",
    ("input", "in2"): "salon",
}
#: The configuration section each source's entries are in; the input is a binary sensor.
_SECTIONS = {"output": "output", "group": "output_group", "cover": "cover", "input": "binary_sensor"}


def _config_text() -> str:
    """``config.yaml`` of the stand-in: its areas, and an entry with the id and area of every item in ``_AREAS``."""
    lines = ["web:", "  port: 8090", "areas:"]
    lines += [line for area in _AREA_LIST for line in (f"- id: {area['id']}", f"  name: {area['name']}")]
    for source, section in _SECTIONS.items():
        lines.append(f"{section}:")
        for (item_source, item_id), area in _AREAS.items():
            if item_source == source:
                lines += [f"- id: {item_id}"] + ([f"  area: {area}"] if area else [])
    return "\n".join(lines) + "\n"


def profile(
    helper: ConfigHelper, areas: dict[tuple[str, str], str | None] = _AREAS,
) -> dict[str, tuple[str, str, dict[str, Any]]]:
    """Every kind of entity a controller announces: name -> (platform, object id, discovery payload).

    ``areas`` holds the area of each item a client may move.
    """
    prefix = helper.topic_prefix
    uid = prefix.replace("/", "_")
    out: dict[str, tuple[str, str, dict[str, Any]]] = {}

    def add(name: str, platform: str, object_id: str, payload: dict[str, Any]) -> None:
        out[name] = (platform, object_id, payload)

    # Outputs, as OutputManager announces them.
    switch = ha_switch_availabilty_message(id="out1", name="Out 1", config_helper=helper, area=areas["output", "out1"])
    add("switch_output", "switch", "out1", switch)
    add("light_output", "light", "out2",
        ha_light_availabilty_message(id="out2", name="Hall light", config_helper=helper, area=areas["output", "out2"]))
    add("led_output", "light", "out3",
        ha_led_availabilty_message(id="out3", name="Strip", config_helper=helper, area=areas["output", "out3"]))
    add("valve_output", "valve", "out4",
        ha_valve_availabilty_message(id="out4", name="Garden valve", config_helper=helper,
                                     area=areas["output", "out4"]))
    add("duration", "number", "out1_duration", ha_output_duration_number_message(
        id="out1", name="Out 1 Duration", min_val=1, max_val=3600, unit="s", config_helper=helper,
        output_discovery_payload=switch, area=areas["output", "out1"],
    ))
    # A dimmable light on a remote CAN device, and a relay on an ESPHome device: remote outputs.
    led_remote = ha_led_availabilty_message(
        id="lamp", name="Lamp", config_helper=helper, area=None, brightness_scale=255,
    )
    _remote_meta(led_remote, "lamp", SimpleNamespace(remote_source="can", device_id="mod1"))
    add("led_remote", "light", "lamp", led_remote)
    remote_output = ha_switch_availabilty_message(id="esp_relay", name="ESP relay", config_helper=helper, area=None)
    _remote_meta(remote_output, "esp_relay", SimpleNamespace(remote_source="esphome_api", device_id="esp1"))
    add("remote_output", "switch", "esp_relay", remote_output)

    members = [f"{uid}_outputout1", f"{uid}_outputout2"]
    add("group_light", "light", "g1", ha_group_availabilty_message(
        id="g1", name="All lights", config_helper=helper, output_type="light", area=areas["group", "g1"],
        member_unique_ids=members,
    ))
    add("group_switch", "switch", "g2", ha_group_availabilty_message(
        id="g2", name="All relays", config_helper=helper, output_type="switch", area=areas["group", "g2"],
        member_unique_ids=members,
    ))
    virtual = ha_switch_availabilty_message(
        id="away", name="Away", config_helper=helper, device_type=VIRTUAL_SWITCH, area=None,
    )
    virtual["icon"] = "mdi:home-export-outline"
    add("virtual_switch", "switch", "away", virtual)

    # Inputs, as InputManager announces them: on this controller, with an
    # area, on a CAN input module and on a slave boneIO Black.
    announcer = _Announcer(helper)
    inputs = SimpleNamespace(_manager=announcer)
    for name, kwargs in (
        ("event_input", {"ha_type": EVENT_ENTITY, "input_id": "in1", "name": "Hall button",
                         "mqtt_sequences": {"double_then_long": True}}),
        ("binary_input_area", {"ha_type": BINARY_SENSOR, "input_id": "in2", "name": "Window",
                               "device_class": "window", "area": areas["input", "in2"]}),
        ("can_module_input", {"ha_type": EVENT_ENTITY, "input_id": "cim1_in1", "name": "Porch button",
                              "extra_availability_topic": f"{prefix}/can/0000c1a0/state",
                              "remote_device": "cim1", "remote_source": "can"}),
        ("can_slave_input", {"ha_type": BINARY_SENSOR, "input_id": "s1_in1", "name": "Garage door",
                             "device_class": "door",
                             "extra_availability_topic": f"{prefix}/can/0000abcd/state",
                             "ha_device": slave_device(prefix, SimpleNamespace(name="Garage controller"),
                                                       "0000abcd"),
                             "remote_device": "s1", "remote_source": "can"}),
    ):
        InputManager._publish_input_ha_discovery(inputs, **kwargs)
        ha_type, object_id, payload = announcer.last()
        add(name, ha_type, object_id, payload)

    # Covers, as CoverManager announces them, and a slave boneIO Black's outputs and cover.
    add("cover", "cover", "c1", ha_cover_availabilty_message(
        id="c1", name="Garage blind", config_helper=helper, device_class="shutter", area=areas["cover", "c1"],
    ))
    add("cover_tilt", "cover", "c2", ha_cover_with_tilt_availabilty_message(
        id="c2", name="Kitchen blind", config_helper=helper, device_class="blind", area=areas["cover", "c2"],
    ))
    announcer = _Announcer(helper)
    CANSlaveEntities(announcer).publish(
        SimpleNamespace(id="s1", name="Garage controller"),
        "0000abcd",
        SlaveDescription(
            outputs=(DescribedOutput(index=0, id="led1", name="Desk lamp", type="led"),),
            covers=(DescribedCover(index=0, id="blind", name="Office blind", device_class="blind", tilt=True),),
        ),
        "1.7.0",
    )
    for ha_type, object_id, payload in announcer.announced:
        add("can_cover_tilt" if ha_type == "cover" else "can_output_led", ha_type, object_id, payload)

    # Templates, as TemplateManager announces them.
    add("gate", "cover", "gate1", ha_gate_cover_availability_message(
        id="gate1", name="Gate", device_class="gate", config_helper=helper, area=None,
    ))
    add("climate", "climate", "th1", ha_climate_availability_message(
        id="th1", name="Bathroom", config_helper=helper, modes=["off", "heat"], min_temp=5.0, max_temp=30.0,
        area="salon",
    ))
    add("alarm", "alarm_control_panel", "alarm1", ha_alarm_panel_availability_message(
        id="alarm1", name="House", config_helper=helper, code="REMOTE_CODE", code_arm_required=True, area=None,
    ))
    add("alarm_lock", "binary_sensor", "alarm1_code_lock", ha_alarm_code_lock_message(
        id="alarm1", name="House", config_helper=helper, area=None,
    ))

    # The controller's own entities.
    add("update", "update", "firmware",
        ha_update_availability_message(id="firmware", name="Update", config_helper=helper))
    add("migration", "binary_sensor", "migration_alert",
        ha_migration_alert_availability_message(config_helper=helper))
    add("security", "binary_sensor", "security_alert",
        ha_security_alert_availability_message(config_helper=helper))
    add("security_event", "event", "security_event", ha_security_event_message(config_helper=helper))
    add("supply", "binary_sensor", "supply_alert",
        ha_supply_alert_availability_message(config_helper=helper))
    add("overheat", "binary_sensor", "overheat_alert",
        ha_overheat_alert_availability_message(config_helper=helper))

    # Sensors, as SensorManager announces them.
    add("adc", "sensor", "adc1",
        ha_adc_sensor_availabilty_message(id="adc1", name="Tank level", config_helper=helper, area=None))
    add("temp", "sensor", "temp1", ha_sensor_temp_availabilty_message(
        id="temp1", name="Board temperature", config_helper=helper, unit_of_measurement="°C",
    ))
    add("ina", "sensor", "ina_voltage", ha_sensor_ina_availabilty_message(
        id="ina_voltage", name="Supply voltage", config_helper=helper, unit_of_measurement="V",
        device_class="voltage",
    ))
    add("cpu", "sensor", "cpu_usage", ha_sensor_system_availabilty_message(
        id="cpu_usage", name="CPU usage", config_helper=helper, unit_of_measurement="%", icon="mdi:cpu-64-bit",
    ))
    add("sun", "sensor", "sun_elevation", ha_sun_sensor_message(
        id="sun_elevation", name="Sun elevation", config_helper=helper, unit_of_measurement="°",
        state_class="measurement", icon="mdi:weather-sunset-up",
    ))
    add("sun_up", "binary_sensor", "sun_above_horizon", ha_sun_binary_sensor_message(
        id="sun_above_horizon", name="Sun above horizon", config_helper=helper, icon="mdi:white-balance-sunny",
    ))
    add("energy", "sensor", "heater_power", ha_virtual_energy_sensor_availabilty_message(
        id="heater_power", name="Heater Power", config_helper=helper, unit_of_measurement="W",
        device_class="power", state_class="measurement", area=None, output_discovery_payload=None,
    ))

    # A schedule, as the scheduler announces it.
    add("schedule_switch", "switch", "morning",
        ha_schedule_switch_message(id="morning", name="Morning", config_helper=helper))
    add("schedule_sensor", "sensor", "morning_next_fire", ha_schedule_sensor_message(
        id="morning", name="Morning", suffix="next_fire", key="next_fire", config_helper=helper,
        device_class="timestamp", icon="mdi:clock-outline",
    ))

    # An irrigation controller, as IrrigationManager announces it.
    add("irrigation_main", "switch", "garden", ha_irrigation_main_switch_message("garden", "Garden", helper))
    add("irrigation_switch", "switch", "garden_standby", ha_irrigation_switch_message(
        "garden", "Garden", suffix="standby", name="Garden Standby", config_helper=helper,
    ))
    add("irrigation_number", "number", "garden_multiplier", ha_irrigation_number_message(
        "garden", "Garden", suffix="multiplier", name="Garden Multiplier", min_val=0.1, max_val=5.0, step=0.1,
        unit="x", config_helper=helper,
    ))
    add("irrigation_button", "button", "garden_pause", ha_irrigation_button_message(
        "garden", "Garden", suffix="pause", name="Garden Pause", payload_press=PAUSE, config_helper=helper,
    ))
    add("irrigation_valve", "valve", "garden_zone_lawn", ha_irrigation_valve_message(
        "garden", "Garden", suffix="zone/lawn", name="Garden Lawn", config_helper=helper,
    ))
    add("irrigation_next", "sensor", "garden_next_run_time", ha_irrigation_timestamp_sensor_message(
        "garden", "Garden", suffix="next_run_time", name="Garden Next Run", config_helper=helper,
        icon="mdi:calendar-clock",
    ))
    add("irrigation_source", "select", "garden_water_source", ha_irrigation_select_message(
        "garden", "Garden", options=["well", "mains"], config_helper=helper,
    ))
    add("irrigation_event", "event", "garden_event", ha_irrigation_event_message("garden", "Garden", helper))

    out.update(_modbus_entities(helper))
    return out


#: The stand-in's outputs and covers as they start: what ``initial_states``
#: publishes and ``FakeController`` changes. A cover without "tilt" has no
#: slats; one without "position" is a gate.
_OUTPUTS: dict[str, dict[str, Any]] = {
    "out1": {"state": "OFF"},
    "out2": {"state": "ON"},
    "out3": {"state": "ON", "brightness": 32768},
    "out4": {"state": "OFF"},
    "lamp": {"state": "OFF", "brightness": 0},
}
_CAN_OUTPUTS: dict[str, dict[str, Any]] = {"can_s1_led1": {"state": "OFF", "brightness": 0}}
_GROUPS: dict[str, dict[str, Any]] = {"g1": {"state": "OFF"}, "g2": {"state": "OFF"}}
_COVERS: dict[str, dict[str, Any]] = {
    "c1": {"position": 0},
    "c2": {"position": 40, "tilt": 70},
    "gate1": {},
}
_CAN_COVERS: dict[str, dict[str, Any]] = {"can_s1_blind": {"position": 0, "tilt": 0}}
#: The Modbus meter's block, as its coordinator publishes it after a read.
_METER = {"voltage_phase1": 230.456, "voltage_phase2": 229.8, "voltage_phase3": 231.2, "frequency": 50.0}
#: How much a cover's slats turn on one TILT_STEP_* command, in percent.
_TILT_STEP = 10


def _cover_messages(topic: str, cover: dict[str, Any]) -> list[tuple[str, Any]]:
    """A cover's state as a cover publishes it: the state, then position (and tilt) as JSON."""
    if "position" not in cover:
        return [(f"{topic}/state", cover.get("state", "closed"))]
    state = cover.get("state") or ("closed" if cover["position"] == 0 else "open")
    return [(f"{topic}/state", state), (f"{topic}/pos", json.dumps({k: v for k, v in cover.items() if k != "state"}))]


def initial_states(helper: ConfigHelper) -> list[tuple[str, Any]]:
    """What a controller of ``profile`` publishes retained once it runs: (topic, payload), in that order."""
    p = helper.topic_prefix
    states: list[tuple[str, Any]] = [(f"{p}/output/{i}", dict(v)) for i, v in _OUTPUTS.items()]
    states += [(f"{p}/can_output/{i}", json.dumps(v)) for i, v in _CAN_OUTPUTS.items()]
    states += [(f"{p}/group/{i}", dict(v)) for i, v in _GROUPS.items()]
    for cover_id, cover in _COVERS.items():
        states += _cover_messages(f"{p}/cover/{cover_id}", cover)
    for cover_id, cover in _CAN_COVERS.items():
        states += _cover_messages(f"{p}/can_cover/{cover_id}", cover)
    states += [
        (f"{p}/output/out1/duration", {"value": 60}),
        (f"{p}/virtual_switch/away", {"state": "OFF"}),
        (f"{p}/input/in2", "released"),
        (f"{p}/input/s1_in1", "released"),
        (f"{p}/can/0000abcd/state", "online"),
        (f"{p}/can/0000c1a0/state", "online"),
        (f"{p}/cover/gate1/attributes", {"last_action": "close"}),
        (f"{p}/climate/th1", {"mode": "heat", "target_temperature": 21.0, "current_temperature": 20.4,
                              "action": "heating"}),
        (f"{p}/alarm/alarm1/state", "disarmed"),
        (f"{p}/alarm/alarm1/attributes", {"zones": []}),
        (f"{p}/alarm/alarm1/code_lock", "OFF"),
        (f"{p}/update/state", {
            "installed_version": __version__, "latest_version": __version__, "title": "boneIO Black Firmware",
            "release_url": "", "release_summary": "", "entity_picture": "http://boneio.eu/logo_fb_circle.png",
            "in_progress": False, "update_percentage": None,
        }),
        (f"{p}/migration/state", {"state": "OFF"}),
        (f"{p}/security/state", {"state": "OFF"}),
        (f"{p}/supply/state", {"state": "OFF"}),
        (f"{p}/overheat/state", {"state": "OFF"}),
        (f"{p}/adc/adc1", str(1.25)),
        (f"{p}/sensor/temp1", {"state": 41.2}),
        (f"{p}/sensor/ina_voltage", {"state": 24.1}),
        (f"{p}/sensor/cpu_usage", {"state": 12.5, "load_1m": 0.4}),
        (f"{p}/sensor/sun_elevation", {"state": 23.5, "azimuth": 180.2}),
        (f"{p}/sensor/sun_above_horizon", {"state": "on"}),
        (f"{p}/energy/heater", {"power": 0.0, "energy": 1.5}),
        (f"{p}/schedule/morning", {"state": "ON", "next_fire": "2026-12-12T06:30:00+01:00"}),
        (f"{p}/irrigation/garden", {"state": "OFF"}),
        (f"{p}/irrigation/garden/standby", {"state": "OFF"}),
        (f"{p}/irrigation/garden/multiplier", {"value": 1.0}),
        (f"{p}/irrigation/garden/zone/lawn", {"state": "OFF", "duration": 600}),
        (f"{p}/irrigation/garden/next_run_time", {"value": "2026-12-12T05:00:00+01:00"}),
        (f"{p}/irrigation/garden/water_source", {"value": "well"}),
        (f"{p}/modbus/sdm/state", "online"),
        (f"{p}/modbus/sdm/0", dict(_METER)),
        (f"{p}/modbus/lg/state", "online"),
        (f"{p}/modbus/lg/polling", {"state": "ON"}),
        (f"{p}/modbus/lg/heat_pump", {"mode": "heat", "target_temperature": 35.0, "current_temperature": 33.5,
                                      "action": "heating", "dhw_mode": "heat_pump", "dhw_target": 50.0,
                                      "dhw_current": 47.0}),
        (f"{p}/modbus/lg/0", {"operatingmode": "Heating", "heatingsetpoint": 35.0, "heatingcooling": "ON",
                              "compressor": "1"}),
    ]
    return states


class FakeController:
    """Stands in for the Manager behind the bus: obeys outputs and covers as they publish, logs the rest.

    Commands arrive as the broker would hand them over, through the
    composite's ``deliver``; states go out through the composite, on the
    topics and in the shapes the real outputs and covers use. An item moved
    to another area, or every item when an area is renamed, is announced
    again as at start.
    """

    def __init__(self, helper: ConfigHelper, message_bus: CompositeMessageBus, config: Path) -> None:
        self.config_helper = helper
        self.message_bus = message_bus
        self._config = config
        self._areas = dict(_AREAS)
        self.event_bus = MagicMock()
        self._outputs = {i: dict(v) for i, v in _OUTPUTS.items()}
        self._can_outputs = {i: dict(v) for i, v in _CAN_OUTPUTS.items()}
        self._groups = {i: dict(v) for i, v in _GROUPS.items()}
        self._covers = {i: dict(v) for i, v in _COVERS.items()}
        self._can_covers = {i: dict(v) for i, v in _CAN_COVERS.items()}

    def announce(self, source: str | None = None, item_id: str | None = None) -> None:
        """Publish the discovery of every entity, or of the item ``source`` ``item_id`` only."""
        helper = self.config_helper
        for platform, object_id, payload in profile(helper, self._areas).values():
            meta = payload.get(PRIVATE_META_KEY, {})
            if source is None or (meta.get("source"), meta.get("id")) == (source, item_id):
                topic = f"{helper.ha_discovery_prefix}/{platform}/{helper.serial_number}/{object_id}/config"
                self.message_bus.send_message(topic, payload, retain=True)

    async def change_area(self, source: str, config_id: str, area: str | None, persist: Any) -> bool:
        """As Manager.change_area: nothing for an item it cannot move or one in ``area`` already, else save and move."""
        if (source, config_id) not in self._areas:
            raise LookupError(f"No {source} '{config_id}' whose area can be set")
        if self._areas[source, config_id] == area:
            return False
        await persist()
        self._areas[source, config_id] = area
        self.announce(source, config_id)
        return True

    async def reload_config(self, reload_sections: list[str] | None = None) -> dict[str, str]:
        """What a rename reloads: the areas, read from the file, and every entity announced again."""
        self.config_helper.set_areas(load_yaml_file(str(self._config)).get("areas", []))
        self.announce()
        return {"status": "success"}

    async def receive_message(self, topic: str, message: str) -> None:
        """A command, read as Manager.receive_message reads it: ``cmd/<type>/<id>/.../<command>``."""
        parts = deque(topic[len(self.config_helper.cmd_topic_prefix):].split("/"))
        if len(parts) < 3:
            _LOGGER.info("Not a command topic: %s", topic)
            return
        kind, device_id, command = parts.popleft(), parts.popleft(), parts.pop()
        p = self.config_helper.topic_prefix
        if kind in ("output", "can_output") and device_id in (outputs := self._outputs if kind == "output"
                                                                else self._can_outputs):
            output = outputs[device_id]
            if not self._switch(output, command, message):
                return
            payload = dict(output)
            self.message_bus.send_message(f"{p}/{kind}/{device_id}",
                                          payload if kind == "output" else json.dumps(payload), retain=True)
        elif kind == "group" and device_id in self._groups and command == "set":
            if self._switch(self._groups[device_id], command, message):
                self.message_bus.send_message(f"{p}/group/{device_id}", dict(self._groups[device_id]), retain=True)
        elif kind in ("cover", "can_cover") and device_id in (covers := self._covers if kind == "cover"
                                                              else self._can_covers):
            cover = covers[device_id]
            if not self._move(cover, command, message):
                return
            for state_topic, payload in _cover_messages(f"{p}/{kind}/{device_id}", cover):
                self.message_bus.send_message(state_topic, payload, retain=True)
        else:
            _LOGGER.info("Not simulated: %s %s", topic, message)

    @staticmethod
    def _switch(output: dict[str, Any], command: str, message: str) -> bool:
        if command == "set_brightness" and "brightness" in output:
            output["brightness"] = max(0, min(65535, int(message)))
            output["state"] = "ON" if output["brightness"] else "OFF"
            return True
        if command != "set" or message.upper() not in ("ON", "OFF", "TOGGLE"):
            _LOGGER.info("Not simulated: %s %s", command, message)
            return False
        wanted = message.upper()
        if wanted == "TOGGLE":
            wanted = "OFF" if output["state"] == "ON" else "ON"
        output["state"] = wanted
        if wanted == "ON" and output.get("brightness") == 0:
            output["brightness"] = 65535
        return True

    @staticmethod
    def _move(cover: dict[str, Any], command: str, message: str) -> bool:
        """Moves at once: a real cover publishes opening/closing on the way."""
        action = message.upper()
        if "position" not in cover:   # a gate
            if command == "set" and action in ("OPEN", "CLOSE"):
                cover["state"] = "open" if action == "OPEN" else "closed"
                return True
            return action == "STOP"
        if command == "pos":
            cover["position"] = max(0, min(100, int(message)))
        elif command == "tilt" and "tilt" in cover:
            cover["tilt"] = max(0, min(100, int(message)))
        elif command == "set" and action in ("OPEN", "TOGGLE_OPEN") or (
                action == "TOGGLE" and cover["position"] == 0):
            cover["position"] = 100
        elif command == "set" and action in ("CLOSE", "TOGGLE_CLOSE", "TOGGLE"):
            cover["position"] = 0
        elif command == "set" and "tilt" in cover and action in ("TILT_OPEN", "TILT_CLOSE"):
            cover["tilt"] = 100 if action == "TILT_OPEN" else 0
        elif command == "set" and "tilt" in cover and action in ("TILT_STEP_OPEN", "TILT_STEP_CLOSE"):
            step = _TILT_STEP if action == "TILT_STEP_OPEN" else -_TILT_STEP
            cover["tilt"] = max(0, min(100, cover["tilt"] + step))
        else:
            _LOGGER.info("Not simulated: cover %s %s", command, message)
            return False
        return True

    async def animate(self, native_bus: NativeApiBus) -> None:
        """Start-up ends after 2 s; the meter reads every 5 s, and in1 is clicked every 10 s."""
        p = self.config_helper.topic_prefix
        await asyncio.sleep(2)
        native_bus.mark_ready()
        for tick in range(1, 10**9):
            await asyncio.sleep(5)
            meter = dict(_METER, voltage_phase1=_METER["voltage_phase1"] + (1 if tick % 2 else -1))
            self.message_bus.send_message(f"{p}/modbus/sdm/state", "online", retain=True)
            self.message_bus.send_message(f"{p}/modbus/sdm/0", meter, retain=True)
            if tick % 2 == 0:
                await self.click()

    async def click(self) -> None:
        """A single click of in1, whose action toggles out1: its event, then out1's state, both caused by it."""
        helper = self.config_helper
        with caused("input", id="in1", name="Hall button", event_type="single"):
            self.message_bus.send_message(f"{helper.topic_prefix}/input/in1", {"event_type": "single"})
            await self.receive_message(f"{helper.cmd_topic_prefix}output/out1/set", "TOGGLE")


def build(serial: str, name: str, workdir: Path) -> tuple[FastAPI, str, NativeApiBus]:
    """The application of a controller of ``profile`` with this serial: (app, integration key, bus).

    Its accounts and keys live in ``workdir``. The application is the
    process's one, so a process serves one instance at a time.
    """
    from boneio.core.messaging.composite import CompositeMessageBus
    from boneio.core.messaging.local import LocalMessageBus
    from boneio.runner import add_native_bus
    from boneio.webui.app import init_app

    workdir.mkdir(parents=True, exist_ok=True)
    config = workdir / "config.yaml"
    config.write_text(_config_text(), encoding="utf-8")
    users = UserStore(workdir / USERS_FILENAME)
    users.load()
    if users.get_user("admin") is None:
        users.add_user("admin", secrets.token_urlsafe(16), Role.ADMIN)
    _, key = ApiKeyStore.beside(users).create("native API test client", "admin", KeyScope.INTEGRATION, 365)

    helper = ConfigHelper(name=name, serial_override=serial, native_api_enabled=True)
    helper.set_areas(_AREA_LIST)
    message_bus = CompositeMessageBus()
    message_bus.add_bus(LocalMessageBus())
    native_bus = add_native_bus(message_bus, helper, offline_slave=False)
    controller = FakeController(helper, message_bus, config)
    message_bus.set_manager(controller)
    app = init_app(manager=controller, yaml_config_file=str(config), config_helper=helper,
                   auth_config={}, jwt_secret=secrets.token_hex(32))

    controller.announce()
    for topic, payload in initial_states(helper):
        message_bus.send_message(topic, payload, retain=True)
    return app, key, native_bus


async def _serve(app: FastAPI, native_bus: NativeApiBus, controller: FakeController, host: str, port: int) -> None:
    import hypercorn.asyncio
    import hypercorn.config

    config = hypercorn.config.Config()
    config.bind = [f"{host}:{port}"]
    config.websocket_ping_interval = 20
    config.graceful_timeout = 2.0
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    async def shutdown_trigger() -> None:
        await stop.wait()
        await native_bus.announce_offline()   # every socket closes 1001, as on a controller

    animation = asyncio.create_task(controller.animate(native_bus))
    try:
        await hypercorn.asyncio.serve(app, config, shutdown_trigger=shutdown_trigger)
    finally:
        animation.cancel()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--serial", default="blk_test01", help="the controller's serial, in every id")
    parser.add_argument("--name", default="black", help="the controller's name")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8701)
    parser.add_argument("--workdir", type=Path, help="for accounts and keys; a fresh temporary one by default")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    workdir = args.workdir or Path(tempfile.mkdtemp(prefix=f"native-api-{args.serial}-"))
    app, key, native_bus = build(args.serial, args.name, workdir)
    # A local test tool: the key is this instance's own, printed once to try it with.
    print(f"Serving {args.serial} on ws://{args.host}:{args.port}/api/native/ws", flush=True)
    print(f"Integration key: {key}", flush=True)
    asyncio.run(_serve(app, native_bus, app.state.manager, args.host, args.port))


if __name__ == "__main__":
    main()

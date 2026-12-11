#!/usr/bin/env python3
"""A boneIO Black without hardware, for trying the native API.

``profile`` is every kind of entity a controller announces, each built by the
code that announces it on a real controller: the discovery builders, called as
the managers call them, and the managers' own announcing code where it adds to
what a builder makes (inputs, CAN devices, Modbus devices).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from boneio.const import BINARY_SENSOR, EVENT_ENTITY, PAUSE, VIRTUAL_SWITCH
from boneio.core.config.config_helper import ConfigHelper
from boneio.core.manager.can_slave_ha import CANSlaveEntities, slave_device
from boneio.core.manager.inputs import InputManager
from boneio.core.manager.outputs import _remote_meta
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
    ha_schedule_sensor_message,
    ha_schedule_switch_message,
    ha_security_alert_availability_message,
    ha_security_event_message,
    ha_sensor_ina_availabilty_message,
    ha_sensor_system_availabilty_message,
    ha_sensor_temp_availabilty_message,
    ha_sun_binary_sensor_message,
    ha_sun_sensor_message,
    ha_switch_availabilty_message,
    ha_update_availability_message,
    ha_valve_availabilty_message,
    ha_virtual_energy_sensor_availabilty_message,
)
from boneio.modbus.coordinator import ModbusCoordinator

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


def profile(helper: ConfigHelper) -> dict[str, tuple[str, str, dict[str, Any]]]:
    """Every kind of entity a controller announces: name -> (platform, object id, discovery payload)."""
    prefix = helper.topic_prefix
    uid = prefix.replace("/", "_")
    out: dict[str, tuple[str, str, dict[str, Any]]] = {}

    def add(name: str, platform: str, object_id: str, payload: dict[str, Any]) -> None:
        out[name] = (platform, object_id, payload)

    # Outputs, as OutputManager announces them.
    switch = ha_switch_availabilty_message(id="out1", name="Out 1", config_helper=helper, area=None)
    add("switch_output", "switch", "out1", switch)
    add("light_output", "light", "out2",
        ha_light_availabilty_message(id="out2", name="Hall light", config_helper=helper, area="salon"))
    add("led_output", "light", "out3",
        ha_led_availabilty_message(id="out3", name="Strip", config_helper=helper, area=None))
    add("valve_output", "valve", "out4",
        ha_valve_availabilty_message(id="out4", name="Garden valve", config_helper=helper, area=None))
    add("duration", "number", "out1_duration", ha_output_duration_number_message(
        id="out1", name="Out 1 Duration", min_val=1, max_val=3600, unit="s", config_helper=helper,
        output_discovery_payload=switch, area=None,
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
        id="g1", name="All lights", config_helper=helper, output_type="light", area=None,
        member_unique_ids=members,
    ))
    add("group_switch", "switch", "g2", ha_group_availabilty_message(
        id="g2", name="All relays", config_helper=helper, output_type="switch", area=None,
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
                               "device_class": "window", "area": "salon"}),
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
        id="c1", name="Garage blind", config_helper=helper, device_class="shutter", area=None,
    ))
    add("cover_tilt", "cover", "c2", ha_cover_with_tilt_availabilty_message(
        id="c2", name="Kitchen blind", config_helper=helper, device_class="blind", area="salon",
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

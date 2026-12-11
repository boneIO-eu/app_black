"""Every discovery payload says, privately, what it describes.

``_boneio`` carries the source, the id from the configuration, the area id
and the device the entity belongs to. It stays in this process: the broker
gets exactly the payload it got before the key existed.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from boneio.core.config.config_helper import ConfigHelper
from boneio.core.messaging.dispatch import PRIVATE_META_KEY, encode_payload
from boneio.integration import homeassistant as ha
from boneio.version import __version__


@pytest.fixture
def helper():
    h = ConfigHelper(name="black", serial_override="blk0001")
    h.set_areas([{"id": "salon", "name": "Salon"}])
    return h


def test_a_local_output_says_what_it_is(helper):
    p = ha.ha_switch_availabilty_message(id="out1", name="Out 1", config_helper=helper, area="salon")
    assert p[PRIVATE_META_KEY] == {"source": "output", "id": "out1", "area": "salon", "parent": None}


def test_a_modbus_entity_names_its_device(helper):
    p = ha.modbus_sensor_availabilty_message(
        entity_id="sdm630voltage", entity_name="Voltage", device_id="sdm630", device_name="SDM",
        manufacturer="Eastron", state_topic_base="0", config_helper=helper, model="SDM630", area="salon",
    )
    assert p[PRIVATE_META_KEY] == {"source": "modbus", "id": "sdm630voltage", "area": "salon", "parent": "sdm630"}


def _modbus_device(helper):
    return {"device_id": "hp", "device_name": "Heat pump", "model": "R290", "manufacturer": "LG",
            "config_helper": helper, "area": "salon"}


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        (lambda h: ha.ha_gate_cover_availability_message(id="gate", name="Gate", device_class="gate", config_helper=h),
         {"source": "template", "id": "gate", "area": None, "parent": None}),
        (lambda h: ha.ha_climate_availability_message(id="th1", name="Thermostat", config_helper=h, area="salon"),
         {"source": "template", "id": "th1", "area": "salon", "parent": None}),
        (lambda h: ha.ha_alarm_panel_availability_message(id="alarm", name="Alarm", config_helper=h),
         {"source": "template", "id": "alarm", "area": None, "parent": None}),
        (lambda h: ha.ha_alarm_code_lock_message(id="alarm", name="Alarm", config_helper=h),
         {"source": "template", "id": "alarm", "area": None, "parent": None}),
        (lambda h: ha.ha_security_alert_availability_message(config_helper=h),
         {"source": "system", "id": "security_alert", "area": None, "parent": None}),
        (lambda h: ha.ha_security_event_message(config_helper=h),
         {"source": "system", "id": "security_event", "area": None, "parent": None}),
        (lambda h: ha.ha_migration_alert_availability_message(config_helper=h),
         {"source": "system", "id": "migration_alert", "area": None, "parent": None}),
        (lambda h: ha.ha_update_availability_message(id="update", name="Firmware", config_helper=h),
         {"source": "system", "id": "update", "area": None, "parent": None}),
        (lambda h: ha.ha_irrigation_button_message("garden", "Garden", "start", "Start", "START", h),
         {"source": "irrigation", "id": "garden", "area": None, "parent": None}),
        (lambda h: ha.ha_irrigation_main_switch_message("garden", "Garden", h),
         {"source": "irrigation", "id": "garden", "area": None, "parent": None}),
        (lambda h: ha.ha_irrigation_valve_message("garden", "Garden", "zone/altana", "Altana", h),
         {"source": "irrigation", "id": "garden", "area": None, "parent": None}),
        (lambda h: ha.ha_virtual_energy_sensor_availabilty_message(id="pump_energy", name="Pump", config_helper=h),
         {"source": "virtual_energy_sensor", "id": "pump", "area": None, "parent": None}),
        (lambda h: ha.ha_output_duration_number_message("out1", "Out 1 Duration", 1, 60, "s", h, area="salon"),
         {"source": "output", "id": "out1", "area": "salon", "parent": None}),
        (lambda h: ha.ha_schedule_sensor_message("morning", "Morning", "next_fire", "next_fire", h),
         {"source": "schedule", "id": "morning", "area": None, "parent": None}),
        (lambda h: ha.modbus_polling_switch_message("hp", "Heat pump", "R290", "LG", h, area="salon"),
         {"source": "modbus", "id": "hp_polling", "area": "salon", "parent": "hp"}),
        (lambda h: ha.modbus_climate_availability_message(**_modbus_device(h), modes=["off"], min_temp=20,
                                                          max_temp=50, temp_step=1),
         {"source": "modbus", "id": "hp_heat_pump", "area": "salon", "parent": "hp"}),
        (lambda h: ha.modbus_water_heater_availability_message(**_modbus_device(h), min_temp=20, max_temp=50),
         {"source": "modbus", "id": "hp_dhw", "area": "salon", "parent": "hp"}),
        (lambda h: ha.modbus_availabilty_message(id="hp", entity_id="Pump", name="HP", state_topic_base="1",
                                                 config_helper=h, model="R290", config_id="hp_pump"),
         {"source": "modbus", "id": "hp_pump", "area": None, "parent": "hp"}),
        (lambda h: ha.modbus_button_availabilty_message("hp_reset", "Reset", "hp", "Heat pump", "LG", h, "R290",
                                                        payload_press="1"),
         {"source": "modbus", "id": "hp_reset", "area": None, "parent": "hp"}),
    ],
)
def test_the_source_is_not_the_topic_infix(helper, build, expected):
    assert build(helper)[PRIVATE_META_KEY] == expected


def test_meta_adds_no_field_mqtt_sees(helper):
    p = ha.ha_switch_availabilty_message(id="out1", name="Out 1", config_helper=helper)
    assert set(json.loads(encode_payload(p))) == set(p) - {PRIVATE_META_KEY}


def test_set_meta_fills_the_missing_and_never_touches_a_shared_dict():
    original = {"name": "x", PRIVATE_META_KEY: {"source": "output", "id": "a", "area": None, "parent": None}}
    copy = dict(original)
    ha.set_meta(copy, source="can", parent="salon")
    assert copy[PRIVATE_META_KEY] == {"source": "can", "id": "a", "area": None, "parent": "salon"}
    assert original[PRIVATE_META_KEY]["source"] == "output"
    assert ha.set_meta({}, config_id="b")[PRIVATE_META_KEY] == {"source": None, "id": "b", "area": None, "parent": None}


# What the broker got from these builders before the private key existed,
# key order included. A field changed by accident shows here.
GOLDEN_OUTPUT = (
    '{"availability": [{"topic": "boneio/blk0001/state"}], "optimistic": false, "device": {"identifiers": '
    '["boneio/blk0001_salon"], "manufacturer": "boneIO", "model": "boneIO Black Boneio Black", "model_id": '
    '"@SERIAL@", "name": "black - Salon", "serial_number": "@SERIAL@", "sw_version": "@VERSION@", '
    '"via_device": "boneio/blk0001", "suggested_area": "Salon"}, "name": "Out 1", "state_topic": '
    '"boneio/blk0001/output/out1", "unique_id": "boneio_blk0001_outputout1", "default_entity_id": '
    '"switch.blk0001_out1", "command_topic": "boneio/blk0001/cmd/output/out1/set", "payload_off": "OFF", '
    '"payload_on": "ON", "value_template": "{{ value_json.state }}"}'
)
GOLDEN_COVER = (
    '{"availability": [{"topic": "boneio/blk0001/state"}], "optimistic": false, "device": {"identifiers": '
    '["boneio/blk0001"], "manufacturer": "boneIO", "model": "boneIO Black Boneio Black", "model_id": '
    '"@SERIAL@", "name": "black", "serial_number": "@SERIAL@", "sw_version": "@VERSION@"}, "name": '
    '"Blind 1", "state_topic": "boneio/blk0001/cover/blind1/state", "unique_id": "boneio_blk0001_coverblind1", '
    '"default_entity_id": "cover.blk0001_blind1", "device_class": "blind", "command_topic": '
    '"boneio/blk0001/cmd/cover/blind1/set", "set_position_topic": "boneio/blk0001/cmd/cover/blind1/pos", '
    '"tilt_command_topic": "boneio/blk0001/cmd/cover/blind1/tilt", "payload_open": "open", "payload_close": '
    '"close", "payload_stop": "stop", "payload_stop_tilt": "stop", "state_open": "open", "state_opening": '
    '"opening", "state_closed": "closed", "state_closing": "closing", "position_topic": '
    '"boneio/blk0001/cover/blind1/pos", "tilt_status_topic": "boneio/blk0001/cover/blind1/pos", '
    '"position_template": "{{ value_json.position }}", "tilt_status_template": "{{ value_json.tilt }}"}'
)
GOLDEN_MODBUS = (
    '{"availability": [{"topic": "boneio/blk0001/modbus/sdm630/state"}], "optimistic": false, "device": '
    '{"identifiers": ["sdm630"], "manufacturer": "Eastron", "model": "boneIO Black Boneio Black", "model_id": '
    '"@SERIAL@", "name": "SDM - Salon", "serial_number": "@SERIAL@", "sw_version": "@VERSION@", '
    '"via_device": "boneio/blk0001", "suggested_area": "Salon"}, "name": "Voltage", "state_topic": '
    '"boneio/blk0001/modbus/sdm630/0", "unique_id": "boneio_blk0001_sensorsdm630voltage", "default_entity_id": '
    '"sensor.blk0001_sdm630voltage", "value_template": "{{ value_json.voltage }}", "unit_of_measurement": "V"}'
)


@pytest.mark.parametrize(
    ("build", "golden"),
    [
        (lambda h: ha.ha_switch_availabilty_message(id="out1", name="Out 1", config_helper=h, area="salon"),
         GOLDEN_OUTPUT),
        (lambda h: ha.ha_cover_with_tilt_availabilty_message(id="blind1", name="Blind 1", device_class="blind",
                                                             config_helper=h),
         GOLDEN_COVER),
        (lambda h: ha.modbus_sensor_availabilty_message(
            entity_id="sdm630voltage", entity_name="Voltage", device_id="sdm630", device_name="SDM",
            manufacturer="Eastron", state_topic_base="0", config_helper=h, model="SDM630", area="salon",
            value_template="{{ value_json.voltage }}", unit_of_measurement="V"),
         GOLDEN_MODBUS),
    ],
)
def test_the_broker_gets_what_it_always_got(helper, build, golden):
    expected = golden.replace("@VERSION@", __version__).replace("@SERIAL@", helper.real_serial)
    assert encode_payload(build(helper)) == expected


# One builder of each family; what the broker gets is the payload without the
# private key, in the builder's own key order.
FAMILIES = [
    lambda h: ha.ha_availabilty_message(id="x", name="X", entity_type="sensor", config_helper=h),
    lambda h: ha.ha_light_availabilty_message(id="l1", name="L", config_helper=h, area="salon"),
    lambda h: ha.ha_led_availabilty_message(id="led1", name="LED", config_helper=h),
    lambda h: ha.ha_valve_availabilty_message(id="v1", name="V", config_helper=h),
    lambda h: ha.ha_group_availabilty_message(id="g1", name="G", config_helper=h, output_type="light",
                                              member_unique_ids=["a"]),
    lambda h: ha.ha_event_availabilty_message(id="in1", name="In", config_helper=h, area="salon"),
    lambda h: ha.ha_binary_sensor_availabilty_message(id="in2", name="In", config_helper=h),
    lambda h: ha.ha_adc_sensor_availabilty_message(id="adc1", name="ADC", config_helper=h),
    lambda h: ha.ha_sensor_temp_availabilty_message(id="t1", name="T", config_helper=h),
    lambda h: ha.ha_sensor_ina_availabilty_message(id="ina", name="I", config_helper=h),
    lambda h: ha.ha_sensor_system_availabilty_message(id="cpu", name="CPU", config_helper=h),
    lambda h: ha.ha_sun_sensor_message(id="sun_elevation", name="Sun", config_helper=h),
    lambda h: ha.ha_sun_binary_sensor_message(id="sun_up", name="Sun up", config_helper=h),
    lambda h: ha.ha_schedule_switch_message(id="morning", name="Morning", config_helper=h),
    lambda h: ha.ha_cover_availabilty_message(id="c1", name="C", device_class=None, config_helper=h),
    lambda h: ha.ha_irrigation_number_message("garden", "Garden", "rain", "Rain", 0, 10, 1, "mm", h),
    lambda h: ha.ha_irrigation_select_message("garden", "Garden", ["a"], h),
    lambda h: ha.ha_irrigation_event_message("garden", "Garden", h),
    lambda h: ha.ha_irrigation_timestamp_sensor_message("garden", "Garden", "ends", "Ends", h),
    lambda h: ha.ha_irrigation_switch_message("garden", "Garden", "rain_skip", "Rain skip", h),
    lambda h: ha.modbus_select_availabilty_message("hp_mode", "Mode", "hp", "HP", "LG", "1", h, "R290"),
    lambda h: ha.modbus_availabilty_message(id="hp", entity_id="Pump", name="HP", state_topic_base="1",
                                            config_helper=h, model="R290", value_template="x"),
    lambda h: ha.modbus_numeric_availabilty_message("hp_t", "T", "hp", "HP", "LG", "1", h, "R290",
                                                    has_custom_id=True),
]


@pytest.mark.parametrize("build", FAMILIES)
def test_every_family_sends_the_payload_without_the_key(helper, build):
    payload = build(helper)
    assert PRIVATE_META_KEY in payload
    sent = json.loads(encode_payload(payload))
    assert list(sent) == [k for k in payload if k != PRIVATE_META_KEY]
    assert sent == json.loads(json.dumps({k: v for k, v in payload.items() if k != PRIVATE_META_KEY}))


async def test_an_echoed_discovery_config_of_a_cached_entity_is_left_alone(helper):
    """The broker's retained copy has no private key; the cache's does. Only the topic is compared."""
    pytest.importorskip("aiomqtt", reason="aiomqtt not installed in test environment")
    from aiomqtt import Topic

    from boneio.core.messaging.mqtt import MQTTClient

    assert helper.ha_discovery
    topic ="homeassistant/switch/blk0001/out1/config"
    payload = ha.ha_switch_availabilty_message(id="out1", name="Out 1", config_helper=helper)
    helper.add_autodiscovery_msg(ha_type="switch", topic=topic, payload=payload)
    client = MQTTClient(host="localhost", config_helper=helper)
    client.send_message = MagicMock()
    client.release_discovery_cleanup()

    async def echo():
        yield SimpleNamespace(topic=Topic(topic), payload=encode_payload(payload).encode(), retain=True)

    callback = MagicMock()
    await client.handle_messages(echo(), callback)
    client.send_message.assert_not_called()
    callback.assert_not_called()
    assert PRIVATE_META_KEY in helper.autodiscovery_msgs[0]["payload"]

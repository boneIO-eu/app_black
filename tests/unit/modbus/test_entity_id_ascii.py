"""A Modbus entity ID is folded to ASCII before it reaches the discovery topic."""

import re
from unittest.mock import MagicMock

from boneio.modbus.entities.sensor.numeric import ModbusNumericSensor

# object_id of an HA MQTT discovery topic; anything else is an "illegal discovery topic".
HA_OBJECT_ID = re.compile(r"[a-zA-Z0-9_-]+")


def _entity(name: str) -> ModbusNumericSensor:
    config = MagicMock(ha_discovery_prefix="homeassistant", serial_number="abc123")
    return ModbusNumericSensor(
        name=name,
        parent={"id": "1_wanas415", "name": "Wanas", "model": "Wanas 415"},
        base_address=0,
        register_address=4,
        unit_of_measurement="°C",
        state_class="measurement",
        device_class="temperature",
        entity_category=None,
        value_type="U_WORD",
        filters=[],
        message_bus=MagicMock(),
        config_helper=config,
    )


def test_polish_name_gives_an_ascii_id_and_topic():
    e = _entity("Temperatura zewnętrzna")
    assert e.id == "1_wanas415_temperaturazewnetrzna"
    object_id = e._topic.split("/")[-2]
    assert HA_OBJECT_ID.fullmatch(object_id)
    # The payload key and the display name keep the diacritics.
    assert e.decoded_name == "temperaturazewnętrzna"
    assert e.name == "Temperatura zewnętrzna"


def test_l_with_stroke_and_ascii_names():
    assert _entity("Dzień tygodnia łazienka").id == "1_wanas415_dzientygodnialazienka"
    assert _entity("Supply Air Temperature").id == "1_wanas415_supplyairtemperature"

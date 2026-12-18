from __future__ import annotations

# Typing imports that create a circular dependency
from typing import TYPE_CHECKING

from boneio.const import ID, MODEL, NAME, NUMERIC, SENSOR
from boneio.integration.homeassistant import modbus_numeric_availabilty_message

if TYPE_CHECKING:
    from boneio.modbus.coordinator import ModbusCoordinator

from boneio.modbus.entities.sensor.numeric import ModbusNumericSensor

UNSET_MIN = -(2**31)
UNSET_MAX = 2**32 - 1


class ModbusNumericWriteableEntityDiscrete(ModbusNumericSensor):

    _entity_type = SENSOR

    def __init__(self, coordinator: ModbusCoordinator, write_address: int | None = None, write_filters: list | None = None, step: float | str | None = None, min_value: float | None = None, max_value: float | None = None, **kwargs):
        if write_filters is None:
            write_filters = []
        ModbusNumericSensor.__init__(self, **kwargs)
        self._coordinator = coordinator
        self._write_address = write_address
        self._write_filters = write_filters
        self._step = step
        self.min_value = min_value
        self.max_value = max_value

    async def write_value(self, value: float) -> None:
        """Write value to the modbus register.
        
        Args:
            value: The numeric value to write.
        """
        await self._coordinator.write_register(value=value, entity=self)

    @property
    def write_address(self) -> int | None:
        return self._write_address

    @property
    def step(self) -> float | str | None:
        return self._step or 1.0

    def discovery_message(self):
        kwargs = {
            "value_template": f"{{{{ value_json.{self.decoded_name} }}}}",
        }
        if self._entity_category:
            kwargs["entity_category"] = self._entity_category
        msg = modbus_numeric_availabilty_message(
            entity_id=self._id,
            entity_name=self.display_name,
            device_id=self._parent[ID],
            device_name=self._parent[NAME],
            manufacturer=self._parent.get("manufacturer", "boneIO"),
            state_topic_base=str(self.base_address),
            model=self._parent[MODEL],
            area=self._parent.get("area"),
            config_helper=self._config_helper,
            has_custom_id=self._parent.get("has_custom_id", False),
            device_type=SENSOR,  # because we send everything to boneio/sensor from modbus.
            **kwargs,
        )
        return msg


class ModbusNumericWriteableEntity(ModbusNumericWriteableEntityDiscrete):

    _entity_type = NUMERIC

    def discovery_message(self):
        value_template = f"{{{{ value_json.{self.decoded_name} }}}}"
        kwargs = {
            "value_template": value_template,
            "mode": "box",
            "step": self.step,
            # Without min/max Home Assistant falls back to 0..100 and refuses
            # anything outside it, while the panel and the bus take any value.
            # An unset end gets the 32-bit register range instead.
            "min": UNSET_MIN if self.min_value is None else self.min_value,
            "max": UNSET_MAX if self.max_value is None else self.max_value,
            "command_topic": f"{self._config_helper.topic_prefix}/cmd/modbus/{self._parent[ID].lower()}/set",
            "command_template": '{"device": "' + self.decoded_name + '", "value": "{{ value }}"}',
        }
        if self._entity_category:
            kwargs["entity_category"] = self._entity_category
        msg = modbus_numeric_availabilty_message(
            entity_id=self._id,
            entity_name=self.display_name,
            device_id=self._parent[ID],
            device_name=self._parent[NAME],
            manufacturer=self._parent.get("manufacturer", "boneIO"),
            state_topic_base=str(self.base_address),
            model=self._parent[MODEL],
            area=self._parent.get("area"),
            config_helper=self._config_helper,
            has_custom_id=self._parent.get("has_custom_id", False),
            device_type=SENSOR,  # because we send everything to boneio/sensor from modbus.
            **kwargs,
        )
        return msg

    def encode_value(self, value: float | int | None) -> float | int | None:
        if self._write_filters:
            value = self._apply_filters(value=value, filters=self._write_filters)
        return value

        
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from boneio.const import ID, MODEL, NAME, SENSOR, SWITCH
from boneio.core.config import ConfigHelper
from boneio.core.messaging.basic import MessageBus
from boneio.core.utils.util import find_key_by_value
from boneio.integration.homeassistant import (
    modbus_availabilty_message,
)
from boneio.modbus.entities.base import ModbusDerivedEntity

if TYPE_CHECKING:
    from boneio.modbus.coordinator import ModbusCoordinator

_LOGGER = logging.getLogger(__name__)


class ModbusDerivedSwitch(ModbusDerivedEntity):
    _entity_type = SWITCH

    def __init__(
        self,
        name: str,
        parent: dict,
        message_bus: MessageBus,
        context_config: dict,
        config_helper: ConfigHelper,
        source_sensor_base_address: int,
        source_sensor_decoded_name: str,
        value_mapping: dict,
        coordinator: ModbusCoordinator,
        payload_off: str = "OFF",
        payload_on: str = "ON",
        entity_category: str | None = None,
    ) -> None:
        ModbusDerivedEntity.__init__(
            self,
            name=name,
            parent=parent,
            value_type=None,
            entity_category=entity_category,
            filters=[],
            message_bus=message_bus,
            config_helper=config_helper,
            user_filters=[],
            ha_filter="",
            source_sensor_base_address=source_sensor_base_address,
            source_sensor_decoded_name=source_sensor_decoded_name,
        )
        self._context_config = context_config
        self._value_mapping = value_mapping
        self._payload_off = payload_off
        self._payload_on = payload_on
        self._coordinator = coordinator

    async def write_value(self, value: float) -> None:
        """Write value to the modbus register via coordinator.

        Args:
            value: The value (switch label) to write.
        """
        await self._coordinator.write_register(value=value, entity=self)

    @property
    def context(self) -> dict:
        return self._context_config

    def discovery_message(self):
        kwargs = {
            "value_template": f"{{{{ value_json.{self.decoded_name} }}}}",
            "entity_id": self.display_name,
            "command_topic": f"{self._config_helper.topic_prefix}/cmd/modbus/{self._parent[ID].lower()}/set",
            "command_template": '{"device": "'
            + self.decoded_name
            + '", "value": "{{ value }}"}',
            "payload_off": self._payload_off,
            "payload_on": self._payload_on,
        }
        msg = modbus_availabilty_message(
            config_helper=self._config_helper,
            id=self._parent[ID],
            name=self._parent[NAME],
            state_topic_base=str(self.base_address),
            model=self._parent[MODEL],
            device_type=SENSOR,  # because we send everything to boneio/sensor from modbus.
            config_id=self._id,
            area=self._parent.get("area"),
            **kwargs,
        )
        return msg

    def evaluate_state(
        self, source_sensor_value: int | float, timestamp: float
    ) -> None:
        self._timestamp = timestamp
        self._value = self._value_mapping.get(str(source_sensor_value), "None")

    def encode_value(self, value: str | float | int) -> int:
        """Encode value to modbus register value.
        
        Args:
            value: Label/value from x_mapping (e.g., "ON", "OFF") or payload_on/payload_off values
                Can also accept a numeric key if needed (for backward compatibility)
                
        Returns:
            Integer value to write to modbus register

        Raises:
            ValueError: the value is neither a label nor a key of x_mapping.
        """
        # Convert value to string for comparison
        value_str = str(value)
        
        # First try to find key by value (label) - this is the primary method
        # Frontend sends labels like "ON", "OFF" and we need to find the key ("1", "2")
        key = find_key_by_value(self._value_mapping, value_str)
        if key is not None:
            return int(key)
        
        # Also check payload_on/payload_off values
        if value_str == self._payload_on or value_str == self._payload_off:
            # Try to find key for payload values
            payload_key = find_key_by_value(self._value_mapping, value_str)
            if payload_key is not None:
                return int(payload_key)
        
        # If not found, check if value is already a numeric key (for backward compatibility)
        try:
            numeric_value = float(value)
            int_value = int(numeric_value)
            # Check if numeric value (as string key) exists in x_mapping
            if str(int_value) in self._value_mapping:
                return int_value
        except (ValueError, TypeError):
            pass
        
        # Also check if value string is already a key in x_mapping
        if value_str in self._value_mapping:
            return int(value_str)
        
        raise ValueError(f"{value!r} is not one of: {', '.join(self._value_mapping.values())}")

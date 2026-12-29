"""The ``remote_inputs`` section: buttons and sensors on other devices.

The runtime runs these actions exactly as an input's, so each one is
checked by the same models as the actions of ``event`` and
``binary_sensor``. The click types stay free:
which apply depends on the entry's ``mode``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from boneio.core.config.models.base import NULL, Model, Str, refusal, section
from boneio.core.config.models.inputs import (  # noqa: F401 - UNION_TAGS for error paths
    UNION_TAGS,
    Action,
    MqttSequences,
)


class RemoteInput(Model):
    # A null reads as "None", as config.yaml always has; see Model.nullable.
    nullable = frozenset({"id"})
    null_is_absent = frozenset({"mqtt_sequences"})

    id: Str = Field(None, description="Input ID")
    name: str | None = Field(None, description="Display Name")
    remote_source: Literal["esphome_api", "can", "mqtt", "zigbee2mqtt", "boneio_api"] = Field(description="Remote Source Protocol")
    device_id: str = Field(description="Remote Device ID")
    input_id: str = Field(description="Input/Sensor ID")
    topic: str | None = Field(None, description="MQTT topic (mqtt source only)")
    value_key: Str | None = Field(None, description="JSON field holding the state (mqtt source only)")
    payload_on: Str | None = Field(None, description="Payload meaning on (mqtt source only)")
    payload_off: Str | None = Field(None, description="Payload meaning off (mqtt source only)")
    mode: Literal["binary_sensor", "event"] = Field("binary_sensor", description="Mode")
    device_class: str | None = Field(None, description="Device Class (for HA)")
    area: str | None = Field(None, description="Area (for HA)")
    show_in_ha: bool = Field(False, description="Forward to Home Assistant")
    inverted: bool = Field(False, description="Invert state")
    double_click_duration: int | None = Field(None, description="Double Click Window (ms)")
    long_press_duration: int | None = Field(None, description="Long Press Threshold (ms)")
    sequence_mode: Literal["immediate", "exclusive"] | None = Field(None, description="Sequence Mode")
    long_press_mqtt_mode: Literal["single", "periodic"] | None = Field(None, description="Long Press MQTT Mode")
    enable_triple_click: bool = Field(False, description="Enable Triple Click")
    mqtt_sequences: MqttSequences | None = Field(None, description="MQTT Sequences", json_schema_extra=NULL)
    actions: dict[str, list[Action]] | None = Field(None, description="Actions")

    @model_validator(mode="after")
    def _input_id_fits_source(self) -> RemoteInput:
        # 1-4 on an Edge Input 4, the IN number on a Black (checked against
        # the device when the input registers).
        if self.remote_source == "can" and not (self.input_id.isdigit() and 1 <= int(self.input_id) <= 64):
            raise refusal("can_input_id", "input_id: a CAN input is a number, 1-4 on a CAN input controller, the IN number on a Black")
        if self.remote_source == "zigbee2mqtt":
            prop = self.input_id.partition("/")[2]
            # Each action value is its own button; the bare property never fires.
            if prop in ("action", "action/"):
                raise ValueError("input_id: a Zigbee2MQTT button is one action value, <ieee>/action/<value>")
            # A button press is not a state: in binary_sensor mode it would do nothing.
            if prop.startswith("action/") and self.mode != "event":
                raise ValueError("mode: a Zigbee2MQTT action (<ieee>/action/<value>) is a button, use mode: event")
        return self


SECTION_ADAPTERS = {
    "remote_inputs": section(
        list[RemoteInput], "Remote binary sensor inputs from ESPHome, CAN, or other remote devices."
    )
}

"""The ``remote_outputs`` section: outputs of other devices shown as this one's.
"""

from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import Field, model_validator

from boneio.core.config.models.base import Model, Str, StrPeriod, refusal, section

#: One MQTT topic, no filter.
Topic = Annotated[str, Field(pattern=r"^[^#+]+$")]
#: What an output with topics of its own has; each of the others needs the first.
TOPIC_FIELDS = ("command_topic", "topic", "payload_on", "payload_off", "availability_topic")


class RemoteOutput(Model):
    # A null reads as "None", as config.yaml always has; see Model.nullable.
    nullable = frozenset({"id"})

    id: Str = Field(None, description="Output ID")
    name: str | None = Field(None, description="Display Name")
    remote_source: Literal["esphome_api", "can", "mqtt", "wled", "zigbee2mqtt", "boneio_api"] = Field(description="Remote Source Protocol")
    device_id: str = Field(description="Remote Device ID")
    output_id: str = Field(description="Output/Entity ID")
    output_type: Literal["switch", "light", "valve", "cover"] = Field("switch", description="Output Type")
    show_in_ha: bool = Field(False, description="Forward to Home Assistant")
    area: str | None = Field(None, description="Area (for HA)")
    on_disconnect: Literal["ignore", "turn_off"] = Field("ignore", description="On Disconnect Behavior")
    momentary_turn_on: StrPeriod | None = Field(None, description="Momentary Turn On")
    momentary_turn_off: StrPeriod | None = Field(None, description="Momentary Turn Off")
    adjustable_duration: bool = Field(False, description="Adjustable Duration")
    duration_default: StrPeriod | None = Field(
        None, description='Default adjustable duration (e.g. "60s", "5min", "1h").'
    )
    duration_min: StrPeriod | None = Field(None, description='Minimum adjustable duration (e.g. "1s", "10s").')
    duration_max: StrPeriod | None = Field(None, description='Maximum adjustable duration (e.g. "3600s", "1h").')
    duration_unit: Literal["s", "min"] = Field("s", description="Unit displayed on Home Assistant duration slider.")
    interlock_group: Union[str, list[str]] = Field(default_factory=list, description="Interlock Groups")
    enforce_interlock: bool = Field(False, description="Enforce Interlock on External Changes")
    command_topic: Topic | None = Field(
        None, description="MQTT topic the output takes commands on, when the device has its own (mqtt source only)"
    )
    topic: Topic | None = Field(None, description="MQTT topic the device tells the state on (with command_topic)")
    payload_on: Str | None = Field(None, description="Payload meaning on, sent and read (with command_topic)")
    payload_off: Str | None = Field(None, description="Payload meaning off, sent and read (with command_topic)")
    availability_topic: Topic | None = Field(
        None, description="MQTT topic the device says online and offline on (with command_topic)"
    )

    @model_validator(mode="after")
    def _topics_fit_source(self) -> RemoteOutput:
        given = [name for name in TOPIC_FIELDS if getattr(self, name) is not None]
        if given and (self.remote_source != "mqtt" or self.output_type == "cover"):
            raise refusal(
                "not_allowed_here", f"{', '.join(given)}: only allowed with remote_source mqtt, and not on a cover",
                fields=given,
            )
        if given and self.command_topic is None:
            raise ValueError(f"command_topic: required with {', '.join(given)}")
        if given and (self.payload_on or "ON").strip().lower() == (self.payload_off or "OFF").strip().lower():
            raise ValueError("payload_off: must differ from payload_on")
        return self


SECTION_ADAPTERS = {
    "remote_outputs": section(list[RemoteOutput], "Remote outputs from ESPHome, CAN, or other remote devices.")
}

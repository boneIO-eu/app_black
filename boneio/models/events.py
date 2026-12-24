"""Event models for EventBus.

Events represent things that happened in the system.
They carry context about the event and the state of the entity.
"""

import time
from typing import Any, Literal

from pydantic import BaseModel, Field

from boneio.const import ClickTypes
from boneio.core.cause import current
from boneio.models.state import (
    CoverState,
    GroupState,
    HostSensorState,
    InputState,
    ModbusDeviceState,
    OutputState,
    ScheduleState,
    SensorState,
)


class InputEvent(BaseModel):
    """Input event - triggered when an input detects a click/press.
    
    Attributes:
        event_type: Type of event (always "input")
        entity_id: Unique input identifier
        click_type: Type of click (single, double, long, pressed, released)
        duration: Duration of the press in seconds (optional)
        state: Current state of the input
        publish_only: If True, only publish to MQTT without executing actions
        press, began, made, hold_lost, late: As in ``models.control.InputEvent``; not sent to the panel
    """
    
    event_type: Literal["input"] = "input"
    entity_id: str
    click_type: ClickTypes | None = None
    duration: float | None = None
    state: InputState
    publish_only: bool = False
    press: int | None = Field(default=None, exclude=True)
    began: float | None = Field(default=None, exclude=True)
    made: float = Field(default_factory=time.monotonic, exclude=True)
    hold_lost: bool = Field(default=False, exclude=True)
    late: ClickTypes | None = Field(default=None, exclude=True)


class OutputEvent(BaseModel):
    """Output event - triggered when output state changes.
    
    Attributes:
        event_type: Type of event (always "output")
        entity_id: Unique output identifier
        state: Current state of the output
        cause: What started the change, as it was current when the event was made; not sent to the panel
    """
    
    event_type: Literal["output"] = "output"
    entity_id: str
    state: OutputState
    cause: dict[str, Any] | None = Field(default_factory=current, exclude=True)


class CoverEvent(BaseModel):
    """Cover event - triggered when cover state changes.
    
    Attributes:
        event_type: Type of event (always "cover")
        entity_id: Unique cover identifier
        state: Current state of the cover
        cause: What started the change, as it was current when the event was made; not sent to the panel
    """
    
    event_type: Literal["cover"] = "cover"
    entity_id: str
    state: CoverState
    cause: dict[str, Any] | None = Field(default_factory=current, exclude=True)


class SensorEvent(BaseModel):
    """Sensor event - triggered when sensor value changes.
    
    Attributes:
        event_type: Type of event (always "sensor")
        entity_id: Unique sensor identifier
        state: Current sensor state and value
    """
    
    event_type: Literal["sensor"] = "sensor"
    entity_id: str
    state: SensorState


class ModbusDeviceEvent(BaseModel):
    """Modbus device event - triggered when a modbus device state changes.
    
    Attributes:
        event_type: Type of event (always "modbus_device")
        entity_id: Unique modbus device identifier
        state: Current state of the device (represented as SensorState)
    """
    
    event_type: Literal["modbus_device"] = "modbus_device"
    entity_id: str
    state: ModbusDeviceState


class ModbusStatusEvent(BaseModel):
    """Modbus device status - fired when a device starts or stops failing.

    Attributes:
        event_type: Type of event (always "modbus_status")
        entity_id: The device's coordinator id
        failing: A register group of the device fails to read
    """

    event_type: Literal["modbus_status"] = "modbus_status"
    entity_id: str
    failing: bool


class HostEvent(BaseModel):
    """Host event - triggered when host system information changes.
    
    Attributes:
        event_type: Type of event (always "host")
        entity_id: Unique host sensor identifier
        state: Current state of the host sensor
    """
    
    event_type: Literal["host"] = "host"
    entity_id: str
    state: HostSensorState


class GroupEvent(BaseModel):
    """Output group event - triggered when group state changes.
    
    Attributes:
        event_type: Type of event (always "group")
        entity_id: Unique group identifier
        state: Current state of the group
        cause: What started the change, as it was current when the event was made; not sent to the panel
    """
    
    event_type: Literal["group"] = "group"
    entity_id: str
    state: GroupState
    cause: dict[str, Any] | None = Field(default_factory=current, exclude=True)


class ScheduleEvent(BaseModel):
    """Schedule event — fired when a schedule runs, is re-planned, or is
    switched on or off.

    The panel is the only place a schedule's runtime is visible, and a page
    that shows a snapshot from whenever it was opened is worse than no page:
    it looks current and is not.

    Attributes:
        event_type: Type of event (always "schedule")
        entity_id: The schedule's id
        state: The schedule's full status
    """

    event_type: Literal["schedule"] = "schedule"
    entity_id: str
    state: ScheduleState


class ConfigReloadEvent(BaseModel):
    """Config reload event - triggered when configuration is reloaded.
    
    Sent twice: at the start, when the stored configuration is new already,
    and once what runs is as well; then every state follows. A change of the
    files that no reload follows sends the first one only.
    
    Attributes:
        event_type: Type of event (always "config_reload")
        sections: List of reloaded section names
        done: False when only what is stored is new: at the start of a reload, and for a change
            that waits for a restart. True at the end of a reload, and for a change that runs without one
    """
    
    event_type: Literal["config_reload"] = "config_reload"
    sections: list[str]
    done: bool = True


class InputsReloadedEvent(BaseModel):
    """Inputs reloaded event - triggered after input configuration is reloaded.
    
    This event signals WebSocket handlers to re-send all input states to clients.
    
    Attributes:
        event_type: Type of event (always "inputs_reloaded")
    """
    
    event_type: Literal["inputs_reloaded"] = "inputs_reloaded"


class MqttStateEvent(BaseModel):
    """MQTT state event - triggered when MQTT connection state changes.

    Fired by MQTTClient on connect/disconnect so subscribers (e.g. HostData)
    can react immediately without polling.

    Attributes:
        event_type: Type of event (always "mqtt_state")
        connected: Whether MQTT is currently connected
    """

    event_type: Literal["mqtt_state"] = "mqtt_state"
    connected: bool


# Discriminated union for all events
# The discriminator field "event_type" allows Pydantic to automatically
# determine which event type to use when parsing
Event = InputEvent | OutputEvent | CoverEvent | SensorEvent | ModbusDeviceEvent | ModbusStatusEvent | HostEvent | GroupEvent | ScheduleEvent | ConfigReloadEvent | InputsReloadedEvent | MqttStateEvent


class StateUpdate(BaseModel, defer_build=True):
    """State update model for WebSocket messages."""
    type: str  # 'input' or 'output' or 'cover' or 'sensor'
    data: InputState | OutputState | SensorState | CoverState | Event


__all__ = [
    "InputEvent",
    "OutputEvent",
    "CoverEvent",
    "SensorEvent",
    "ModbusDeviceEvent",
    "ModbusStatusEvent",
    "HostEvent",
    "GroupEvent",
    "ConfigReloadEvent",
    "InputsReloadedEvent",
    "MqttStateEvent",
    "Event",
]


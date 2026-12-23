"""Remote input components — virtual inputs from external devices.

This package provides remote input classes that receive state changes from
external devices (ESPHome API, CAN bus, etc.) instead of local GPIO pins.
All remote inputs share a common base :class:`RemoteInputBase` and implement
the same duck-type interface as :class:`GpioBaseClass`.

Subpackages:
    base:    ``RemoteInputBase`` — shared logic (EventBus, actions, MultiClickDetector)
    esphome: ``ESPHomeBinarySensorInput`` — ESPHome native API
    mqtt:    ``MqttBinarySensorInput`` — any device that publishes a state on a
             topic, most usefully another boneIO
    can:     ``CANInput`` — an input of a boneIO Edge Input 4 module on CAN
    zigbee2mqtt: ``Zigbee2MQTTInput`` — a sensor or button of a Zigbee device
    boneio_api: ``BoneioApiInput`` — an input of another boneIO Black over its
             native API
"""

from boneio.components.input.remote.base import RemoteInputBase
from boneio.components.input.remote.boneio_api import BoneioApiInput
from boneio.components.input.remote.can import CANInput
from boneio.components.input.remote.esphome import ESPHomeBinarySensorInput
from boneio.components.input.remote.mqtt import MqttBinarySensorInput
from boneio.components.input.remote.zigbee2mqtt import Zigbee2MQTTInput

__all__ = [
    "RemoteInputBase",
    "BoneioApiInput",
    "CANInput",
    "ESPHomeBinarySensorInput",
    "MqttBinarySensorInput",
    "Zigbee2MQTTInput",
]

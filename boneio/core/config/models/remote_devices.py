"""The ``remote_devices`` section: other controllers, ESPHome, WLED, CAN modules
and Zigbee2MQTT bridges.

A protocol's block
(``mqtt``, ``esphome_api``, ``wled``, ``can``, ``zigbee2mqtt``, ``boneio_api``) is
only allowed on a device of that protocol.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal, Union

from pydantic import Field, StringConstraints, ValidationInfo, field_validator, model_validator

from boneio.core.config.models.base import Model, Str, refusal, section
from boneio.core.utils.naming import SERIAL_PATTERN, is_serial, serial_key

_LOGGER = logging.getLogger(__name__)

Number = Union[float, int]


# Each kind of entity repeats id and name only to describe them as its own.
class Entity(Model):
    id: str = Field(description="Output ID")
    name: str | None = Field(None, description="Output Name (for UI)")


class MqttCover(Entity):
    id: str = Field(description="Cover ID")
    name: str | None = Field(None, description="Cover Name (for UI)")
    kind: str | None = Field(None, description="Cover Kind (from discovery)")
    supports_tilt: bool | None = Field(None, description="Supports Tilt")


class MqttOutput(Entity):
    type: str | None = Field(None, description="Output Type (from discovery)")


class MqttBlock(Model):
    outputs: list[MqttOutput] | None = Field(None, description="Available Outputs")
    covers: list[MqttCover] | None = Field(None, description="Available Covers")


class EspSwitch(Entity):
    id: str = Field(description="Switch ID (object_id)")
    name: str | None = Field(None, description="Switch Name")
    key: int | None = Field(None, description="Entity Key (from discovery)")


class EspLight(EspSwitch):
    id: str = Field(description="Light ID (object_id)")
    name: str | None = Field(None, description="Light Name")
    supports_brightness: bool = Field(False, description="Supports Brightness")
    supports_color_temp: bool = Field(False, description="Supports Color Temperature")
    supports_rgb: bool = Field(False, description="Supports RGB Color")
    supports_rgbw: bool = Field(False, description="Supports RGBW Color")
    min_mireds: Number | None = Field(None, description="Min Color Temp (mireds)")
    max_mireds: Number | None = Field(None, description="Max Color Temp (mireds)")


class EspCover(EspSwitch):
    id: str = Field(description="Cover ID (object_id)")
    name: str | None = Field(None, description="Cover Name")
    supports_position: bool = Field(False, description="Supports Position")
    supports_tilt: bool | None = Field(None, description="Supports Tilt")


class EsphomeApiBlock(Model):
    host: str = Field(description="Host")
    port: int = Field(6053, description="Port")
    password: str | None = Field(None, description="API Password")
    encryption_key: str | None = Field(None, description="Encryption Key")
    switches: list[EspSwitch] | None = Field(None, description="Available Switches")
    lights: list[EspLight] | None = Field(None, description="Available Lights")
    covers: list[EspCover] | None = Field(None, description="Available Covers")


class WledBlock(Model):
    host: str = Field(description="Host")
    port: int = Field(80, description="Port")


class CanBlock(Model):
    serial: str = Field(
        description="Module serial (0x1018:4, 8 hex digits)", pattern=r"^[0-9a-fA-F]{8}$"
    )


class Zigbee2mqttBlock(Model):
    # Subscribed as <base_topic>/#, so no wildcards and no empty level at
    # either end.
    base_topic: str = Field(
        "zigbee2mqtt", description="Base Topic", pattern=r"^[^#+/]([^#+]*[^#+/])?$"
    )

    @field_validator("base_topic")
    @classmethod
    def _not_a_topic_someone_else_owns(cls, value: str) -> str:
        # The bridge's <base>/# would take boneIO Black's own commands (boneio/...)
        # or Home Assistant's discovery as its own; $ topics belong to the broker.
        if value.startswith("$") or value.split("/", 1)[0] in ("boneio", "homeassistant"):
            raise ValueError("must not be under boneio/, homeassistant/ or a $ topic")
        return value


class BoneioApiBlock(Model):
    host: str = Field(description="Host", min_length=1)
    port: int = Field(8443, description="Port", ge=1, le=65535)
    # One that is none is refused by a save (boneio_api_serial_errors), not here: the start reads the section
    # with this model too, and one device must not stop it.
    serial: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] = Field(
        description="Controller Serial Number", json_schema_extra={"pattern": f"^{SERIAL_PATTERN}$"}
    )


def boneio_api_serial_errors(devices: list, own_serials: list[str]) -> list[str]:
    """Why these neighbours' serials cannot be saved; empty when they can.

    A neighbour is another controller, listed once, by what can be a serial. Serials are compared by ``serial_key``.
    """
    own = {serial_key(serial) for serial in own_serials}
    errors: list[str] = []
    owners: dict[str, object] = {}
    for device in devices:
        if not isinstance(device, dict) or device.get("protocol") != "boneio_api":
            continue
        block = device.get("boneio_api")
        serial = block.get("serial") if isinstance(block, dict) else None
        if not isinstance(serial, str) or not serial:
            continue
        name = device.get("id")
        if not is_serial(serial.strip()):
            errors.append(f"'{name}': {serial!r} is not a controller's serial, such as blk1a2b3c.")
        elif serial_key(serial) in own:
            errors.append(f"'{name}': serial {serial} is this controller.")
        elif serial_key(serial) in owners:
            errors.append(f"'{name}': serial {serial} is already used by '{owners[serial_key(serial)]}'.")
        else:
            owners[serial_key(serial)] = name
    return errors


#: Sections whose entries are reached by an id, so no two may share one.
ENTRY_ID_SECTIONS = ("remote_devices", "remote_outputs", "remote_inputs")


def entry_id(section: str, entry: dict) -> str:
    """The id the runtime reaches an entry of one of ``ENTRY_ID_SECTIONS`` by; '' when it has none."""
    own = str(entry.get("id") or "")
    if section == "remote_devices":
        return own
    if section == "remote_outputs":
        own = own.strip()
    address = entry.get("output_id" if section == "remote_outputs" else "input_id")
    if own or not entry.get("device_id") or not address:
        return own
    derived = f"{entry['device_id']}_{address}"
    return derived.replace("-", "_") if section == "remote_outputs" else derived


def entry_scope(section: str, entry: dict) -> str:
    """What the entry's id names: a remote cover is registered apart from the remote outputs.

    One ``cover`` and one ``switch`` may therefore share an id (and, as two
    entities of an ESPHome device do, the address on it).
    """
    return "cover" if section == "remote_outputs" and entry.get("output_type") == "cover" else "output"


def _module_serial(device: dict) -> int | None:
    if device.get("protocol") != "can":
        return None
    try:
        return int(device["can"]["serial"], 16)
    except (KeyError, TypeError, ValueError):
        return None


def _shared_keys(section: str, entries: list) -> dict[tuple[str, str, object], list[tuple[int, dict]]]:
    """The entries by each thing only one of them may have: the id and, of a CAN device, the module serial."""
    found: dict[tuple[str, str, object], list[tuple[int, dict]]] = {}
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        keys: list[tuple[str, str, object]] = [("id", entry_scope(section, entry), entry_id(section, entry))]
        if section == "remote_devices":
            keys.append(("can.serial", "", _module_serial(entry)))
        for key in keys:
            if key[2] not in ("", None):
                found.setdefault(key, []).append((index, entry))
    return found


def duplicate_entry_errors(section: str, entries: list, stored: list) -> list[str]:
    """Why a save would bring in a second entry with one id or CAN serial; empty when it would not.

    A duplicate already stored stays possible to save and to remove: the
    section must not become impossible to edit.
    """
    before = _shared_keys(section, stored)
    errors: list[str] = []
    for key, same in _shared_keys(section, entries).items():
        field, _, value = key
        if len(same) <= max(1, len(before.get(key, []))):
            continue
        (first, one), (second, other) = same[0], same[-1]
        shown = other["can"]["serial"] if field == "can.serial" else value
        errors.append(
            f"{section}[{second}].{field}: '{shown}' is used twice, by {section}[{first}] "
            f"('{one.get('name') or entry_id(section, one)}') and {section}[{second}] "
            f"('{other.get('name') or entry_id(section, other)}')"
        )
    return errors


def zigbee2mqtt_topic_errors(devices: list, controller_topics: list[str]) -> list[str]:
    """Why these bridges' base topics would clash; empty when they would not.

    A bridge takes everything under ``<base_topic>/#`` as its own, so its first
    level must not be one the controller publishes under (``controller_topics``:
    its own prefix, Home Assistant discovery), and two bridges must not share
    a base topic.
    """
    reserved = {topic.split("/", 1)[0] for topic in controller_topics if topic}
    errors: list[str] = []
    owners: dict[str, object] = {}
    for device in devices:
        if not isinstance(device, dict) or device.get("protocol") != "zigbee2mqtt":
            continue
        name = device.get("id")
        base = str((device.get("zigbee2mqtt") or {}).get("base_topic") or "zigbee2mqtt")
        first = base.split("/", 1)[0]
        if first in reserved:
            errors.append(f"'{name}': base_topic {base} is under {first}/, which this controller publishes under.")
        if base in owners:
            errors.append(f"'{name}': base_topic {base} is already used by '{owners[base]}'.")
        else:
            owners[base] = name
    return errors


class RemoteDevice(Model):
    # A null reads as "None", as config.yaml always has; see Model.nullable.
    nullable = frozenset({"id"})

    id: Str = Field(description="Device ID")
    name: str = Field(description="Device Name")
    protocol: Literal["mqtt", "esphome_api", "wled", "can", "zigbee2mqtt", "boneio_api"] = Field(description="Protocol")
    device_type: Literal["boneio_black", "esphome", "wled", "generic", "edge_input4", "zigbee2mqtt"] = Field(
        "boneio_black", description="Device Type"
    )
    mqtt: MqttBlock | None = Field(
        None, description="MQTT Protocol Settings", json_schema_extra={"x-dependencies": {"protocol": ["mqtt"]}}
    )
    esphome_api: EsphomeApiBlock | None = Field(
        None,
        description="ESPHome API Settings",
        json_schema_extra={"x-dependencies": {"protocol": ["esphome_api"]}},
    )
    wled: WledBlock | None = Field(
        None, description="WLED Settings", json_schema_extra={"x-dependencies": {"protocol": ["wled"]}}
    )
    can: CanBlock | None = Field(
        None, description="CAN Module", json_schema_extra={"x-dependencies": {"protocol": ["can"]}}
    )
    zigbee2mqtt: Zigbee2mqttBlock | None = Field(
        None,
        description="Zigbee2MQTT Bridge",
        json_schema_extra={"x-dependencies": {"protocol": ["zigbee2mqtt"]}},
    )
    boneio_api: BoneioApiBlock | None = Field(
        None,
        description="boneIO Black Native API",
        json_schema_extra={"x-dependencies": {"protocol": ["boneio_api"]}},
    )

    @model_validator(mode="before")
    @classmethod
    def _no_key_beside_the_address(cls, data: Any, info: ValidationInfo) -> Any:
        # A key or certificate pasted here would stay in config.yaml and its
        # backups. Written by hand it does not stop the start: it is not used.
        # Only the names are told, as the values may be secrets.
        block = data.get("boneio_api") if isinstance(data, dict) else None
        unknown = [key for key in block if key not in BoneioApiBlock.model_fields] if isinstance(block, dict) else []
        if unknown:
            names = ", ".join(sorted(map(repr, unknown)))
            if not (info.context or {}).get("at_start"):
                raise ValueError(
                    f"boneio_api: {names} cannot be here, only {', '.join(BoneioApiBlock.model_fields)}. "
                    "A key or certificate is never written in the configuration."
                )
            _LOGGER.warning(
                "Remote device '%s': %s in boneio_api is not used. If it is a key or a certificate, delete it "
                "from the configuration.", data.get("id"), names,
            )
        return data

    @model_validator(mode="after")
    def _block_fits_protocol(self) -> RemoteDevice:
        wrong = [
            k
            for k in ("mqtt", "esphome_api", "wled", "can", "zigbee2mqtt", "boneio_api")
            if getattr(self, k) is not None and self.protocol != k
        ]
        if wrong:
            raise refusal(
                "not_allowed_here", f"{', '.join(wrong)}: only allowed with protocol {' / '.join(wrong)}", fields=wrong
            )
        if self.protocol == "can":
            if self.can is None:
                raise ValueError("can: required with protocol can (the module's serial)")
            if self.device_type not in ("edge_input4", "boneio_black"):
                raise ValueError("device_type: protocol can is a CAN input controller (edge_input4) or a Black (boneio_black)")
            self.can.serial = self.can.serial.lower()
        if self.protocol == "boneio_api":
            if self.boneio_api is None:
                raise ValueError("boneio_api: required with protocol boneio_api (the controller's host and serial)")
            if self.device_type != "boneio_black":
                raise ValueError("device_type: protocol boneio_api is a boneIO Black (boneio_black)")
        return self


SECTION_ADAPTERS = {
    "remote_devices": section(list[RemoteDevice], "Remote devices that can be controlled from this boneIO.")
}

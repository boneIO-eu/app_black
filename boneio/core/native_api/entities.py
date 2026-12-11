"""Entities and devices of the native API, described from MQTT discovery payloads.

The controller announces every entity once, as a discovery payload carrying
private metadata (``PRIVATE_META_KEY``): what made it, its id in the
configuration, its area and the device it is on. Everything the protocol says
about an entity and its device is read from that payload. These are pure
functions: nothing here publishes, stores or logs.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from boneio.core.messaging.dispatch import PRIVATE_META_KEY
from boneio.version import __version__

if TYPE_CHECKING:
    from boneio.core.config.config_helper import ConfigHelper

PLATFORMS = frozenset({"switch", "light", "cover", "valve", "binary_sensor", "event", "sensor", "number",
                       "select", "button", "update", "climate", "water_heater", "alarm_control_panel"})
#: Sources whose entities get a device of their own on the controller. An
#: input gets one too, but only when it has an area.
CHILD_SOURCES = frozenset({"output", "cover", "group", "irrigation", "template"})
#: Sources whose devices come and go with their bus.
DYNAMIC_SOURCES = frozenset({"modbus", "can"})
#: Platforms whose entities on a CAN device get a device of their own on it.
_CAN_CHILD_PLATFORMS = frozenset({"switch", "light", "valve", "cover"})
#: (protocol field, discovery key) of the fields any entity may have.
_COMMON = (
    ("device_class", "device_class"),
    ("unit", "unit_of_measurement"),
    ("state_class", "state_class"),
    ("entity_category", "entity_category"),
    ("icon", "icon"),
)


@dataclass(frozen=True, slots=True)
class Field:
    """One piece of an entity's state: where it is and how to read it."""

    name: str           # "on", "brightness", "position", "value", "attributes", ...
    topic: str
    key: str | None     # value_json.<key>; None = raw payload; "*" = whole JSON object
    digits: int | None  # from "| round(N)"
    kind: str           # "bool" | "number" | "text" | "brightness" | "object"


@dataclass(frozen=True, slots=True)
class Entity:
    """An entity as the protocol offers it, and what is needed to read and command it."""

    id: str                        # discovery unique_id
    platform: str
    public: dict[str, Any]         # the protocol's Entity object, without state
    fields: tuple[Field, ...]
    availability: tuple[str, ...]  # topics other than <prefix>/state
    config: dict[str, Any]         # copy of the discovery payload, for the command encoder
    device: dict[str, Any]         # the protocol's Device object this entity belongs to
    via: dict[str, Any] | None     # the via-device of a child of a Modbus/CAN device


class Skipped(Exception):
    """A discovery payload the native API does not offer.

    ``reason`` is ``platform`` (not one of PLATFORMS), ``unmarked`` (no
    ``unique_id`` or no private metadata), ``remote`` (an entity of a remote
    device) or ``template`` (state the protocol cannot read).
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def parse_discovery_topic(topic: str, discovery_prefix: str, serial: str) -> tuple[str, str] | None:
    """``(platform, object_id)`` of ``<discovery_prefix>/<platform>/<serial>/<object_id>/config``.

    None for any other topic, a discovery topic of another serial included.
    """
    head = f"{discovery_prefix}/"
    if not topic.startswith(head):
        return None
    parts = topic[len(head):].split("/")
    if len(parts) != 4 or parts[1] != serial or parts[3] != "config" or not parts[0] or not parts[2]:
        return None
    return parts[0], parts[2]


def controller_device(helper: ConfigHelper) -> dict[str, Any]:
    """The controller's own Device object; ``serial`` is the hardware's, as Home Assistant gets it."""
    return {
        "id": helper.serial_number,
        "name": helper.name,
        "kind": "controller",
        "parent": None,
        "area": None,
        "model": "boneIO Black",
        "sw_version": __version__,
        "serial": helper.real_serial,
    }


def describe(platform: str, payload: Mapping[str, Any], helper: ConfigHelper) -> Entity:
    """The entity a discovery payload announces, with its device.

    ``platform`` is the one in the discovery topic. The payload is copied, so
    the caller may change it afterwards. Raises Skipped.
    """
    if platform not in PLATFORMS:
        raise Skipped("platform")
    meta = payload.get(PRIVATE_META_KEY)
    unique_id = payload.get("unique_id")
    if not unique_id or not isinstance(meta, Mapping):
        raise Skipped("unmarked")
    source = meta.get("source")
    if source == "remote":
        raise Skipped("remote")
    config = dict(payload)
    block = config.get("device") or {}
    # In child-device mode an entity has no name of its own: it is its device's.
    name = config.get("name") or block.get("name")
    device, via = _devices(platform, meta, block, name, helper)
    public: dict[str, Any] = {
        "id": unique_id,
        "platform": platform,
        "device": device["id"],
        "name": name,
        "source": source,
        "dynamic": source in DYNAMIC_SOURCES,
        "area": meta.get("area"),
        "commands": [],
    }
    public |= {field: config[key] for field, key in _COMMON if config.get(key) is not None}
    public |= _platform_fields(platform, config)
    own_state = f"{helper.topic_prefix}/state"
    availability = tuple(
        item["topic"] for item in config.get("availability", ()) if item.get("topic") != own_state
    )
    return Entity(
        id=unique_id,
        platform=platform,
        public=public,
        fields=(),
        availability=availability,
        config=config,
        device=device,
        via=via,
    )


def _devices(
    platform: str, meta: Mapping[str, Any], block: Mapping[str, Any], name: str | None, helper: ConfigHelper
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """(the entity's device, the via-device that device is on, if it is a child of one)."""
    serial = helper.serial_number
    source, config_id, parent, area = meta.get("source"), meta.get("id"), meta.get("parent"), meta.get("area")
    if source in DYNAMIC_SOURCES and parent:
        # A CAN device's entities may each have an area; the device has none.
        via = _via_device(source, parent, block, area if source == "modbus" else None, helper)
        if source == "can" and platform in _CAN_CHILD_PLATFORMS:
            return _child(f"{via['id']}_{config_id}", name or config_id, via["id"], area), via
        return via, None
    if source in CHILD_SOURCES or (source == "input" and area):
        return _child(f"{serial}_{source}_{config_id}", name or config_id, serial, area), None
    return controller_device(helper), None


def _child(device_id: str, name: str, parent: str, area: str | None) -> dict[str, Any]:
    return {"id": device_id, "name": name, "kind": "child", "parent": parent, "area": area}


def _via_device(
    source: str, parent: str, block: Mapping[str, Any], area: str | None, helper: ConfigHelper
) -> dict[str, Any]:
    """A Modbus or CAN device, the same whichever of its entities describes it.

    Its entities' device blocks disagree: a block made for the controller (it
    carries the controller's ``model_id``) has the controller's model, and an
    area's name after the device's. So model, maker and version come only from
    the device's own block, linked to the controller and without ``model_id``;
    the name from it too, or else from a Modbus block without the area's name,
    or else is the device's id.
    """
    device: dict[str, Any] = {
        "id": f"{helper.serial_number}_{source}_{parent}",
        "name": parent,
        "kind": "via",
        "parent": helper.serial_number,
        "area": area,
    }
    if "via_device" in block and "model_id" not in block:
        device["name"] = block.get("name") or parent
        device |= {key: block[key] for key in ("model", "manufacturer", "sw_version") if block.get(key)}
    elif source == "modbus" and block.get("name"):
        area_name = helper.get_area_name(area)
        device["name"] = block["name"].removesuffix(f" - {area_name}") if area_name else block["name"]
    return device


def _platform_fields(platform: str, config: Mapping[str, Any]) -> dict[str, Any]:
    """The protocol fields of the entity's platform."""
    fields: dict[str, Any] = {}
    if platform == "light":
        fields["brightness"] = "brightness_command_topic" in config
    elif platform == "cover":
        fields["position"] = "set_position_topic" in config
        fields["tilt"] = "tilt_command_topic" in config
    elif platform == "number":
        fields = {key: config[key] for key in ("min", "max", "step", "mode") if key in config}
    elif platform == "select":
        fields["options"] = list(config.get("options", ()))
    elif platform == "event":
        fields["event_types"] = list(config.get("event_types", ()))
    elif platform in ("climate", "water_heater"):
        fields["modes"] = list(config.get("modes", ()))
        fields |= {key: config[key] for key in ("min_temp", "max_temp", "temp_step") if key in config}
    elif platform == "alarm_control_panel":
        # Whether a code is asked for, never the code itself.
        fields = {
            "supported_features": list(config.get("supported_features", ())),
            "code_required": "code" in config,
            "code_arm_required": bool(config.get("code_arm_required")),
            "code_disarm_required": bool(config.get("code_disarm_required")),
        }
    if platform in ("switch", "light") and "group" in config:
        fields["members"] = list(config["group"])
    return fields

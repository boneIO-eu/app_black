"""Entities and devices of the native API, described from MQTT discovery payloads.

The controller announces every entity once, as a discovery payload carrying
private metadata (``PRIVATE_META_KEY``): what made it, its id in the
configuration, its area and the device it is on. Everything the protocol says
about an entity and its device is read from that payload. These are pure
functions: nothing here publishes, stores or logs.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from boneio.const import ONLINE
from boneio.core.auth.api_keys import KeyScope
from boneio.core.messaging.dispatch import PRIVATE_META_KEY
from boneio.core.native_api.commands import commands_for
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
#: What another controller is offered: entities of these sources on these platforms.
_CONTROLLER_SOURCES = frozenset({"output", "group", "cover", "input", "virtual_switch"})
_CONTROLLER_PLATFORMS = frozenset({"switch", "light", "valve", "cover", "event", "binary_sensor"})
#: (protocol field, discovery key) of the fields any entity may have.
_COMMON = (
    ("device_class", "device_class"),
    ("unit", "unit_of_measurement"),
    ("state_class", "state_class"),
    ("entity_category", "entity_category"),
    ("icon", "icon"),
)

#: Every template the protocol reads: a key of the JSON payload, rounded or
#: not, or the whole JSON object.
TEMPLATE = re.compile(r"^\{\{ ?value_json(?:\.(\w+)(?: ?\| ?round\((\d+)\))?| ?\| ?tojson) ?\}\}$")
#: The state of each platform: (state field, topic key, template key, kind).
#: A topic key the payload lacks falls back to ``state_topic``, then
#: ``mode_state_topic``. Fields marked by a public flag are read only when it is true.
_STATE: dict[str, tuple[tuple[str, str, str, str], ...]] = {
    "switch": (("on", "state_topic", "value_template", "bool"),),
    "binary_sensor": (("on", "state_topic", "value_template", "bool"),),
    "light": (
        ("on", "state_topic", "state_value_template", "bool"),
        ("brightness", "brightness_state_topic", "brightness_value_template", "brightness"),
    ),
    "valve": (("open", "state_topic", "value_template", "bool"),),
    "cover": (
        ("state", "state_topic", "value_template", "text"),
        ("position", "position_topic", "position_template", "number"),
        ("tilt", "tilt_status_topic", "tilt_status_template", "number"),
    ),
    "sensor": (("value", "state_topic", "value_template", "number"),),
    "number": (("value", "state_topic", "value_template", "number"),),
    "select": (("value", "state_topic", "value_template", "text"),),
    "climate": (
        ("mode", "mode_state_topic", "mode_state_template", "text"),
        ("target_temperature", "temperature_state_topic", "temperature_state_template", "number"),
        ("current_temperature", "current_temperature_topic", "current_temperature_template", "number"),
        ("action", "action_topic", "action_template", "text"),
    ),
    "water_heater": (
        ("mode", "mode_state_topic", "mode_state_template", "text"),
        ("target_temperature", "temperature_state_topic", "temperature_state_template", "number"),
        ("current_temperature", "current_temperature_topic", "current_temperature_template", "number"),
    ),
    "alarm_control_panel": (("state", "state_topic", "value_template", "text"),),
}
#: State fields read only when the entity's public flag of the same name is true.
_FLAGGED = frozenset({"brightness", "position", "tilt"})
#: What an update entity tells of itself, out of the JSON it publishes.
_UPDATE_KEYS = ("installed_version", "latest_version", "in_progress", "update_percentage", "title",
                "release_url", "release_summary")
#: (on, off) payloads of a bool field, and their defaults.
_BOOL = {"on": ("payload_on", "ON", "payload_off", "OFF"), "open": ("state_open", "open", "state_closed", "closed")}
#: Readings that mean "not known".
_UNKNOWN = frozenset({"", "unknown", "None"})
#: A payload that is not the JSON its template reads.
_BROKEN: Any = object()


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
    hidden: bool = False           # kept from Home Assistant by the configuration


class Skipped(Exception):
    """A discovery payload the native API does not offer.

    ``reason`` is ``platform`` (not one of PLATFORMS), ``unmarked`` (no
    ``unique_id`` or no private metadata), ``remote`` (an entity of a remote
    device) or ``template`` (state the protocol cannot read).
    """

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason


def offered(entity: Entity, scope: KeyScope) -> bool:
    """Whether a client with a key of ``scope`` is told of the entity and may command it.

    Home Assistant gets everything but what the configuration hides from it.
    Another controller gets this controller's own outputs, groups, covers,
    inputs and virtual switches, hidden or not. What is on another device
    (``parent``) is not passed on, nor is a group with a member that is, or
    that was not known when the group was announced (``foreign_members``).
    """
    if scope != KeyScope.CONTROLLER:
        return not entity.hidden
    meta = entity.config[PRIVATE_META_KEY]
    return (
        entity.public["source"] in _CONTROLLER_SOURCES
        and entity.platform in _CONTROLLER_PLATFORMS
        and not meta.get("parent")
        and not meta.get("foreign_members")
    )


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
    """The controller's own Device object; ``serial`` is the hardware's, only when it is known."""
    device: dict[str, Any] = {
        "id": helper.serial_number,
        "name": helper.name,
        "kind": "controller",
        "parent": None,
        "area": None,
        "model": "boneIO Black",
        "sw_version": __version__,
    }
    # ConfigHelper.real_serial stands in "blk_unknown" when the MAC could not be read.
    if helper.real_serial != "blk_unknown":
        device["serial"] = helper.real_serial
    return device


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
    # An area the configuration does not have is no area: announcing one
    # would put a device in a room no client was told about.
    area = meta.get("area")
    if area and helper.get_area_name(area) is None:
        area = None
    device, via = _devices(platform, meta, block, name, helper, area)
    public: dict[str, Any] = {
        "id": unique_id,
        "config_id": meta.get("id"),
        "platform": platform,
        "device": device["id"],
        "name": name,
        "source": source,
        "dynamic": source in DYNAMIC_SOURCES,
        "area": area,
        "commands": commands_for(platform, config),
    }
    public |= {field: config[key] for field, key in _COMMON if config.get(key) is not None}
    public |= _platform_fields(platform, config)
    try:
        fields = _fields(platform, config, public)
    except Skipped as err:
        raise Skipped("template", f"{unique_id} has a template the native API cannot read: {err}") from None
    own_state = f"{helper.topic_prefix}/state"
    availability = tuple(
        item["topic"] for item in config.get("availability", ()) if item.get("topic") != own_state
    )
    return Entity(
        id=unique_id,
        platform=platform,
        public=public,
        fields=fields,
        availability=availability,
        config=config,
        device=device,
        via=via,
        hidden=meta.get("hidden") is True,
    )


def _devices(
    platform: str,
    meta: Mapping[str, Any],
    block: Mapping[str, Any],
    name: str | None,
    helper: ConfigHelper,
    area: str | None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """(the entity's device, the via-device that device is on, if it is a child of one)."""
    serial = helper.serial_number
    source, config_id, parent = meta.get("source"), meta.get("id"), meta.get("parent")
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
    if platform in ("switch", "light", "cover") and "group" in config:
        fields["members"] = list(config["group"])
    return fields


def parse_template(template: str | None) -> tuple[str | None, int | None]:
    """``(key, digits)`` a template reads: ``(None, None)`` for none (the raw
    payload), ``("*", None)`` for the whole JSON object. Raises Skipped for any
    other template."""
    if template is None:
        return None, None
    match = TEMPLATE.match(template)
    if match is None:
        raise Skipped("template", template)
    if match.group(1) is None:
        return "*", None
    return match.group(1), int(match.group(2)) if match.group(2) else None


def _fields(platform: str, config: Mapping[str, Any], public: Mapping[str, Any]) -> tuple[Field, ...]:
    """Where each piece of the entity's state is, as its discovery payload says."""
    fields = []

    def topic_of(key: str) -> str | None:
        return config.get(key) or config.get("state_topic") or config.get("mode_state_topic")

    for name, topic_key, template_key, kind in _STATE.get(platform, ()):
        topic = topic_of(topic_key)
        if topic and (name not in _FLAGGED or public.get(name)):
            fields.append(Field(name, topic, *parse_template(config.get(template_key)), kind))
    if platform == "update" and config.get("state_topic"):
        if parse_template(config.get("value_template"))[0] not in (None, "*"):
            raise Skipped("template", config["value_template"])
        fields += [Field(key, config["state_topic"], key, None, "object") for key in _UPDATE_KEYS]
    if platform not in ("event", "button") and config.get("json_attributes_topic"):
        key, _ = parse_template(config.get("json_attributes_template"))
        fields.append(Field("attributes", config["json_attributes_topic"], key or "*", None, "object"))
    return tuple(fields)


def decode_state(
    entity: Entity, payloads: Mapping[str, Any], parsed: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """The entity's ``state`` object from the last payload of each topic; None for an event or a button.

    A field whose topic has no payload yet, or whose payload is not what its
    template reads, is null. ``parsed`` keeps each topic's JSON, so a topic
    is parsed once however many fields and entities read it; the caller
    shares it only between reads of the same payloads.
    """
    if entity.platform in ("event", "button"):
        return None
    if parsed is None:
        parsed = {}
    state: dict[str, Any] = {}
    for field in entity.fields:
        payload = payloads.get(field.topic)
        if payload is None:
            state[field.name] = None
            continue
        if field.key is None:
            raw = _text(payload)
        else:
            if field.topic not in parsed:
                parsed[field.topic] = _json(payload)
            data = parsed[field.topic]
            if not isinstance(data, Mapping):
                raw = None
            else:
                raw = data if field.key == "*" else data.get(field.key)
        state[field.name] = _value(entity.config, field, raw)
    return state


def available(entity: Entity, payloads: Mapping[str, Any]) -> bool:
    """Whether every availability topic of the entity last carried ``online``; one not heard from is offline."""
    return all(_text(payloads.get(topic)) == ONLINE for topic in entity.availability)


def _text(payload: Any) -> Any:
    """A raw payload as the broker would carry it: bytes as text, anything else as it is."""
    if isinstance(payload, (bytes, bytearray)):
        try:
            return payload.decode("utf-8")
        except UnicodeDecodeError:
            return None
    return payload


def _json(payload: Any) -> Any:
    """A payload's JSON, or _BROKEN when it is none."""
    payload = _text(payload)
    if isinstance(payload, str):
        try:
            return json.loads(payload)
        except ValueError:
            return _BROKEN
    return _BROKEN if payload is None else payload


def _value(config: Mapping[str, Any], field: Field, raw: Any) -> Any:
    """One field's value, converted as its kind says; None when not known."""
    if raw is None or isinstance(raw, str) and raw in _UNKNOWN:
        return None
    if field.kind == "object":
        return raw
    if field.kind == "bool":
        on_key, on, off_key, off = _BOOL[field.name]
        # Compared as a template renders it, so a register's 1 matches payload_on "1".
        text = str(raw)
        if text == str(config.get(on_key, on)):
            return True
        if text == str(config.get(off_key, off)):
            return False
        return None
    if field.kind == "text":
        return raw if isinstance(raw, str) else None if isinstance(raw, (Mapping, list)) else str(raw)
    number = _number(raw)
    if field.kind == "brightness":
        if not isinstance(number, (int, float)):
            return None
        return max(0, min(255, round(number * 255 / config.get("brightness_scale", 255))))
    if field.digits is not None and isinstance(number, (int, float)):
        return round(number, field.digits)
    return number


def _number(raw: Any) -> Any:
    """A reading as a number when it is one, as text when it is text, else None."""
    if isinstance(raw, bool) or isinstance(raw, (Mapping, list)):
        return None
    if isinstance(raw, (int, float)):
        return raw if math.isfinite(raw) else None
    text = str(raw)
    for kind in (int, float):
        try:
            number = kind(text)
        except ValueError:
            continue
        return number if math.isfinite(number) else None
    return text

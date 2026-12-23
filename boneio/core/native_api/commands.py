"""A client's command, turned into the MQTT topic and payload the controller already obeys.

What an entity obeys, and how, is read from its discovery payload: the command
topics, the payloads and the command template Home Assistant would use. A
command reaches the controller exactly as Home Assistant's would, so nothing
behind the topic can tell the two apart. Arguments are checked here, against
the entity's own ranges and choices, before anything is built from them.
These are pure functions.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from boneio.core.messaging.dispatch import PRIVATE_META_KEY

if TYPE_CHECKING:
    from boneio.core.native_api.entities import Entity

#: Sources whose switches and lights take TOGGLE on their command topic.
TOGGLE_SOURCES = frozenset({"output", "group", "virtual_switch", "can"})
#: Sources whose covers take the controller's own cover actions (const.cover_actions).
COVER_ACTION_SOURCES = frozenset({"cover", "can"})
#: Alarm commands, each offered when supported_features names it.
_ALARM_FEATURES = ("arm_home", "arm_away", "arm_night", "trigger")
#: A template's placeholders: {{ name }}.
_MARKER = re.compile(r"\{\{(.*?)\}\}")

Encoder = Callable[[Mapping[str, Any]], tuple[str, str]]


class CommandError(Exception):
    """A command the entity does not obey (``unsupported_command``) or whose args are wrong (``invalid_args``)."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code


def commands_for(platform: str, config: Mapping[str, Any]) -> list[str]:
    """The commands an entity with this discovery payload obeys."""
    return list(_encoders(platform, config))


def encode(entity: Entity, command: str, args: Mapping[str, Any]) -> tuple[str, str]:
    """``(topic, payload)`` that does ``command`` with ``args``. Raises CommandError.

    Only a command in the entity's own list is encoded; keys of ``args`` it
    does not take are ignored.
    """
    if not isinstance(args, Mapping):
        raise CommandError("invalid_args", "args is not an object")
    encoder = _encoders(entity.platform, entity.config).get(command)
    if encoder is None:
        raise CommandError("unsupported_command", f"{entity.id} does not obey {command!r}")
    return encoder(args)


def _encoders(platform: str, config: Mapping[str, Any]) -> dict[str, Encoder]:
    """Every command the entity obeys, with what builds its topic and payload."""
    source = (config.get(PRIVATE_META_KEY) or {}).get("source")
    topic = config.get("command_topic")
    template = config.get("command_template")
    found: dict[str, Encoder] = {}

    def send(to: str, payload: Any) -> Encoder:
        return lambda args: (to, str(payload))

    if platform == "switch" and topic and _renders(template, "value"):
        on, off = config.get("payload_on", "ON"), config.get("payload_off", "OFF")
        found["turn_on"] = send(topic, _render(template, value=on))
        found["turn_off"] = send(topic, _render(template, value=off))
        if source in TOGGLE_SOURCES:
            found["toggle"] = send(topic, "TOGGLE")
    elif platform == "light" and topic and template is None:
        on, off = config.get("payload_on", "ON"), config.get("payload_off", "OFF")
        found["turn_on"] = lambda args: _light_on(config, topic, on, off, args)
        found["turn_off"] = send(topic, off)
        if source in TOGGLE_SOURCES:
            found["toggle"] = send(topic, "TOGGLE")
    elif platform == "valve" and topic and template is None:
        found["open"] = send(topic, config.get("payload_open", "OPEN"))
        found["close"] = send(topic, config.get("payload_close", "CLOSE"))
    elif platform == "cover":
        tilt_topic = config.get("tilt_command_topic")
        if topic and template is None:
            found["open"] = send(topic, config.get("payload_open", "OPEN"))
            found["close"] = send(topic, config.get("payload_close", "CLOSE"))
            found["stop"] = send(topic, config.get("payload_stop", "STOP"))
        if position_topic := config.get("set_position_topic"):
            found["set_position"] = lambda args: (
                position_topic, _number_text(_number(args, "position", 0, 100, integer=True)),
            )
        if tilt_topic:
            found["set_tilt"] = lambda args: (tilt_topic, _number_text(_number(args, "tilt", 0, 100, integer=True)))
        if topic and template is None and source in COVER_ACTION_SOURCES:
            actions = ["toggle", "toggle_open", "toggle_close"]
            if tilt_topic:
                actions += ["tilt_open", "tilt_close", "tilt_step_open", "tilt_step_close"]
            found |= {action: send(topic, action.upper()) for action in actions}
            if tilt_topic:
                for action in ("tilt_step_open", "tilt_step_close"):
                    found[action] = lambda args, payload=action.upper(): (topic, _tilt_step(payload, args))
    elif platform == "button" and topic and template is None:
        found["press"] = send(topic, config.get("payload_press", "PRESS"))
    elif platform == "number" and topic and _renders(template, "value"):
        found["set_value"] = lambda args: (
            topic, _render(template, value=_number_text(_number(args, "value", config.get("min"), config.get("max")))),
        )
    elif platform == "select" and topic and _renders(template, "value"):
        found["select_option"] = lambda args: (
            topic, _render(template, value=_choice(args, "option", config.get("options", ()))),
        )
    elif platform in ("climate", "water_heater"):
        if mode_topic := config.get("mode_command_topic"):
            found["set_mode"] = lambda args: (mode_topic, _choice(args, "mode", config.get("modes", ())))
        if temperature_topic := config.get("temperature_command_topic"):
            found["set_temperature"] = lambda args: (temperature_topic, _number_text(
                _number(args, "temperature", config.get("min_temp"), config.get("max_temp")),
            ))
    elif platform == "alarm_control_panel" and topic and _renders(template, "action", "code"):
        features = config.get("supported_features", ())
        for command in (*(f for f in _ALARM_FEATURES if f in features), "disarm"):
            action = config.get(f"payload_{command}", command.upper())
            found[command] = lambda args, action=action: (topic, _alarm_payload(template, action, args))
    elif platform == "update" and topic:
        found["install"] = send(topic, config.get("payload_install", "INSTALL"))
    return found


def _light_on(config: Mapping[str, Any], topic: str, on: Any, off: Any, args: Mapping[str, Any]) -> tuple[str, str]:
    """ON, or a brightness on 0-255 sent on the light's own scale; brightness 0 turns it off."""
    if "brightness" not in args:
        return topic, str(on)
    brightness_topic = config.get("brightness_command_topic")
    if not brightness_topic:
        raise CommandError("invalid_args", "the light is not dimmable")
    brightness = _number(args, "brightness", 0, 255)
    if brightness == 0:
        return topic, str(off)
    return brightness_topic, str(round(brightness * config.get("brightness_scale", 255) / 255))


def _tilt_step(payload: str, args: Mapping[str, Any]) -> str:
    """The step's payload, with its size when ``step`` gives one: "TILT_STEP_OPEN 25"."""
    if "step" not in args:
        return payload
    return f"{payload} {_number_text(_number(args, 'step', 1, 100, integer=True))}"


def _alarm_payload(template: str | None, action: str, args: Mapping[str, Any]) -> str:
    code = args.get("code", "")
    if not isinstance(code, str):
        raise CommandError("invalid_args", "code is not a string")
    return action if template is None else _render(template, action=action, code=code)


def _number(
    args: Mapping[str, Any], name: str, low: float | None, high: float | None, integer: bool = False
) -> int | float:
    """A finite number in ``[low, high]`` (a bound that is None does not bound), whole when ``integer``."""
    value = args.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise CommandError("invalid_args", f"{name} is not a number")
    if integer and value != int(value):
        raise CommandError("invalid_args", f"{name} is not a whole number")
    if (low is not None and value < low) or (high is not None and value > high):
        raise CommandError("invalid_args", f"{name} is outside {low}..{high}")
    return value


def _choice(args: Mapping[str, Any], name: str, choices: Any) -> str:
    value = args.get(name)
    if not isinstance(value, str) or value not in choices:
        raise CommandError("invalid_args", f"{name} is not one of the entity's")
    return value


def _number_text(value: int | float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)


def _renders(template: str | None, *names: str) -> bool:
    """Whether every placeholder of the template is one of ``names``: nothing else is rendered."""
    if template is None:
        return True
    return "{%" not in template and all(marker.strip() in names for marker in _MARKER.findall(template))


def _render(template: str | None, **values: Any) -> str:
    """The template with each placeholder replaced by its value, escaped as in a JSON string.

    Without a template the payload is the one value itself.
    """
    if template is None:
        (value,) = values.values()
        return str(value)
    return _MARKER.sub(lambda match: json.dumps(str(values[match.group(1).strip()]))[1:-1], template)

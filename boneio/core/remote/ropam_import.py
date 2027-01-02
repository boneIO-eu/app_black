"""Reading the Home Assistant package a Ropam NeoGSM-IP-64 panel's program writes.

The panel announces nothing over MQTT, but its configuration program writes a
Home Assistant package listing every line, output and zone with its topic,
``n64/<panel id>/<what>``. This reads that file into remote inputs and
outputs: a line is read from its JSON ``val`` field, a zone is on unless
``disarmed``, an output is switched with a plain 1/0 on its command topic and
tells its state on another. Sensors and the other platforms carry numbers or
controls, not two states, so they are only counted.

The text comes from an upload: it is read with ``yaml.safe_load`` only, never
evaluated as a template, and anything not of the expected shape raises
:class:`RopamFileError` with the reason.
"""

from __future__ import annotations

import re

import yaml

from boneio.core.utils.naming import slugify_id

#: Bytes of text read at most; the panel's own file is under 20 KiB.
MAX_SIZE = 512 * 1024
#: Entries per platform read at most; the panel has 64 lines and 40 outputs.
MAX_ENTRIES = 256

IMPORTED = ("binary_sensor", "switch", "alarm_control_panel")

_TOPIC = re.compile(r"^n64/([^/#+]+)/([^/#+]+)$")
_COMMAND_TOPIC = re.compile(r"^n64/([^/#+]+)/cmd/out/\d+$")
_VALUE_KEY = re.compile(r"value_json\.(\w+)")

#: Word starts in a line's name and the class they suggest; checked in order.
_CLASSES = (
    ("pir", "motion"),
    ("ruch", "motion"),
    ("okn", "window"),
    ("drzwi", "door"),
    ("bram", "garage_door"),
    ("dym", "smoke"),
    ("zalan", "moisture"),
    ("gaz", "gas"),
    ("czad", "carbon_monoxide"),
)

#: Word starts in an output's name that say it sounds the alarm.
_SOUNDS = ("syren", "siren", "sygnal", "alarm")


class RopamFileError(ValueError):
    """The text is not a Ropam package that can be imported; the message says why."""


def _device_class(name: str) -> str | None:
    words = slugify_id(name).split("_")
    return next((cls for stem, cls in _CLASSES if any(w.startswith(stem) for w in words)), None)


def sounds(name: str) -> bool:
    """Whether an output's name says it is a siren or another sounder of the alarm."""
    return any(word.startswith(_SOUNDS) for word in slugify_id(name).split("_"))


def _value_key(template: str | None) -> str | None:
    """The JSON field a template reads; ``val`` when it reads the tamper flag too."""
    keys = _VALUE_KEY.findall(template or "")
    return "val" if "val" in keys else (keys[0] if keys else None)


def _scalar(item: dict, key: str, where: str) -> str | None:
    value = item.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise RopamFileError(f"{where}: {key} is not text.")
    return str(value)


def _package(text: str) -> dict:
    if len(text.encode("utf-8", "surrogatepass")) > MAX_SIZE:
        raise RopamFileError(f"The file is larger than {MAX_SIZE // 1024} KiB.")
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, RecursionError) as err:
        # A tag such as !include or !secret is refused here too: safe_load builds plain data only.
        reason = " ".join(str(err).split()) or type(err).__name__
        raise RopamFileError(f"The file is not YAML this can read: {reason}") from None
    if isinstance(data, dict) and "mqtt" not in data and len(data) == 1:
        data = next(iter(data.values()))  # one package: <name>: {mqtt: ...}
    mqtt = data.get("mqtt") if isinstance(data, dict) else None
    if not isinstance(mqtt, dict):
        raise RopamFileError("The file has no mqtt section of a Home Assistant package.")
    return mqtt


def parse(text: str) -> tuple[str, list[dict], dict[str, int]]:
    """The panel's id, what the file describes, and how many entries of each other platform it skipped.

    Each one is ``{kind, input_id, name, topic}`` with ``value_key``,
    ``payload_on``, ``payload_off`` and ``device_class`` where they apply;
    ``input_id`` is the last part of the topic (``in2``, ``out1``, ``part1``).
    One with a ``command_topic`` is an output that can be switched; an output
    without one, or with one that is not the panel's, is its state only.
    """
    mqtt = _package(text)
    found: list[dict] = []
    panels: set[str] = set()
    skipped: dict[str, int] = {}
    for platform, entries in mqtt.items():
        if platform not in IMPORTED:
            skipped[str(platform)] = len(entries) if isinstance(entries, list) else 1
            continue
        if entries is None:
            continue
        if not isinstance(entries, list):
            raise RopamFileError(f"{platform} is not a list.")
        if len(entries) > MAX_ENTRIES:
            raise RopamFileError(f"{platform} has more than {MAX_ENTRIES} entries; a NeoGSM-IP-64 has fewer.")
        for n, item in enumerate(entries, 1):
            where = f"{platform} {n}"
            if not isinstance(item, dict):
                raise RopamFileError(f"{where} is not a mapping.")
            topic = _scalar(item, "state_topic", where)
            if not topic:
                raise RopamFileError(f"{where} has no state_topic.")
            match = _TOPIC.match(topic)
            if match is None:
                raise RopamFileError(f"{where}: {topic} is not a Ropam topic (n64/<panel id>/<state>).")
            panels.add(match[1])
            input_id = match[2]
            name = item.get("name")
            if name is not None and not isinstance(name, str):
                raise RopamFileError(f"{where}: name is not text.")
            name = name or input_id
            found.append(_input(platform, item, where, input_id, name, topic))
    if len(panels) > 1:
        raise RopamFileError(f"The file has topics of more than one panel: {', '.join(sorted(panels))}.")
    if not found:
        raise RopamFileError("The file has nothing to import: no lines, outputs or zones.")
    return panels.pop(), found, skipped


def _availability(item: dict, panel: str) -> str | None:
    """Where the panel says ``online`` and ``offline``, when the file says so of an output."""
    told = item.get("availability")
    for one in told if isinstance(told, list) else [told]:
        topic = one.get("topic") if isinstance(one, dict) else None
        if (
            isinstance(topic, str) and (match := _TOPIC.match(topic)) and match[1] == panel
            and one.get("payload_available", "online") == "online"
            and one.get("payload_not_available", "offline") == "offline"
        ):
            return topic
    return None


def _input(platform: str, item: dict, where: str, input_id: str, name: str, topic: str) -> dict:
    entry = {"kind": platform, "input_id": input_id, "topic": topic}
    if platform == "alarm_control_panel":
        # Armed, arming, triggered: any state but disarmed.
        return {**entry, "name": f"{name} ({input_id})", "payload_off": "disarmed"}
    template = item.get("value_template")
    if template is not None and not isinstance(template, str):
        raise RopamFileError(f"{where}: value_template is not text.")
    # A switch's state words are state_on/state_off; payload_on/off are what it is sent.
    sent = _scalar(item, "payload_on", where), _scalar(item, "payload_off", where)
    on = _scalar(item, "state_on", where) or sent[0]
    off = _scalar(item, "state_off", where) or sent[1]
    command = _COMMAND_TOPIC.match(_scalar(item, "command_topic", where) or "") if platform == "switch" else None
    if command and command[1] == _TOPIC.match(topic)[1] and None not in sent and sent == (on, off):
        available = _availability(item, command[1])
        return {
            **entry, "name": name, "command_topic": command[0], "payload_on": on, "payload_off": off,
            **({"availability_topic": available} if available else {}),
        }
    value_key = _value_key(template)
    device_class = _device_class(name) if platform == "binary_sensor" else None
    return {
        **entry,
        "name": name if platform == "binary_sensor" else f"{name} ({input_id})",
        **({"value_key": value_key} if value_key else {}),
        **({"payload_on": on} if on is not None else {}),
        **({"payload_off": off} if off is not None else {}),
        **({"device_class": device_class} if device_class else {}),
    }

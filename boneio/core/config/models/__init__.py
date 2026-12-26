"""Pydantic models for the config sections that have them.

Importing this package is cheap: the models themselves are built on first
use. Building them takes 1.2 s on a BeagleBone, which a start that finds its
validated config in the cache should not pay.

Start-up and a save read a section through the same model, so what a save
accepts is what the next start loads; tests/unit/core/config/test_config_shape.py
holds that the running objects get it in the shape they always did.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterable
from typing import Any

#: Every config section, and the module holding its model, in the order the
#: panel lists them. Only that module is built when its section is checked.
_MODULES = {
    "areas": "misc",
    "usage_history": "misc",
    "client_permissions": "misc",
    "location": "misc",
    "remote_devices": "remote_devices",
    "remote_inputs": "remote_inputs",
    "remote_outputs": "remote_outputs",
    "lox_udp": "misc",
    "mqtt": "system",
    "web": "system",
    "native_api": "system",
    "mcp": "system",
    "logger": "misc",
    "oled": "misc",
    "modbus": "sensors",
    "can": "sensors",
    "modbus_devices": "sensors",
    "lm75": "sensors",
    "ina219": "sensors",
    "ina226": "sensors",
    "virtual_energy_sensor": "sensors",
    "mcp9808": "sensors",
    "mcp23017": "sensors",
    "pcf8575": "sensors",
    "pca9685": "sensors",
    "output": "outputs",
    "output_group": "output_groups",
    "binary_sensor": "inputs",
    "event": "inputs",
    "adc": "sensors",
    "cover": "covers",
    "cover_group": "cover_groups",
    "template": "templates",
    "virtual_switch": "virtual_switches",
    "schedule": "schedules",
    "threshold": "thresholds",
    "irrigation": "irrigation",
    "sensor": "sensors",
    "boneio": "system",
}
SECTIONS = frozenset(_MODULES)


def build(sections: Iterable[str]) -> None:
    """Build the models of these sections, those of them that are sections, which is most of the cost of a first read."""
    for section in SECTIONS.intersection(sections):
        importlib.import_module(f"{__name__}.{_MODULES[section]}")


def read(section: str, data: Any, *, at_start: bool = False, lenient: bool = False) -> tuple[Any, list[str]]:
    """Check one section as written, before the board mapping expands it.

    Args:
        section: One of :data:`SECTIONS`.
        data: The section. Not modified.
        at_start: Read config.yaml as start-up does, which lets a few things
            through that a save refuses (a 1-Wire address it cannot parse).
        lenient: Let through what 1.6 started with and does no harm; the
            start then tells of it (see ``config.at_start``).

    Returns:
        The section as the running objects read it (coerced, with its
        defaults), and one ``path: message`` line per error; the section is
        None when there are errors.
    """
    adapter, value, errors = _checked(section, data, at_start, lenient)
    return (None if errors else adapter.dump_python(value)), errors


def _checked(section: str, data: Any, at_start: bool = False, lenient: bool = False) -> tuple[Any, Any, list[str]]:
    """The section's adapter, the model it makes of ``data``, and the errors."""
    from pydantic import ValidationError

    module = importlib.import_module(f"{__name__}.{_MODULES[section]}")
    adapter = module.SECTION_ADAPTERS[section]
    try:
        return adapter, adapter.validate_python(data, context={"at_start": at_start, "lenient": lenient}), []
    except ValidationError as err:
        tags = getattr(module, "UNION_TAGS", frozenset())
        return adapter, None, [f"{_path(section, e['loc'], tags)}: {_message(e)}" for e in err.errors()]


def errors_of(section: str, data: Any) -> list[Any]:
    """The errors of a section read as a lenient start does, as pydantic gives them."""
    from pydantic import ValidationError

    adapter = importlib.import_module(f"{__name__}.{_MODULES[section]}").SECTION_ADAPTERS[section]
    try:
        adapter.validate_python(data, context={"at_start": True, "lenient": True})
    except ValidationError as err:
        return err.errors()
    return []


#: Sections whose entries have actions.
_WITH_ACTIONS = frozenset({"event", "binary_sensor", "remote_inputs", "virtual_switch", "schedule", "threshold"})


#: Fields of an entry that nothing read for a while, or that no entity needs to work, and what they may hold.
_ONCE_UNREAD: dict[str, dict[str, tuple[type, ...]]] = {
    "template": {"allow_frontend_control": (bool,), "area": (str, type(None))},
    "irrigation": {"area": (str, type(None))},
}


def without_unreadable(section: str, data: Any) -> tuple[Any, list[tuple[str, str]]]:
    """The section without what does not read in fields that once were not read, and the entry's name and place of each.

    Hold times, sequences and :data:`_ONCE_UNREAD`. For a start and a reload:
    a file may hold anything there from that time, and an action without its
    limit is better than a controller that does not start. A save refuses such
    a value. A null is nothing written, and is left out without a word.

    Args:
        section: One of :data:`SECTIONS`.
        data: The section. Not modified.
    """
    left_out: list[tuple[str, str]] = []
    if (fields := _ONCE_UNREAD.get(section)) and isinstance(data, list):

        def kept(entry: dict) -> dict:
            unread = [key for key, kinds in fields.items() if key in entry and not isinstance(entry[key], kinds)]
            name = entry.get("id") or entry.get("name") or ""
            left_out.extend((str(name), key) for key in unread if entry[key] is not None)
            return {key: value for key, value in entry.items() if key not in unread}

        return [kept(entry) if isinstance(entry, dict) else entry for entry in data], left_out
    if section not in _WITH_ACTIONS or not isinstance(data, list):
        return data, left_out
    from boneio.core.config.models.inputs import HOLD_TIMES, MqttSequences, hold_time

    def reads(key: str, value: Any) -> bool:
        try:
            hold_time(value) if key in HOLD_TIMES else MqttSequences.model_validate(value)
        except ValueError:
            return False
        return True

    def cleaned(value: Any, where: str, fields: frozenset[str]) -> Any:
        if isinstance(value, list):
            return [cleaned(v, f"{where}[{i}]", fields) for i, v in enumerate(value)]
        if not isinstance(value, dict):
            return value
        out = {}
        for key, inner in value.items():
            path = f"{where}.{key}" if where else str(key)
            if key in fields and not reads(key, inner):
                if inner is not None:
                    left_out.append((str(name), path))
            elif key == "actions" or where:
                out[key] = cleaned(inner, path, HOLD_TIMES)
            else:
                out[key] = inner
        return out

    entries = []
    for entry in data:
        name = (entry.get("id") or entry.get("name") or entry.get("boneio_input") or "") if isinstance(entry, dict) else ""
        entries.append(cleaned(entry, "", frozenset({"mqtt_sequences"} if section == "remote_inputs" else ())))
    return entries, left_out


def validate(section: str, data: Any) -> list[str]:
    """The errors :func:`read` finds in a section, as a save checks it."""
    return _checked(section, data)[2]


def load(section: str, data: Any) -> Any:
    """The section as the running objects read it; ``data`` must be valid."""
    value, errors = read(section, data)
    if errors:
        raise ValueError("; ".join(errors))
    return value


def _message(error: Any) -> str:
    # A message raised by our own validators reads better without the
    # "Value error, " pydantic puts in front of it; a value not among the
    # allowed ones is named, since the line it is on is not.
    message = error["msg"].removeprefix("Value error, ")
    if error["type"] == "union_tag_not_found":
        message = "it has no 'action'"
    elif error["type"] == "union_tag_invalid":
        message = f"no action is called {error['ctx']['tag']}, or the device it names is not in remote_devices"
    elif error["type"] == "literal_error":
        message += f" (got {error['input']!r})"
    return message


def _path(section: str, loc: tuple, tags: frozenset[str]) -> str:
    """``event[0].actions.single[1].boneio_output`` from a pydantic location.

    A tagged union member's location carries its tag right after its index
    (an action's type); it is not a field, so it is left out.
    """
    path = section
    previous: Any = None
    for part in loc:
        if isinstance(part, int):
            path += f"[{part}]"
        elif not (isinstance(previous, int) and part in tags):
            path += f".{part}"
        previous = part
    return path

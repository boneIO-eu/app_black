"""What a start goes on without: an entry this version refuses in a config an earlier one started with.

A controller that ran must run after an update. So a start leaves out the
smallest part that does not read, says so in the log and in the panel, and
changes no file. A save, the configuration check and a reload read the entry
as it is written and refuse it.

Only what 1.6 started with is let through: a mistake it refused as well is
still refused. Where leaving a part out would do more than 1.6 did - an action
without its condition - the whole action goes.
"""

from __future__ import annotations

import functools
import logging
from typing import Any

_LOGGER = logging.getLogger(__name__)

#: Fields 1.6 did not know, by section: it started with anything in them.
_NEW_FIELDS: dict[str, frozenset[str]] = {
    "binary_sensor": frozenset({"name"}),
    "can": frozenset({"master_node_id", "own_network"}),
    "cover": frozenset({"facade_azimuth", "facade_min_elevation"}),
    "modbus_devices": frozenset({"bus", "read_only", "entity_visibility"}),
    "mqtt": frozenset({"publish_own"}),
    "output_group": frozenset({"area"}),
    "remote_devices": frozenset({"can", "zigbee2mqtt", "boneio_api", "kind", "supports_tilt", "type"}),
    "remote_inputs": frozenset({"value_key", "payload_on", "payload_off"}),
    "schedule": frozenset({"cover"}),
}
#: The same of an action, in any section.
_NEW_IN_ACTIONS = frozenset({"effect", "effect_speed", "effect_intensity", "palette", "tilt_step"})
#: Sections 1.6 did not know.
_NEW_SECTIONS = frozenset({"cover_group", "threshold", "native_api", "mcp", "usage_history", "client_permissions"})
#: Fields an action is nothing without; or, as a condition, does more without.
_WHOLE_ACTION = frozenset({
    "action", "boneio_output", "boneio_cover", "boneio_virtual_switch", "topic", "action_mqtt_msg", "action_output",
    "action_cover", "data", "condition", "conditions", "probability",
})
#: UARTs 1.6 took and could not open: it ran without Modbus.
_NO_SUCH_UART = frozenset({"uart2", "uart3", "uart5"})

#: What each kind says in the log; the panel has its own words for them.
_SAID = {
    "action": "the action is left out, it has no '{field}'; is a key misspelt?",
    "wrong_action": "the action is left out, its '{field}' does not read",
    "target": "the action is left out, the device it names is not in remote_devices",
    "schedule": "it has no action, so it does nothing",
    "interval": "it is under a second, 1s is used",
    "number": "true and false are no numbers, 1 or 0 is used",
    "value": "it does not read and is left out",
    "delay": "a delay below 0 is left out, the action runs at once",
    "repeat": "an action with a delay cannot repeat on hold, it runs once",
    "loop": "the action is left out, the switches would set each other for ever",
    "can": "the input is left out, a CAN input is a number",
    "twice": "it is left out, a later group has the same id",
    "port": "the bus is left out, this controller has no such port",
}


def told_of(kind: str, section: str, name: str, place: str, field: str = "") -> dict[str, str]:
    """One thing the panel shows and the log says. No value is quoted but the entry's name."""
    item = {"type": "config", "kind": kind, "section": section, "id": name, "place": place, "missing": field}
    where = ", ".join(part for part in (f"{section} '{name}'" if name else section, place) if part)
    item["message"] = f"{where}: {_SAID[kind].format(field=field)}"
    _LOGGER.warning("config.yaml: %s", item["message"])
    return item


def _name(entry: Any, index: Any) -> str:
    """What to call an entry of a list."""
    known = (entry.get(key) for key in ("id", "name", "boneio_input")) if isinstance(entry, dict) else ()
    return str(next((name for name in known if name), index))


def _place(path: list) -> str:
    return "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in path).lstrip(".")


def _copied(node: Any) -> Any:
    """The containers copied and what is in them kept: a copy of a secret no longer knows that it is one."""
    if isinstance(node, dict):
        return {key: _copied(value) for key, value in node.items()}
    return [_copied(value) for value in node] if isinstance(node, list) else node


def _at(node: Any, path: list) -> Any:
    return functools.reduce(lambda held, part: held[part], path, node)


def without_dead_entries(doc: dict) -> list[dict[str, str]]:
    """Take what never ran out of a migrated config, in memory only: a mistyped key has the same shape.

    A schedule keeps its entry, with no action left.

    Returns:
        What was taken out, as the panel shows it.
    """
    from boneio.core.config.migrations.v8_dead_entries import _apply, _missing_field, refused
    from boneio.core.config.migrations.v11_remote_actions import is_legacy

    told = []
    listed = doc.get("schedule")
    schedules = [(i, entry) for i, entry in enumerate(listed if isinstance(listed, list) else []) if isinstance(entry, dict)]
    told += [told_of("schedule", "schedule", _name(entry, i), "") for i, entry in schedules if not entry.get("actions")]
    fixes = refused(doc)
    for path, value in fixes:
        section, i, *place = path
        entry = doc[section][i]
        if place[0] != "actions":
            told.append(told_of("interval", section, _name(entry, i), place[0]))
            continue
        # A list whose every action goes is one fix, any other one per action.
        at = place if value == [] else place[:-1]
        actions = _at(entry, at)
        for j in range(len(actions)) if value == [] else place[-1:]:
            told.append(told_of("action", section, _name(entry, i), _place([*at, j]), _missing_field(actions[j]) or ""))
    _apply(doc, fixes)

    for i, entry in schedules:
        actions = entry.get("actions")
        if isinstance(actions, list) and any(map(is_legacy, actions)):
            told += [told_of("target", "schedule", _name(entry, i), _place(["actions", j]))
                     for j, action in enumerate(actions) if is_legacy(action)]
            entry["actions"] = [action for action in actions if not is_legacy(action)]
    return told


def without_refused(section: str, data: Any) -> tuple[Any, list[dict[str, str]]]:
    """The section without what its model refuses though 1.6 started with it.

    Args:
        section: One of :data:`models.SECTIONS`.
        data: The section as written. Not modified.

    Returns:
        The section, None when all of it goes, and what was left out as the
        panel shows it; the section as it was, and nothing, when an error in
        it is not of that sort.
    """
    from boneio.core.config import models

    data, told = _copied(data), []
    for _ in range(50):  # one thing left out may uncover another
        errors = models.errors_of(section, data)
        if not errors:
            return data, told
        ops: dict[tuple, tuple[str, Any]] = {}
        unmended: set[tuple] = set()
        for error in errors:
            path = _raw_path(data, error["loc"])
            found = _mend(section, data, path, error)
            if found:
                ops |= {tuple(at): op for at, op in found}
            else:
                unmended.add(tuple(path))
        # A union gives an error for each of its types: one of them mended is enough.
        if any(not any(at[: len(path)] == path for at in ops) for path in unmended):
            return data, []
        for at, (kind, value) in ops.items():
            if any(at[:n] in ops and _goes(ops[at[:n]][1]) for n in range(len(at))):
                continue  # what it is in goes as a whole
            if kind:
                name, inside = (_name(data[at[0]], at[0]), at[1:]) if at and isinstance(data, list) else ("", at)
                told.append(told_of(kind, section, name, _place(list(inside)), value[0] if isinstance(value, tuple) else ""))
        if () in ops:
            return None, told
        # From the last index down, so a drop does not move what is still to come.
        for at in sorted(ops, key=lambda path: [(isinstance(p, str), p) for p in path], reverse=True):
            value = ops[at][1]
            parent = _at(data, list(at[:-1]))
            if _goes(value):
                del parent[at[-1]]
            else:
                parent[at[-1]] = value
    return data, []


def still_left_out(section: str, data: Any) -> bool:
    """Whether a start would leave anything out of a section as it is written now; the log is told again what."""
    from boneio.core.config import models

    doc = {section: _copied(data)}
    return bool(without_dead_entries(doc) or without_refused(section, doc[section])[1]
                or models.without_unreadable(section, data)[1])


def _goes(value: Any) -> bool:
    """Whether what :func:`_mend` says to write in a place is nothing."""
    return value is None or isinstance(value, tuple)


def _raw_path(data: Any, loc: tuple) -> list:
    """The part of a model error's place that is there in the data: no union tag, no missing field."""
    path: list = []
    for part in loc:
        if isinstance(data, list) and isinstance(part, int) and part < len(data) or isinstance(data, dict) and part in data:
            data = data[part]
            path.append(part)
    return path


def _mend(section: str, data: Any, path: list, error: Any) -> list[tuple[list, tuple[str, Any]]] | None:
    """What to do about one error, as (path, (kind, value)); None for an error that stays one.

    The value is what to write there, None to leave it out, or, for an action
    that goes, a tuple of the field that did not read.
    """
    kind, context = error["type"], error.get("ctx") or {}
    value = error["input"]

    if kind in ("int_type", "float_type") and isinstance(value, bool):
        return [(path, ("number", int(value)))]
    if kind == "negative_delay":
        return [([*path, "delay"], ("delay", None))]
    if kind == "repeat_with_delay":
        return [([*path, "repeat"], ("repeat", None))]
    if kind == "can_input_id":
        return [(path[:1], ("can", None))]
    if kind == "flags_set_each_other":
        return [(context["path"], ("loop", None))]
    if kind == "ids_not_unique" and section == "output_group":
        ids = [str(entry.get("id")) for entry in data]
        return [([i], ("twice", None)) for i, name in enumerate(ids) if name in ids[i + 1:]]
    if kind == "greater_than_equal" and path[-1:] == ["probability"] and value != value:
        return [(path[:-1], ("wrong_action", ("probability",)))]
    if section == "modbus" and path[1:] == ["port"] and value in _NO_SUCH_UART:
        return [(path[:1], ("port", None))]

    if section in _NEW_SECTIONS:
        if section == "client_permissions" and data is not None:
            return None  # without what does not read a client might be let do more than was meant
        if not path:
            # Not a list, or no mapping; what is wrong between its entries stays an error.
            return [([], ("" if data is None else "value", None))] if kind.endswith("_type") else None
        return [(path[:1], ("value", None))]

    # The fields it is about, each below the path; none when the path ends in the field.
    fields = context.get("fields") if kind in ("null_not_allowed", "not_allowed_here") else None
    places = [[*path, name] for name in fields] if fields else [path]
    ops = [_field_mended(section, at, error) for at in places]
    return None if None in ops else ops  # type: ignore[return-value]


def _field_mended(section: str, path: list, error: Any) -> tuple[list, tuple[str, Any]] | None:
    """:func:`_mend` for a field 1.6 did not look at."""
    in_action = "actions" in path[:2]
    if in_action:
        new = next((n for n, part in enumerate(path) if part in _NEW_IN_ACTIONS), None)
        if new is not None:
            return path[: new + 1], ("value", None)
        if section != "remote_inputs":  # whose actions 1.6 took as they came
            return None
        field = next((part for part in path[4:] if isinstance(part, str)), None)
        if len(path) == 4:
            return path, ("wrong_action", (error["loc"][-1] if error["type"] == "missing" else "action",))
        if field is None:
            return path, ("value", None)
        if error["type"] != "not_allowed_here" and field in _WHOLE_ACTION:
            return path[:4], ("wrong_action", (field,))
        return path[:5], ("value", None)
    new = next((n for n, part in enumerate(path) if part in _NEW_FIELDS.get(section, ())), None)
    return None if new is None else (path[: new + 1], ("value", None))

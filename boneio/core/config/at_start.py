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

from boneio.exceptions import Reason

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
    "remote_outputs": frozenset({"command_topic", "topic", "payload_on", "payload_off", "availability_topic"}),
    "schedule": frozenset({"cover"}),
}
#: The same of an action, in any section.
_NEW_IN_ACTIONS = frozenset({"effect", "effect_speed", "effect_intensity", "palette", "tilt_step"})
#: Sections 1.6 did not know.
_NEW_SECTIONS = frozenset({"cover_group", "threshold", "native_api", "mcp", "usage_history", "client_permissions"})
#: What is used of a field that does not read, where leaving it out would do or keep more than was meant.
_CAREFUL: dict[tuple[str, str], tuple[str, bool]] = {
    ("modbus_devices", "read_only"): ("read_only", True),
    ("usage_history", "enabled"): ("off", False),
    ("usage_history", "outputs"): ("off", False),
    ("usage_history", "covers"): ("off", False),
    ("usage_history", "inputs"): ("off", False),
}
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
    "value": "it does not read{why} and is left out",
    "read_only": "it does not read, so nothing is written to the device",
    "off": "it does not read and is taken as false",
    "delay": "a delay below 0 is left out, the action runs at once",
    "repeat": "an action with a delay cannot repeat on hold, it runs once",
    "loop": "the action is left out, the switches would set each other for ever",
    "can": "the input is left out, a CAN input is a number",
    "twice": "it is left out, a later group has the same id",
    "port": "the bus is left out, this controller has no such port",
    "taken_out": "the update took this action out, as it could never run; the original is in backups/{field}",
    "taken_out_no_copy": "the update took this action out, as it could never run",
}


def told_of(kind: str, section: str, name: str, place: str, field: str = "", why: str = "") -> dict[str, str]:
    """One thing the panel shows and the log says. No value is quoted but the entry's name."""
    item = {"type": "config", "kind": kind, "section": section, "id": name, "place": place, "missing": field}
    where = ", ".join(part for part in (f"{section} '{name}'" if name else section, place) if part)
    item["message"] = f"{where}: {_SAID[kind].format(field=field, why=f' ({why})' if why else '')}"
    _LOGGER.warning("config.yaml: %s", item["message"])
    return item


def name_of(entry: Any, index: Any) -> str:
    """What to call an entry of a list."""
    known = (entry.get(key) for key in ("id", "name", "boneio_input")) if isinstance(entry, dict) else ()
    return str(next((name for name in known if name), index))


def place_of(path: list) -> str:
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
    from boneio.core.config.migrations.v8_dead_entries import _apply, _missing_field, dead_actions, refused
    from boneio.core.config.migrations.v11_remote_actions import is_legacy

    told = []
    listed = doc.get("schedule")
    schedules = [(i, entry) for i, entry in enumerate(listed if isinstance(listed, list) else []) if isinstance(entry, dict)]
    told += [told_of("schedule", "schedule", name_of(entry, i), "") for i, entry in schedules if not entry.get("actions")]
    fixes = refused(doc)
    for fix in fixes:
        for section, i, *place in dead_actions(doc, [fix]) or [fix[0]]:
            entry = doc[section][i]
            kind, field = ("action", _missing_field(_at(entry, place)) or "") if place[0] == "actions" else ("interval", "")
            told.append(told_of(kind, section, name_of(entry, i), place_of(place), field))
    _apply(doc, fixes)

    for i, entry in schedules:
        actions = entry.get("actions")
        if isinstance(actions, list) and any(map(is_legacy, actions)):
            told += [told_of("target", "schedule", name_of(entry, i), place_of(["actions", j]))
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
        panel shows it, but for a null, which is nothing written; ``data``
        itself, and nothing, when an error in it is not of that sort.
    """
    from boneio.core.config import models

    written, data, told = data, _copied(data), []
    for _ in range(50):  # one thing left out may uncover another
        errors = models.errors_of(section, data)
        if not errors:
            return data, told
        ops: dict[tuple, tuple[str, Any]] = {}
        unmended: set[tuple] = set()
        whys: dict[tuple, list[str]] = {}
        for error in errors:
            path = _raw_path(data, error["loc"])
            found = _mend(section, data, path, error)
            if found:
                ops |= {tuple(at): op for at, op in found}
                if error["type"] != "value_error":  # whose text may quote the value
                    missing = [error["loc"][-1]] if error["type"] == "missing" else []
                    for at, _ in found:
                        inside = place_of([*path[len(at):], *missing])
                        whys.setdefault(tuple(at), []).append(f"{inside}: {error['msg']}" if inside else error["msg"])
            else:
                unmended.add(tuple(path))
        # A union gives an error for each of its types: one of them mended is enough.
        if any(not any(at[: len(path)] == path for at in ops) for path in unmended):
            return written, []
        for at, (kind, value) in ops.items():
            if any(at[:n] in ops and _goes(ops[at[:n]][1]) for n in range(len(at))):
                continue  # what it is in goes as a whole
            if kind:
                name, inside = (name_of(data[at[0]], at[0]), at[1:]) if at and isinstance(data, list) else ("", at)
                told.append(told_of(kind, section, name, place_of(list(inside)), value[0] if isinstance(value, tuple) else "",
                                    "; ".join(dict.fromkeys(whys.get(at, ())))))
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
    return written, []


def reasons_of(told: list[dict[str, str]]) -> list[Reason]:
    """What was left out, as the reasons a section is not applied in full."""
    return [Reason(item["message"], fault=item) for item in told]


def as_started(section: str, data: Any) -> tuple[Any, list[dict[str, str]]]:
    """A section as a start builds it and what it leaves out of it; None and nothing when it does not start with it."""
    from boneio.core.config import models

    doc = {section: _copied(data)}
    told = without_dead_entries(doc)
    data, refused = without_refused(section, doc[section])
    value = None if data is None else models.read(section, data, at_start=True, lenient=True)[0]
    return value, [] if value is None else told + refused


def still_left_out(section: str, data: Any) -> list[dict[str, str]]:
    """What a start would leave out of a section as it is written now, as the panel shows it."""
    from boneio.core.config import models

    doc = {section: _copied(data)}
    told = without_dead_entries(doc) + without_refused(section, doc[section])[1]
    return told + [told_of("value", section, name, place) for name, place in models.without_unreadable(section, data)[1]]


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

    if kind == "null_not_allowed":
        if "melody" in context["fields"]:  # as with one that does not read
            return [(path, ("wrong_action", ("melody",)))]
        # Nothing is written there, which is what it says without it.
        ops = [([*path, name], ("", None)) for name in context["fields"]]
        new = section in _NEW_SECTIONS and section != "client_permissions"
        return ops if new or all(_field_mended(section, at, error) for at, _ in ops) else None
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

    if section in _NEW_SECTIONS and path[1:2] != ["actions"]:
        if section == "client_permissions" and data is not None:
            return None  # without what does not read a client might be let do more than was meant
        if not path:
            # Not a list, or no mapping; what is wrong between its entries stays an error.
            return [([], ("" if data is None else "value", None))] if kind.endswith("_type") else None
        return [(path[:1], _CAREFUL.get((section, str(path[0])), ("value", None)))]

    # The fields it is about, each below the path; none when the path ends in the field.
    fields = context.get("fields") if kind == "not_allowed_here" else None
    places = [[*path, name] for name in fields] if fields else [path]
    ops = [_field_mended(section, at, error) for at in places]
    return None if None in ops else ops  # type: ignore[return-value]


def _field_mended(section: str, path: list, error: Any) -> tuple[list, tuple[str, Any]] | None:
    """:func:`_mend` for a field 1.6 did not look at."""
    in_action = "actions" in path[:2]
    if in_action:
        if path[-1] == "melody":  # without it the action would leave the buzzer on
            return path[:-1], ("wrong_action", ("melody",))
        new = next((n for n, part in enumerate(path) if part in _NEW_IN_ACTIONS), None)
        if new is not None:
            return path[: new + 1], ("value", None)
        if section not in ("remote_inputs", "threshold"):  # whose actions 1.6 took as they came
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
    return None if new is None else (path[: new + 1], _CAREFUL.get((section, path[new]), ("value", None)))

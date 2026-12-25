"""Single entries of a section: added, changed and removed by id, starting from the user's file.

A list of changes (``ops``) is one of the three forms per element::

    {"id": "lamp", "set": {"name": "Lamp"}, "unset": ["area"]}
    {"add": {"id": "fan", "boneio_output": "OUT_05", "output_type": "switch"}}
    {"id": "lamp", "remove": true}

and ``{"set": …, "unset": …}`` without an id for a section that is a single
block. The section they make has to pass every check of a whole-section save;
what is written is only what they name (see
:func:`boneio.core.config.yaml_patch.edit_entries`), so no board pin and no
default of the running configuration reaches the file.

A save, a check and a proposal, both when it is filed and when it is approved,
all go through :func:`apply_ops`, and it asks :func:`_guard` first.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException, Request
from pydantic import BaseModel

from boneio.core.config import models as config_models
from boneio.core.config.migrations.v11_remote_actions import has_legacy_actions
from boneio.core.config.modbus_buses import device_id
from boneio.core.config.models import remote_devices
from boneio.core.config.onewire_address import loaded_address
from boneio.core.config.secret_masking import MASK
from boneio.core.config.sections import (
    ACCESS_SECTIONS,
    PERSON_ONLY_SECTIONS,
    SINGLE_BLOCK_SECTIONS,
    secret_sections,
)
from boneio.core.config.yaml_patch import SectionText, YamlPatchError
from boneio.core.config.yaml_util import (
    _strip_empty_strings_deep,
    edit_section_entries,
    load_yaml_file,
    read_section,
    strip_default_values,
)
from boneio.core.manager.sensors import SensorManager
from boneio.core.utils import strip_accents
from boneio.core.utils.naming import resolve_id
from boneio.core.utils.timeperiod import plain_time_periods
from boneio.core.utils.util import sanitize_string
from boneio.webui.routes import config_core
from boneio.webui.routes.config_core import router

_LOGGER = logging.getLogger(__name__)

FORMS = '{"id": …, "set": {…}, "unset": […]}, {"add": {…}} or {"id": …, "remove": true}'
#: How many ids a refusal lists.
_LISTED_IDS = 40

#: What the board's map says of the terminal an entry names, by section: the
#: field naming it, and those that follow from it and are not written.
_TERMINALS = {
    "output": ("boneio_output", ("kind", "pin", "mcp_id", "pcf_id", "pca_id")),
    "event": ("boneio_input", ("pin", "gpiochip", "line")),
    "binary_sensor": ("boneio_input", ("pin", "gpiochip", "line")),
}
#: Keys an older file may spell a click's actions by; served, they are in ``actions``.
_FLAT_ACTIONS = re.compile(r"actions_\w+")


class Entries(BaseModel):
    changes: list[dict]


@dataclass(slots=True)
class Edit:
    """What :func:`apply_ops` made of a list of changes."""

    #: The section as the file holds it.
    stored: Any
    #: The section with the changes made.
    data: list | dict
    #: By index in ``stored`` (None: the single block), the fields named, in the order they came.
    named: dict[int | None, dict[str, None]] = field(default_factory=dict)
    removed: set[int] = field(default_factory=set)
    added: int = 0
    #: What to call the entries of ``data`` in an error, by index.
    labels: dict[int, str] = field(default_factory=dict)
    ids: list[str] = field(default_factory=list)
    #: The entries removed, each with its ids; what still names them is looked up in the whole configuration.
    gone: list[tuple[dict, tuple[str | None, str | None]]] = field(default_factory=list)
    still_used_by: list[dict] = field(default_factory=list)

    def pairs(self) -> list[tuple[Any, Any]]:
        """Each entry changed, removed or added: as stored and as it will be, None where there is none."""
        if isinstance(self.data, dict):
            return [(self.stored, self.data)]
        new = iter(self.data)
        out = []
        for index, old in enumerate(self.stored or []):
            if index in self.removed:
                out.append((old, None))
            elif (entry := next(new)) is not None and index in self.named:
                out.append((old, entry))
        return out + [(None, entry) for entry in new]

    def fields(self) -> dict[int | None, dict]:
        """The fields to write, by entry; None takes one out. One that is in the file as it is, is left out."""
        out: dict[int | None, dict] = {}
        for index, names in self.named.items():
            old = (self.stored or {}) if index is None else self.stored[index]
            new = self.data if index is None else self.data[index - sum(gone < index for gone in self.removed)]
            changes = {name: new.get(name) for name in names if not _same(old.get(name), new.get(name))}
            if changes:
                out[index] = changes
        return out

    def answer(self) -> dict:
        """What an answer says of it: the ids of what was added, and what still names what was removed."""
        return {**({"ids": self.ids} if self.added else {}),
                **({"still_used_by": self.still_used_by} if self.removed else {})}


def _same(one: Any, other: Any) -> bool:
    # Not ==, by which 1 is true.
    return json.dumps(one, sort_keys=True, default=str) == json.dumps(other, sort_keys=True, default=str)


def _refused(section: str, errors: list[str]) -> HTTPException:
    return HTTPException(
        status_code=422, detail={"message": f"Invalid changes to '{section}', nothing was changed", "errors": errors}
    )


# ----------------------------------------------------------------------- ids


def runtime_id(section: str, entry: dict) -> str | None:
    """The id the running controller knows the entry by, from its ``id`` or what stands in for one; None without."""
    entry = {k: v for k, v in entry.items() if v is not None}
    if section in ("output", "output_group", "cover", "cover_group", "event", "binary_sensor"):
        # Not at the top: the native API's package stays unloaded while the API is off.
        from boneio.core.native_api.areas import entry_id

        return entry_id(section, entry)
    if section in remote_devices.ENTRY_ID_SECTIONS:
        return remote_devices.entry_id(section, entry) or None
    if section in ("virtual_switch", "schedule"):
        return resolve_id(entry) or None
    if section == "modbus_devices":
        return device_id(entry)
    if section == "sensor" and (entry.get("id") or entry.get("address")):
        # The file may spell the address as ESPHome does; the controller runs on the kernel's form.
        return SensorManager._dallas_id({**entry, "address": loaded_address(entry.get("address"))})
    if section == "adc" and entry.get("pin"):
        return str(SensorManager._adc_id(entry))
    if section == "virtual_energy_sensor" and entry.get("name"):
        return str(entry.get("id") or sanitize_string(str(entry["name"])))
    return str(entry["id"]) if entry.get("id") else None


def _ids(section: str, entries: list) -> list[tuple[str | None, str | None]]:
    """Each entry's id as ``GET /api/config`` serves it, and as the running controller knows it."""
    served = entries
    # Only these get an id made up, on a copy.
    with contextlib.suppress(AttributeError, TypeError):  # a name that is no text, which the checks refuse
        if section in ("output", "cover", "output_group"):
            served = config_core.api_shape({section: entries})[section]
    return [
        (str(shown["id"]) if shown.get("id") not in (None, "") else None, runtime_id(section, entry))
        for shown, entry in zip(served, entries, strict=True)
    ]


def matching(ids: list[tuple[str | None, str | None]], wanted: str) -> list[int]:
    """The entries called ``wanted``: as served, else as the running controller calls them."""
    for which in (0, 1):
        found = [index for index, names in enumerate(ids) if names[which] == wanted]
        if found:
            return found
    return []


def find(section: str, entries: list, wanted: list[str]) -> set[int]:
    """The indexes of the entries with these ids.

    Raises:
        LookupError: One is not there; the text says which ids are.
    """
    ids = _ids(section, entries)
    found = {name: matching(ids, name) for name in wanted}
    if missing := [name for name in wanted if not found[name]]:
        raise LookupError(" ".join(_no_such_entry(section, ids, name, add=False) for name in missing[:3]))
    return {index for indexes in found.values() for index in indexes}


def _claims(section: str, entry: dict, names: tuple[str | None, str | None]) -> set[tuple[str, str]]:
    """What no other entry of the section may be called; the controller compares without accents and spaces."""
    scope = remote_devices.entry_scope(section, entry)
    return {(scope, strip_accents(name)) for name in names if name}


def _no_such_entry(section: str, ids: list[tuple[str | None, str | None]], wanted: str, add: bool = True) -> str:
    known = [served or running for served, running in ids]
    named = [name for name in known if name]
    text = f"there is no entry with id {wanted!r} in '{section}'. "
    if near := [name for name in named if name.lower() == wanted.lower()]:
        text += f"There is {near[0]!r}: ids are case sensitive. "
    elif named:
        more = f" and {len(named) - _LISTED_IDS} more" if len(named) > _LISTED_IDS else ""
        text += f"Its ids: {', '.join(named[:_LISTED_IDS])}{more}. "
    if len(named) < len(known):
        text += (f"{len(known) - len(named)} of its entries have no id and cannot be named: to change those, send "
                 "the whole section in 'data', each with an 'id'. ")
    return (text + 'A new entry is sent as {"add": {…}}.' if add else text).strip()


# ---------------------------------------------------------------- the changes


def _guard(section: str, stored: Any, ops: list) -> None:
    """Refuse changes nobody may make this way, whoever asks: the one place that sees every one before it is made.

    A section holding secrets or deciding access is saved whole, by a person,
    with the checks only that save makes.

    Raises:
        HTTPException: 404 for no section, 403 for one not changed entry by entry.
    """
    if section not in config_models.SECTIONS:
        raise HTTPException(status_code=404, detail=f"Not a configuration section: '{section}'")
    if section in PERSON_ONLY_SECTIONS:
        where = "under Settings > Access > API access" if section in ACCESS_SECTIONS else "under Settings > Access"
        raise HTTPException(status_code=403, detail=f"'{section}' is set by a person in the panel, {where}.")
    if section in secret_sections():
        raise HTTPException(status_code=403, detail=f"'{section}' holds secrets and is changed in the panel only.")


def _holds_mask(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_holds_mask(v) for v in value.values())
    if isinstance(value, list):
        return any(_holds_mask(v) for v in value)
    return value == MASK


def _cleaned(entry: dict) -> dict:
    """The entry as a save writes it: durations as text, nothing empty or null."""
    return strip_default_values(_strip_empty_strings_deep(plain_time_periods(copy.deepcopy(entry))))


def _meant(op: Any) -> Any:
    """The change without the optional parts a client filled in with nothing: null, false, "", {} and []."""
    return {k: v for k, v in op.items() if v or isinstance(v, int) and v is not False} if isinstance(op, dict) else op


def _shape_errors(op: Any, single: bool) -> list[str]:
    """What is wrong with one change before the section is looked at."""
    if not isinstance(op, dict):
        return [f"it is not an object: send {FORMS}."]
    if unknown := sorted(str(key) for key in op if key not in ("id", "set", "unset", "add", "remove")):
        return [f"it has {', '.join(map(repr, unknown))}, which is not one of the forms: {FORMS}. The entry's own "
                "fields go inside 'set' or 'add'."]
    if single and ("add" in op or "remove" in op):
        return ["the section is a single block, with no entries to add or remove: send 'set' and 'unset' only."]
    if "add" in op:
        if len(op) > 1:
            return ["'add' stands alone: the new entry's id goes inside it."]
        if not isinstance(op["add"], dict):
            return ["'add' is one new entry: an object of its fields. Each new entry is a change of its own."]
        if _holds_mask(op["add"]):
            return ["a value is the mask shown in place of a secret: leave that field out."]
        return []
    if not single and (not isinstance(op.get("id"), str | int) or isinstance(op["id"], bool)):
        return ["it has no 'id': name the entry by the id boneio_get_config shows, or send a new one in 'add'."]
    if "remove" in op:
        return [] if op["remove"] is True and op.keys() == {"id", "remove"} else [
            'an entry is removed by {"id": …, "remove": true} and nothing else.']
    fields, gone = op.get("set", {}), op.get("unset", [])
    if not isinstance(fields, dict) or not isinstance(gone, list) or not all(isinstance(k, str) for k in gone) or not (
        fields or gone
    ):
        return ["it needs 'set' (an object of fields) or 'unset' (a list of field names); an entry is removed by "
                '"remove": true.']
    errors = []
    if not single and ("id" in fields or "id" in gone):
        errors.append("an entry keeps its id, which other entries and Home Assistant know it by: take 'id' out of "
                      "'set' and 'unset'. For another id, remove the entry and add a new one.")
    if both := sorted(fields.keys() & set(gone)):
        errors.append(f"{', '.join(map(repr, both))} is both in 'set' and in 'unset'.")
    if _holds_mask(fields):
        errors.append("a value is the mask shown in place of a secret: leave that field out, it stays as it is.")
    return errors


def apply_ops(section: str, stored: Any, ops: Any) -> Edit:
    """The section with the changes made, in order; ``stored`` is it as the file holds it, None without one.

    Raises:
        HTTPException: 403 or 404 from :func:`_guard`; 422 naming every
            change that cannot be made, by its number and id.
    """
    _guard(section, stored, ops)
    single = section in SINGLE_BLOCK_SECTIONS
    if not isinstance(ops, list) or not ops:
        raise _refused(section, [f"'changes' is a list with one element per entry you change: {FORMS}."])
    ops = [_meant(op) for op in ops]
    if stored is not None and not isinstance(stored, dict if single else list) or (
        not single and not all(isinstance(entry, dict) for entry in stored or [])
    ):
        raise _refused(section, [f"the file holds something else in '{section}' than its settings; a person has to "
                                 "correct it in the panel's file editor."])
    errors: list[str] = []

    def label(number: int, op: Any) -> str:
        name = op.get("id") if isinstance(op, dict) else None
        if name is None and isinstance(op, dict) and isinstance(op.get("add"), dict):
            name = op["add"].get("id") or op["add"].get("name")
        return f"change {number}" + (f" (id {str(name)!r})" if name not in (None, "") else "")

    def note(number: int, op: Any, *said: str) -> None:
        errors.extend(f"{label(number, op)}: {line}" for line in said)

    if single:
        block, named = copy.deepcopy(dict(stored or {})), dict[str, None]()
        for number, op in enumerate(ops, 1):
            if wrong := _shape_errors(op, single):
                note(number, op, *wrong)
                continue
            names = dict.fromkeys([*op.get("set", {}), *op.get("unset", [])])
            if twice := sorted(names.keys() & named.keys()):
                note(number, op, f"{', '.join(map(repr, twice))} is in an earlier change too: name each field once.")
            named |= names
            _set(block, _cleaned(op.get("set", {})), names)
        if errors:
            raise _refused(section, errors)
        return Edit(stored, block, {None: named})

    before = list(stored or [])
    ids = _ids(section, before)
    entries: list[dict] = [copy.deepcopy(entry) for entry in before]
    named_by: dict[int | None, dict[str, None]] = {}
    labels: dict[int, str] = {}
    removed: dict[int, None] = {}
    fresh: list[tuple[dict, str, str]] = []
    claims: dict[tuple[str, str], None] = {}
    for entry, names in zip(before, ids, strict=True):
        claims.update(dict.fromkeys(_claims(section, entry, names)))
    terminal, from_terminal = _TERMINALS.get(section, ("", ()))

    for number, op in enumerate(ops, 1):
        if wrong := _shape_errors(op, single):
            note(number, op, *wrong)
            continue
        if "add" in op:
            entry = _cleaned(op["add"])
            if entry.get(terminal):
                for key in from_terminal:
                    entry.pop(key, None)
            (names,) = _ids(section, [entry])
            name = names[0] or names[1]
            if not name:
                note(number, op, "give the new entry an 'id': it is changed and removed by it later.")
                continue
            claimed = _claims(section, entry, names)
            if claimed & claims.keys():
                note(number, op, f"the id {name!r} is taken in '{section}'. Change that entry with "
                                 f'{{"id": {json.dumps(name)}, "set": {{…}}}}, or give the new one another "id".')
                continue
            claims.update(dict.fromkeys(claimed))
            fresh.append((entry, name, label(number, op)))
            continue
        wanted = str(op["id"])
        found = matching(ids, wanted)
        if not found:
            added = any(name == wanted for _, name, _ in fresh)
            note(number, op, "it names an entry added in the same call: put everything in that 'add'." if added
                 else _no_such_entry(section, ids, wanted))
            continue
        if len(found) > 1:
            note(number, op, f"{len(found)} entries of '{section}' have the id {wanted!r}, so it does not say which: "
                             "send the whole section in 'data', or have the person give one of them another id.")
            continue
        (index,) = found
        if index in removed or index in named_by:
            note(number, op, "an earlier change names the same entry: put everything about it in one.")
            continue
        if op.get("remove"):
            removed[index] = None
            continue
        entry, names = entries[index], dict.fromkeys([*op.get("set", {}), *op.get("unset", [])])
        labels[index] = label(number, op)
        named_by[index] = names
        fields = _cleaned(op.get("set", {}))
        if entry.get(terminal) and terminal not in names and (derived := sorted(fields.keys() & set(from_terminal))):
            note(number, op, f"{', '.join(map(repr, derived))} follows from {terminal!r}, the terminal it is "
                             f"connected to: set {terminal!r} instead.")
            continue
        if fields.get(terminal) and not _same(fields[terminal], entry.get(terminal)):
            # What was written for the old terminal would win over the new one's.
            fields = {key: value for key, value in fields.items() if key not in from_terminal}
            names |= dict.fromkeys(key for key in from_terminal if key in entry)
        if "actions" in names:
            names |= dict.fromkeys(key for key in entry if _FLAT_ACTIONS.fullmatch(key))
        _set(entry, fields, names)
        was = ids[index][1]
        if was and not entry.get("id") and runtime_id(section, entry) != was and (
            section != "modbus_devices" or re.fullmatch(r"[a-z0-9_]+", was)
        ):
            # The id comes from what just changed. Written down, what refers to the entry still finds it.
            entry["id"] = was
            names["id"] = None
    if errors:
        raise _refused(section, errors)

    kept = [index for index in range(len(entries)) if index not in removed]
    data = [entries[index] for index in kept] + [entry for entry, _, _ in fresh]
    edit = Edit(stored, data, named_by, set(removed), len(fresh), ids=[name for _, name, _ in fresh])
    for position, index in enumerate(kept):
        edit.labels[position] = labels.get(index) or (
            f"entry {ids[index][0] or ids[index][1] or position + 1!r}, which you did not change"
        )
    edit.labels |= {len(kept) + position: name for position, (_, _, name) in enumerate(fresh)}
    edit.gone = [(before[index], ids[index]) for index in removed]
    return edit


def _set(entry: dict, fields: dict, names: dict[str, None]) -> None:
    """Give ``entry`` the named fields: from ``fields``, or none."""
    for name in names:
        if name in fields:
            entry[name] = fields[name]
        else:
            entry.pop(name, None)


def touched(section: str, stored: Any, ops: list) -> dict[str, Any]:
    """The stored entries the changes name, None for one that is not there: equal ones, equal ground to stand on."""
    if section in SINGLE_BLOCK_SECTIONS:
        return {"": stored}
    entries = [entry for entry in stored if isinstance(entry, dict)] if isinstance(stored, list) else []
    ids = _ids(section, entries)
    out = {}
    for op in map(_meant, ops):
        if not isinstance(op, dict):  # a queue edited by hand
            continue
        if isinstance(op.get("add"), dict):
            (names,) = _ids(section, [_cleaned(op["add"])])
            wanted = names[0] or names[1] or ""
        else:
            wanted = str(op.get("id"))
        found = [entries[index] for index in matching(ids, wanted)]
        out[wanted] = found[0] if len(found) == 1 else found or None
    return out


# ------------------------------------------------------- what names an entry

_OUTPUTS, _COVERS, _SWITCHES, _INPUTS, _SENSORS = "output", "cover", "virtual_switch", "input", "sensor"
#: What the entries of a section are to those that name them.
_KINDS = {
    "output": _OUTPUTS, "output_group": _OUTPUTS, "remote_outputs": _OUTPUTS,
    "cover": _COVERS, "cover_group": _COVERS,
    "virtual_switch": _SWITCHES,
    "event": _INPUTS, "binary_sensor": _INPUTS, "remote_inputs": _INPUTS, "threshold": _INPUTS,
    "sensor": _SENSORS, "adc": _SENSORS, "lm75": _SENSORS, "mcp9808": _SENSORS, "ina219": _SENSORS,
    "ina226": _SENSORS, "virtual_energy_sensor": _SENSORS,
    "modbus_devices": "modbus_device", "modbus": "bus", "areas": "area", "remote_devices": "device",
    "mcp23017": "mcp", "pcf8575": "pcf", "pca9685": "pca",
}
#: Devices whose sensors are called by the device's id with their own name after it.
_WITH_SENSORS = frozenset({"modbus_devices", "ina219", "ina226", "virtual_energy_sensor"})
#: The fields that name another entry, what they name, and the only sections
#: they do it in (None: any).
_REFERENCES: dict[str, tuple[str, frozenset[str] | None]] = {
    "boneio_output": (_OUTPUTS, frozenset({"event", "binary_sensor", "remote_inputs", "virtual_switch", "schedule",
                                           "threshold"})),
    "output_id": (_OUTPUTS, frozenset({"template", "virtual_energy_sensor"})),
    "outputs": (_OUTPUTS, frozenset({"output_group", "template", "irrigation"})),
    "outputs.id": (_OUTPUTS, frozenset({"template"})),
    "valve_id": (_OUTPUTS, None),
    "open_relay": (_OUTPUTS, None),
    "close_relay": (_OUTPUTS, None),
    "pulse_output": (_OUTPUTS, None),
    "open_output": (_OUTPUTS, None),
    "close_output": (_OUTPUTS, None),
    "stop_output": (_OUTPUTS, None),
    "boneio_cover": (_COVERS, None),
    "covers": (_COVERS, frozenset({"cover_group"})),
    "cover": (_COVERS, frozenset({"schedule"})),
    "boneio_virtual_switch": (_SWITCHES, None),
    "inputs": (_INPUTS, frozenset({"template"})),
    "closed_sensor": (_INPUTS, None),
    "open_sensor": (_INPUTS, None),
    "sensor_id": (_SENSORS, None),
    "sensor_ids": (_SENSORS, None),
    "modbus_id": ("modbus_device", None),
    "bus": ("bus", frozenset({"modbus_devices"})),
    "area": ("area", None),
    "device_id": ("device", frozenset({"remote_outputs", "remote_inputs"})),
    "mcp_id": ("mcp", None),
    "pcf_id": ("pcf", None),
    "pca_id": ("pca", None),
}
#: What a condition's ``entity_id`` names, by its ``entity``.
_CONDITION_KINDS = {
    "output": _OUTPUTS, "light": _OUTPUTS, "remote_output": _OUTPUTS, "cover": _COVERS, "remote_cover": _COVERS,
    "virtual_switch": _SWITCHES, "binary_sensor": _INPUTS, "remote_input": _INPUTS,
}


def _references(section: str, value: Any, path: str = "", key: str = "") -> Iterator[tuple[str, str, str]]:
    """Every id named in an entry: the path to it, what kind of entry it names, and the id."""
    if isinstance(value, dict):
        for name, inner in value.items():
            where = f"{path}.{name}" if path else str(name)
            if name == "entity_id":
                kind = _CONDITION_KINDS.get(str(value.get("entity")))
                if kind and isinstance(inner, str):
                    yield where, kind, inner
            else:
                yield from _references(section, inner, where, f"{key}.id" if name == "id" else str(name))
    elif isinstance(value, list):
        for index, inner in enumerate(value):
            yield from _references(section, inner, f"{path}[{index}]", key)
    elif value is not None and not isinstance(value, bool):
        kind, only = _REFERENCES.get(key, ("", None))
        if kind and (only is None or section in only):
            yield path, kind, str(value)


def still_used_by(section: str, entry: dict, names: tuple[str | None, str | None], config: dict) -> list[dict]:
    """Where ``config`` still names an entry taken out of ``section``: in the fields that refer to one, not in texts."""
    kind = _KINDS.get(section)
    if section == "remote_outputs" and remote_devices.entry_scope(section, entry) == "cover":
        kind = _COVERS
    gone = {strip_accents(name) for name in names if name}

    def is_it(what: str, name: str) -> bool:
        if section in _WITH_SENSORS and what == _SENSORS:
            return any(strip_accents(name).lower().startswith(one.lower()) for one in gone)
        return what == kind and strip_accents(name) in gone

    out = []
    for where, held in config.items():
        if where not in config_models.SECTIONS:
            continue
        for index, other in enumerate(held if isinstance(held, list) else [held]):
            for path, what, name in _references(where, other):
                if is_it(what, name):
                    called = _ids(where, [other])[0] if isinstance(held, list) else (None, None)
                    out.append({"section": where, "entry": called[0] or called[1] or (
                        f"entry {index + 1}" if isinstance(held, list) else where), "field": path})
    return out


# ------------------------------------------------------------------- the save


async def read_files() -> dict:
    """The whole configuration as the files hold it, no board pins and no defaults filled in.

    Raises:
        ReasonError: They do not load.
    """
    try:
        return await asyncio.to_thread(load_yaml_file, config_core._get_app_state().yaml_config_file) or {}
    except Exception as err:
        raise config_core.ReasonError("Error loading configuration", err) from err


def _explained(section: str, errors: list[str], edit: Edit) -> list[str]:
    """Each error with the change it is about in front, by the index in its path or the terminal it quotes."""
    terminal = _TERMINALS.get(section, ("",))[0]
    out = []
    for error in errors:
        if found := re.match(rf"{section}\[(\d+)\]", error):
            label = edit.labels.get(int(found.group(1)))
        else:
            label = next((name for index, name in edit.labels.items()
                          if (at := edit.data[index].get(terminal)) and f"'{at}' not found" in error), None)
        out.append(f"{label}: {error}" if label else error)
    return out


def _with_runtime_ids(section: str, value: Any) -> Any:
    """The section with every entry under the id it runs under, so one that gets that id written down stays the same."""
    if not isinstance(value, list):
        return value
    return [{**entry, "id": known} if (known := runtime_id(section, entry)) else entry for entry in value]


async def prepare(section: str, ops: Any, key: Any = None) -> Edit:
    """The changes made and checked as a save of the whole section checks it, for ``key`` if one asks.

    Raises:
        HTTPException: As :func:`apply_ops`; 403 when the key's permissions
            do not reach that far; 422 with every reason it would not save.
    """
    return (await _prepared(section, ops, key))[0]


async def _prepared(section: str, ops: Any, key: Any) -> tuple[Edit, SectionText]:
    """:func:`prepare`, and where the section is written."""
    # The other sections too have to load: the checks look at them.
    served = await config_core.current_config()
    try:
        stored, held = await asyncio.to_thread(
            read_section, config_core._get_app_state().yaml_config_file, section)
    except Exception as err:
        raise config_core.ReasonError("Error loading configuration", err) from err
    edit = await asyncio.to_thread(apply_ops, section, stored, ops)
    if section == "output" and edit.stored is None and served.get(section):
        # One entry in the file would stand for all the outputs the board's map gives.
        raise _refused(section, ["the outputs come from the board, the file has none yet: send the whole section in "
                                 "'data' once, then change single entries."])
    if key is not None:
        config_core.refuse_changes(
            key, section, _with_runtime_ids(section, edit.stored), _with_runtime_ids(section, edit.data))
    # It takes stale fields out of the actions, in every entry; of those only what was named is written.
    if errors := await config_core.check_section(section, edit.data):
        errors = _explained(section, errors, edit)
        if has_legacy_actions({section: edit.stored}):
            errors.append("the file still spells actions on other devices the old way, which boneio_get_config shows "
                          "converted: send the whole section in 'data', as it is shown.")
        raise HTTPException(
            status_code=422, detail={"message": f"Invalid {section} configuration", "errors": errors}
        )
    for entry, names in edit.gone:
        edit.still_used_by += still_used_by(section, entry, names, {**served, section: edit.data})
    return edit, held


async def validate_entries(section: str, ops: Any) -> dict:
    """Whether the changes would be saved, and every reason they would not; nothing is written."""
    try:
        edit = await prepare(section, ops)
    except HTTPException as err:
        if err.status_code != 422:
            raise
        return {"valid": False, "errors": err.detail["errors"]}
    return {"valid": True, "errors": [], **edit.answer()}


async def save_entries(section: str, ops: Any, request: Request | None = None) -> dict:
    """Make the changes in the file; what a save answers, with ``ids`` and ``still_used_by``. Nothing is reloaded.

    Written only as long as the section is what the checks saw. Changed
    meanwhile, everything is done once more on what is there now.

    Raises:
        HTTPException: As :func:`prepare`; 409 when the section keeps
            changing; 503 when an API key's save could not be backed up.
    """
    key = getattr(getattr(request, "state", None), "api_key", None)
    config_file = config_core._get_app_state().yaml_config_file
    for attempt in range(2):
        edit, held = await _prepared(section, ops, key)
        if key is not None and not attempt:
            await config_core.back_up_for(key, section)
        previous = config_core.running_section(section, {section: edit.stored})
        added = edit.data[len(edit.data) - edit.added:] if edit.added else []
        try:
            written = await asyncio.to_thread(
                edit_section_entries, config_file, section, edit.stored, held, edit.fields(), edit.removed, added
            )
        except YamlPatchError as err:
            _LOGGER.warning("Could not change single entries of %s: %s", section, err)
            raise _refused(section, [
                "the file has this section written in a way that does not let one entry be changed safely (on one "
                "line, with a YAML anchor, or in several files): send the whole section in 'data', or have the "
                "person change it in the panel."
            ]) from err
        except Exception as err:
            _LOGGER.error("Error saving entries of '%s': %s", section, err)
            raise config_core.ReasonError("Error saving section", err) from err
        if written:
            break
    else:
        raise HTTPException(
            status_code=409,
            detail=f"'{section}' was being changed by somebody else, twice in a row. Nothing was saved: read it "
                   "again and send your changes again.",
        )
    config_core.invalidate_config_cache(section=section, section_data=edit.data)
    result = {"status": "success", "message": f"Section '{section}' saved successfully"}
    await config_core.finish_save(section, edit.data, previous, request, result)
    return result | edit.answer()


@router.post("/config/{section}/entries")
async def change_entries(section: str, body: Entries, request: Request = None):  # type: ignore[assignment]
    """Add, change and remove single entries of a section, and apply it.

    The answer is that of a save, with ``applied`` and ``not_applied`` (see
    :func:`config_core.outcome`), the ``ids`` of the entries added, and
    ``still_used_by``: where the configuration still names an entry removed.
    """
    saved = await save_entries(section, body.changes, request)
    return saved | await config_core.apply_saved(section, saved, request)

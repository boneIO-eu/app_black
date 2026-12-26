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
import functools
import json
import logging
import re
from collections.abc import Awaitable, Callable, Container, Iterable, Iterator
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from fastapi import HTTPException, Request
from pydantic import BaseModel

from boneio.core.config import models as config_models
from boneio.core.config.migrations import LEFT
from boneio.core.config.modbus_buses import device_id
from boneio.core.config.models import remote_devices
from boneio.core.config.onewire_address import loaded_address
from boneio.core.config.secret_masking import MASK, is_secret_key
from boneio.core.config.sections import (
    ACCESS_SECTIONS,
    AGENT_ENTRY_PLATFORMS,
    AGENT_SECRET_KEYS,
    PERSON_ONLY_SECTIONS,
    SINGLE_BLOCK_SECTIONS,
    secret_sections,
)
from boneio.core.config.yaml_patch import SecretsPatchError, SectionText, YamlPatchError, check_editable, edited_text
from boneio.core.config.yaml_util import (
    _strip_empty_strings_deep,
    as_upgraded,
    edit_section_entries,
    read_section,
    strip_default_values,
    with_secret_refs,
)
from boneio.core.manager.sensors import SensorManager
from boneio.core.utils import strip_accents
from boneio.core.utils.naming import resolve_id
from boneio.core.utils.timeperiod import plain_time_periods
from boneio.core.utils.util import sanitize_string
from boneio.webui import template_entries
from boneio.webui.action_validation import validate_section_actions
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
#: What the application writes of itself into a section: how far an upgrade got.
_KEPT_BY_THE_CONTROLLER = {"boneio": ("config_version", LEFT)}
#: Keys an older file may spell a click's actions by; served, they are in ``actions``.
_FLAT_ACTIONS = re.compile(r"actions_\w+")


class Entries(BaseModel):
    changes: list[dict]


@dataclass(slots=True)
class Edit:
    """What :func:`apply_ops` made of a list of changes."""

    #: The section as the file holds it.
    stored: Any
    #: The section with the changes made; entries they do not name are those of ``stored``.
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
    unknown_fields: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)
    #: Entries that run and the file lacks, see :class:`Stored`: written with the changes unless one removes them.
    unwritten: list[dict] = field(default_factory=list)
    #: By index in ``stored``, the fields whose value in the file is not told to everybody who asks.
    hidden: dict[int | None, Container[str]] = field(default_factory=dict)

    @property
    def shown(self) -> Any:
        """The section as it was served before the changes."""
        return _shown(self.stored, self.unwritten)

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
        dropped = [(entry, None) for entry, _ in self.gone if any(entry is one for one in self.unwritten)]
        return out + dropped + [(None, entry) for entry in new]

    def fields(self) -> dict[int | None, dict]:
        """The fields to write, by entry; None takes one out.

        One that is in the file as it is, is left out - not a hidden one: that
        there is nothing to write would tell what it holds.
        """
        out: dict[int | None, dict] = {}
        for index, names in self.named.items():
            old = (self.stored or {}) if index is None else self.stored[index]
            new = self.data if index is None else self.data[index - sum(gone < index for gone in self.removed)]
            hidden = self.hidden.get(index, ())
            changes = {name: new.get(name) for name in names
                       if name in hidden or not _same(old.get(name), new.get(name))}
            if changes:
                out[index] = changes
        return out

    def new(self) -> list[dict]:
        """The entries added."""
        return self.data[len(self.data) - self.added:] if self.added else []

    def changes_nothing(self) -> bool:
        """Whether the file holds all of it already."""
        return not (self.added or self.removed or self.fields() or self.unwritten)

    def answer(self) -> dict:
        """What an answer says of it: the ids of what was added, what still names what was removed, fields ignored, warnings."""
        return {**({"ids": self.ids} if self.ids else {}),
                **({"still_used_by": self.still_used_by} if self.gone else {}),
                **({"unknown_fields": self.unknown_fields} if self.unknown_fields else {}),
                **({"warnings": self.warnings} if self.warnings else {})}


def _shown(stored: Any, unwritten: list[dict]) -> Any:
    return [*stored, *unwritten] if unwritten else stored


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


def _or_data(section: str) -> str:
    """The other way than by entry, to go before what a person can do; none where the whole section is refused."""
    return "" if section in AGENT_ENTRY_PLATFORMS else "send the whole section in 'data', or "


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
        text += (f"{len(known) - len(named)} of its entries have no id and cannot be named: to change those, "
                 + ("have the person give each an 'id' in the panel. " if section in AGENT_ENTRY_PLATFORMS
                    else "send the whole section in 'data', each with an 'id'. "))
    return (text + 'A new entry is sent as {"add": {…}}.' if add else text).strip()


# ---------------------------------------------------------------- the changes


def _guard(section: str, stored: Any, ops: list) -> None:
    """Refuse changes nobody may make this way, whoever asks: the one place that sees every one before it is made.

    A section holding secrets or deciding access is saved whole, by a person,
    with the checks only that save makes. Of one in AGENT_ENTRY_PLATFORMS only
    entries of those platforms are changed. Runs before anything is said about
    how a change is written.

    Raises:
        HTTPException: 404 for no section, 403 for one not changed entry by
            entry and for an alarm, 422 for a platform that is none.
    """
    if section not in config_models.SECTIONS:
        raise HTTPException(status_code=404, detail=f"Not a configuration section: '{section}'")
    if section in PERSON_ONLY_SECTIONS:
        where = "under Settings > Access > API access" if section in ACCESS_SECTIONS else "under Settings > Access"
        raise HTTPException(status_code=403, detail=f"'{section}' is set by a person in the panel, {where}.")
    if section in AGENT_ENTRY_PLATFORMS:
        listed = ops if isinstance(ops, list) else [ops]
        if any(template_entries.alarm_op(section, stored, op) for op in listed):
            raise HTTPException(status_code=403, detail=template_entries.ALARM_IS_A_PERSONS)
        wrong = [f"{_label(number, op)}: {error}" for number, op in enumerate(listed, 1)
                 if (error := template_entries.platform_error(section, op))]
        if wrong:
            raise _refused(section, wrong)
    elif section in secret_sections():
        raise HTTPException(status_code=403, detail=f"'{section}' holds secrets and is changed in the panel only.")


def _label(number: int, op: Any) -> str:
    """What a refusal calls a change: its number, and the id it names."""
    name = op.get("id") if isinstance(op, dict) else None
    if name in (None, "") and isinstance(op, dict) and isinstance(op.get("add"), dict):
        name = op["add"].get("id") or op["add"].get("name")
    return f"change {number}" + (f" (id {str(name)!r})" if name not in (None, "") else "")


def _holds_mask(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_holds_mask(v) for v in value.values())
    if isinstance(value, list):
        return any(_holds_mask(v) for v in value)
    return value == MASK


def _secret_fields(stored: Any, held: SectionText) -> dict[int | None, Container[str]]:
    """:attr:`Edit.hidden` of a section: fields with a ``!secret`` (or a file) anywhere in them, or a key whose value is masked."""

    def hides(node: yaml.Node) -> bool:
        if node.tag.startswith("!"):  # !secret, or !include of a file that may have one
            return True
        if isinstance(node, yaml.MappingNode):
            return any(is_secret_key(key.value) or str(key.value).lower() in AGENT_SECRET_KEYS or hides(value)
                       for key, value in node.value)
        return isinstance(node, yaml.SequenceNode) and any(map(hides, node.value))

    def fields(node: yaml.Node) -> set[str]:
        pairs = node.value if isinstance(node, yaml.MappingNode) else []
        return {key.value for key, value in pairs
                if is_secret_key(key.value) or str(key.value).lower() in AGENT_SECRET_KEYS or hides(value)}

    def of(node: yaml.Node) -> Container[str]:
        # What an entry of a file of its own holds, or one that takes fields
        # over from another, is not there to look at.
        start, end = node.start_mark.index, node.end_mark.index
        return _EVERY if node.tag.startswith("!") or _MERGE.search(held.text, start, end) else fields(node)

    section = held.nodes[1]
    if section is None:
        return {}
    if section.tag.startswith("!"):
        return dict.fromkeys(range(len(stored or ())) if isinstance(stored, list) else (None,), _EVERY)
    if isinstance(section, yaml.SequenceNode):
        return {index: found for index, item in enumerate(section.value) if (found := of(item))}
    return {None: of(section)}


class _Every:
    """Holds every name."""

    def __contains__(self, name: object) -> bool:
        return True


_EVERY = _Every()
_MERGE = re.compile(r"<<\s*:")


def _half_characters(value: Any) -> bool:
    """Whether a text in it holds a lone surrogate, which no file can."""
    if isinstance(value, dict):
        return any(_half_characters(k) or _half_characters(v) for k, v in value.items())
    if isinstance(value, list):
        return any(map(_half_characters, value))
    return isinstance(value, str) and any("\ud800" <= char <= "\udfff" for char in value)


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
    if _half_characters(op):
        return ["a text holds half of a character (a lone surrogate): send whole characters."]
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
    if not single and ("id" in gone or str(fields.get("id", op["id"])) != str(op["id"])):
        errors.append("an entry keeps its id, which other entries and Home Assistant know it by: take 'id' out of "
                      "'set' and 'unset'. For another id, remove the entry and add a new one.")
    if both := sorted(fields.keys() & set(gone)):
        errors.append(f"{', '.join(map(repr, both))} is both in 'set' and in 'unset'.")
    if _holds_mask(fields):
        errors.append("a value is the mask shown in place of a secret: leave that field out, it stays as it is.")
    return errors


def apply_ops(
    section: str, stored: Any, ops: Any, hidden: dict[int | None, Container[str]] | None = None, filed: bool = False,
    unwritten: list[dict] | None = None,
) -> Edit:
    """The section with the changes made, in order; ``stored`` is it as the file holds it, None without one.

    Args:
        hidden: See :attr:`Edit.hidden`.
        filed: The changes were checked when they were proposed: an entry to
            remove that is gone was removed since, and is no mistake.
        unwritten: See :attr:`Edit.unwritten`.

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

    def note(number: int, op: Any, *said: str) -> None:
        errors.extend(f"{_label(number, op)}: {line}" for line in said)

    if single:
        block, named = copy.deepcopy(dict(stored or {})), dict[str, None]()
        for number, op in enumerate(ops, 1):
            if wrong := _shape_errors(op, single):
                note(number, op, *wrong)
                continue
            names = dict.fromkeys([*op.get("set", {}), *op.get("unset", [])])
            if twice := sorted(names.keys() & named.keys()):
                note(number, op, f"{', '.join(map(repr, twice))} is in an earlier change too: name each field once.")
            if kept := [name for name in _KEPT_BY_THE_CONTROLLER.get(section, ())
                        if name in names and not _same(op.get("set", {}).get(name), (stored or {}).get(name))]:
                note(number, op, f"{', '.join(map(repr, kept))}: the controller keeps it by itself, leave it as it is.")
            named |= names
            _set(block, _cleaned(op.get("set", {})), names)
        if errors:
            raise _refused(section, errors)
        edit = Edit(stored, block, {None: named}, hidden=hidden or {})
        edit.unknown_fields = _unknown_fields(section, section, block, named, stored or {})
        return edit

    before = [*(stored or []), *(unwritten or [])]
    ids = _ids(section, before)
    entries: list[dict] = list(before)
    named_by: dict[int | None, dict[str, None]] = {}
    labels: dict[int, str] = {}
    removed: dict[int, None] = {}
    fresh: list[tuple[dict, str, str]] = []
    there: list[str] = []
    unknown: list[dict] = []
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
            unknown += _unknown_fields(section, name, entry, entry, {})
            same = matching(ids, name)
            if len(same) == 1 and same[0] not in (hidden or {}) and _same(before[same[0]], entry):
                there.append(name)  # sent again, or somebody added it meanwhile
                continue
            if claimed & claims.keys():
                note(number, op, f"the id {name!r} is taken in '{section}'. Change that entry with "
                                 f'{{"id": {json.dumps(name)}, "set": {{…}}}}, or give the new one another "id".')
                continue
            claims.update(dict.fromkeys(claimed))
            fresh.append((entry, name, _label(number, op)))
            continue
        wanted = str(op["id"])
        found = matching(ids, wanted)
        if not found and op.get("remove") and filed:
            continue
        if not found:
            added = any(name == wanted for _, name, _ in fresh)
            note(number, op, "it names an entry added in the same call: put everything in that 'add'." if added
                 else _no_such_entry(section, ids, wanted))
            continue
        if len(found) > 1:
            note(number, op, f"{len(found)} entries of '{section}' have the id {wanted!r}, so it does not say which: "
                             f"{_or_data(section)}have the person give one of them another id.")
            continue
        (index,) = found
        if index in removed or index in named_by:
            note(number, op, "an earlier change names the same entry: put everything about it in one.")
            continue
        if op.get("remove"):
            removed[index] = None
            continue
        entries[index] = copy.deepcopy(entries[index])
        op = {**op, "set": {key: value for key, value in op.get("set", {}).items() if key != "id"}}
        entry, names = entries[index], dict.fromkeys([*op["set"], *op.get("unset", [])])
        labels[index] = _label(number, op)
        named_by[index] = names
        fields = _cleaned(op["set"])
        unknown += _unknown_fields(section, wanted, fields, names, entry)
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
    in_file = len(stored or [])
    edit = Edit(stored, data, {index: names for index, names in named_by.items() if index < in_file},
                {index for index in removed if index < in_file}, len(fresh) + sum(index >= in_file for index in kept),
                ids=there + [name for _, name, _ in fresh], unknown_fields=unknown, unwritten=unwritten or [],
                hidden=hidden or {})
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


# ------------------------------------------------- fields nobody will read


@cache
def _entry_schema(section: str) -> tuple[dict, dict]:
    """The published schema of an entry of the section, or of the section when it is a single block, and its definitions."""
    path = Path(__file__).resolve().parent.parent / "schema" / f"{section}.schema.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    schema = document["properties"][section]
    return (schema if section in SINGLE_BLOCK_SECTIONS else schema["items"]), document.get("$defs", {})


def _unread(value: Any, schemas: list[dict], definitions: dict, path: str = "") -> Iterator[str]:
    """The path of every key in ``value`` that none of the schemas it may follow has."""
    waiting, flat = list(schemas), []
    while waiting:
        schema = waiting.pop()
        if "$ref" in schema:
            waiting.append(definitions[schema["$ref"].rsplit("/", 1)[-1]])
        waiting += [*schema.get("oneOf", ()), *schema.get("anyOf", ())]
        flat.append(schema)
    if isinstance(value, list):
        inner = [schema["items"] for schema in flat if isinstance(schema.get("items"), dict)]
        for index, item in enumerate(value):
            yield from _unread(item, inner, definitions, f"{path}[{index}]")
    elif isinstance(value, dict):
        known = [schema["properties"] for schema in flat if schema.get("properties")]
        if not known:
            return  # a table with names of its own as keys
        for name, item in value.items():
            where = f"{path}.{name}" if path else str(name)
            fields = [properties[name] for properties in known if name in properties]
            if fields:
                yield from _unread(item, fields, definitions, where)
            else:
                yield where


def _unknown_fields(section: str, entry: str, fields: dict, names: Iterable[str], stored: dict) -> list[dict]:
    """What a change names and the controller has no use for: said, not refused, as the file may hold it."""
    schema, definitions = _entry_schema(section)
    out = []
    platform = {**stored, **fields}.get("platform") if section in AGENT_ENTRY_PLATFORMS else None
    own = {*template_entries.COMMON_FIELDS, *template_entries.PLATFORM_FIELDS.get(platform, ())} if platform else None
    for name in names:
        if own is not None and name not in own and name in schema.get("properties", {}):
            out.append({"entry": entry, "field": name, "hint": f"a {platform} has no such field"})
            continue
        top = {name: fields[name]} if name in fields else {} if name in stored else {name: None}
        for path in _unread(top, [schema], definitions):
            if _FLAT_ACTIONS.fullmatch(path):
                continue
            parent = re.split(r"[.\[]", name)[0]
            if path == name and parent != name:
                hint = f"a name with a dot is no path: set the whole '{parent}'"
            else:
                hint = "the controller ignores it" if name in fields else "there is no such field"
            out.append({"entry": entry, "field": path, "hint": hint})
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
#: The kinds of command topic (``<prefix>/cmd/<kind>/<id>/...``) an entry answers to.
_COMMANDS = {_OUTPUTS: ("output", "group"), _COVERS: ("cover",), _SWITCHES: ("virtual_switch",)}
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
            elif name == "topic" and isinstance(inner, str):
                yield where, "topic", inner
            else:
                yield from _references(section, inner, where, f"{key}.id" if name == "id" else str(name))
    elif isinstance(value, list):
        for index, inner in enumerate(value):
            yield from _references(section, inner, f"{path}[{index}]", key)
    elif value is not None and not isinstance(value, bool):
        kind, only = _REFERENCES.get(key, ("", None))
        if kind and (only is None or section in only):
            yield path, kind, str(value)


def still_used_by(
    section: str, entry: dict, names: tuple[str | None, str | None], config: dict, topic_prefix: str = ""
) -> list[dict]:
    """Where ``config`` still names an entry taken out of ``section``: in the fields that refer to one, not in texts.

    An MQTT topic counts when it is the entry's own command topic, under
    ``topic_prefix``.
    """
    kind = _KINDS.get(section)
    if section == "remote_outputs" and remote_devices.entry_scope(section, entry) == "cover":
        kind = _COVERS
    gone = {strip_accents(name) for name in names if name}
    topics = tuple(f"{topic_prefix}/cmd/{what}/{name}/" for name in names if name
                   for what in _COMMANDS.get(kind or "", ())) if topic_prefix else ()
    # Every other thing a sensor's id may begin with; the longest one says whose it is.
    others = {strip_accents(name).lower() for where in _KINDS
              if section in _WITH_SENSORS and _KINDS[where] in (_SENSORS, "modbus_device")
              for one in _ids(where, [e for e in config.get(where) or [] if isinstance(e, dict)]) for name in one if name}

    def is_it(what: str, name: str) -> bool:
        if what == "topic":
            return name.startswith(topics) if topics else False
        if section in _WITH_SENSORS and what == _SENSORS:
            asked = strip_accents(name).lower()
            mine = max((len(one) for one in gone if asked.startswith(one.lower())), default=0)
            return mine > max((len(one) for one in others if asked.startswith(one)), default=0)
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


@dataclass(frozen=True, slots=True)
class Stored:
    """A section as the file holds it: read, as text, and what of it is not told."""

    value: Any
    text: SectionText
    hidden: dict[int | None, Container[str]]
    #: Entries an upgrade added and could not write yet: they run, and whoever asks is served them.
    unwritten: list[dict]

    @property
    def shown(self) -> Any:
        """The section as it is served."""
        return _shown(self.value, self.unwritten)


def read_stored(section: str) -> Stored:
    """The section from the file, no board pins and no defaults filled in; not on the event loop.

    Raises:
        ReasonError: It does not load.
        HTTPException: 422 when the file still has an older shape of it than
            what is served: changes decided on the one do not fit the other.
    """
    config_file = config_core._get_app_state().yaml_config_file
    try:
        value, held = read_section(config_file, section)
        runs = as_upgraded(config_file, (held.named_in or (None, held.text))[1], section, value)
    except Exception as err:
        raise config_core.ReasonError("Error loading configuration", err) from err
    unwritten = []
    # Of a section nobody changes by entry the guard says that.
    if not _same(runs, value) and (section in AGENT_ENTRY_PLATFORMS or section not in secret_sections()):
        if section != "output" or not isinstance(value, list) or not _same(runs[: len(value)], value):
            raise _refused(section, [
                f"an upgrade could not change '{section}' in the file yet, and boneio_get_config shows it as it runs: "
                f"{_or_data(section)}have the person save it once in the panel. After that single entries can be changed."])
        unwritten = runs[len(value):]
    return Stored(value, held, _secret_fields(value, held), unwritten)


def preview(section: str, ops: Any, stored: Stored) -> Edit:
    """The changes of a proposal as they would be written, without the checks of the whole section.

    For the list of proposals: whether they can be made, and in this file; the
    rest is checked as one is approved. Not on the event loop.

    Raises:
        HTTPException: As :func:`apply_ops`, or the file cannot be changed so.
    """
    edit = apply_ops(section, stored.value, ops, stored.hidden, filed=True, unwritten=stored.unwritten)
    if edit.changes_nothing():
        return edit
    if section in ("event", "binary_sensor", "threshold"):
        # As the save does it: without the fields another kind of action left behind.
        with contextlib.suppress(AttributeError, KeyError, TypeError):
            validate_section_actions(section, [new for _, new in edit.pairs() if new is not None])
    try:
        check_editable(stored.text, edit.fields(), edit.removed, edit.new())
    except YamlPatchError as err:
        raise _not_by_entry(section, err) from err
    return edit


def _explained(section: str, errors: list[str], edit: Edit) -> list[str]:
    """Each error with the change it is about in front, by the index in its path or the terminal or name it quotes."""
    terminal = _TERMINALS.get(section, ("",))[0]
    out = []
    for error in errors:
        if found := re.match(rf"{section}\[(\d+)\]", error):
            label = edit.labels.get(int(found.group(1)))
        else:
            about = [name for index, name in edit.labels.items() if (at := edit.data[index].get(terminal)) and (
                f"'{at}' not found" in error or error.startswith(f"Entity '{edit.data[index].get('name', at)}', "))]
            # Two entries may have one name: better none said than the wrong one.
            label = about[0] if len(about) == 1 or (about and "not found" in error) else None
        out.append(f"{label}: {error}" if label else error)
    return out


def _with_runtime_ids(section: str, value: Any) -> Any:
    """The section with every entry under the id it runs under, so one that gets that id written down stays the same."""
    if not isinstance(value, list):
        return value
    return [{**entry, "id": known} if (known := runtime_id(section, entry)) else entry for entry in value]


def _check_running(section: str, edit: Edit, config: dict) -> list[str]:
    """Why a changed or new template could not run, as ``section[index].path: message``; warnings go into ``edit``."""
    manager = config_core._get_app_state().manager
    before = [(old, edit.named.get(index)) for index, old in enumerate(edit.stored or []) if index not in edit.removed]
    out = []
    for position, (old, names) in enumerate([*before, *((None, entry) for entry in edit.new())]):
        if names is None:
            continue
        entry = edit.data[position]
        errors, warnings = template_entries.entry_errors(section, entry, old, names, manager, {**config, section: edit.data})
        out += [f"{section}[{position}].{path}: {what}" for path, what in errors]
        edit.warnings += [{"entry": str(entry.get("id")), "field": path, "warning": what} for path, what in warnings]
    return out


async def prepare(section: str, ops: Any, filed: bool = False, by_key: bool = False) -> Edit:
    """The changes made and checked as a save checks them, the text of the file included.

    What passes here is saved; changes that the file holds already are not
    checked, as nothing would be written.

    Args:
        filed: See :func:`apply_ops`.
        by_key: The changes are an API key's, whoever saves them: the outputs
            of an alarm are closed to them.

    Raises:
        HTTPException: As :func:`apply_ops`; 422 with every reason it would
            not save.
    """
    return (await _prepared(section, ops, None, filed, by_key))[0]


async def _prepared(
    section: str, ops: Any, key: Any, filed: bool, by_key: bool
) -> tuple[Edit, SectionText, str | None]:
    """:func:`prepare`, with where the section is written and the file's new text (None: nothing to write).

    ``key`` is the key that saves: 403 when its permissions do not reach that far.
    """
    # The other sections too have to load: the checks look at them.
    served = await config_core.current_config()
    stored = await asyncio.to_thread(read_stored, section)
    held = stored.text
    edit = await asyncio.to_thread(apply_ops, section, stored.value, ops, stored.hidden, filed, stored.unwritten)
    if edit.changes_nothing():
        return edit, held, None
    if section == "output" and edit.stored is None and served.get(section):
        # One entry in the file would stand for all the outputs the board's map gives.
        raise _refused(section, ["the outputs come from the board, the file has none yet: send the whole section in "
                                 "'data' once, then change single entries."])
    if key is not None:
        config_core.refuse_changes(
            key, section, _with_runtime_ids(section, edit.shown), _with_runtime_ids(section, edit.data))
    # It takes stale fields out of the actions, in every entry; of those only what was named is written.
    edit.data = copy.deepcopy(edit.data)
    errors = await config_core.check_section(section, edit.data)
    if section in ("template", "irrigation"):
        errors += _check_running(section, edit, served)
    if by_key and not errors:
        errors = await config_core.alarm_output_errors(section, edit.data)
    if errors:
        raise HTTPException(status_code=422, detail={
            "message": f"Invalid {section} configuration", "errors": _explained(section, errors, edit)})
    try:
        new = await asyncio.to_thread(edited_text, held, edit.fields(), edit.removed, edit.new())
        await asyncio.to_thread(with_secret_refs, edit.stored, held, edit.fields(), store=False)
    except YamlPatchError as err:
        raise _not_by_entry(section, err) from err
    prefix = getattr(config_core._get_app_state().manager.config_helper, "topic_prefix", None)
    for entry, names in edit.gone:
        edit.still_used_by += still_used_by(section, entry, names, {**served, section: edit.data},
                                            prefix if isinstance(prefix, str) else "")
    return edit, held, new


def _not_by_entry(section: str, err: YamlPatchError) -> HTTPException:
    """The refusal of a change to a section whose text cannot be changed entry by entry."""
    _LOGGER.warning("Could not change single entries of %s: %s", section, err)
    if isinstance(err, SecretsPatchError):
        return _refused(section, [f"a value is kept in secrets.yaml, and {err}: that is a person's to do."])
    return _refused(section, [f"the file cannot be changed entry by entry here: {err}; {_or_data(section)}have the "
                              "person change it in the panel."])


async def validate_entries(section: str, ops: Any, by_key: bool = False) -> dict:
    """Whether the changes would be saved, and every reason they would not; nothing is written."""
    try:
        edit = await prepare(section, ops, by_key=by_key)
    except HTTPException as err:
        if err.status_code != 422:
            raise
        return {"valid": False, "errors": err.detail["errors"]}
    return {"valid": True, "errors": [], **edit.answer()}


async def save_entries(
    section: str,
    ops: Any,
    request: Request | None = None,
    filed: bool = False,
    back_up: Callable[[], Awaitable[Any]] | None = None,
    by_key: bool = False,
) -> dict:
    """Make the changes in the file; what a save answers, and :meth:`Edit.answer`. Nothing is reloaded.

    Written only as long as the section is what the checks saw. Changed
    meanwhile, everything is done once more on what is there now. When the
    file holds all of it already, nothing is written or backed up, and unless
    the controller does not run it yet the answer has ``applied`` in it: there
    is nothing to reload.

    Args:
        filed: See :func:`apply_ops`.
        back_up: Makes the way back, just before the write; the one of an API
            key's save when a key asks.
        by_key: See :func:`prepare`; a key that saves is one.

    Raises:
        HTTPException: As :func:`prepare`; 409 when the section keeps
            changing; 503 when an API key's save could not be backed up.
    """
    key = getattr(getattr(request, "state", None), "api_key", None)
    if key is not None:
        back_up = functools.partial(config_core.back_up_for, key, section)
    config_file = config_core._get_app_state().yaml_config_file
    by_key = by_key or key is not None
    for _ in range(2):
        stamp = await config_core.files_stamp() if by_key else None
        edit, held, new = await _prepared(section, ops, key, filed, by_key)
        if new is None:
            return {"status": "success", "message": f"Nothing to change: '{section}' holds this already",
                    **await config_core.standing(section), **edit.answer()}
        if back_up is not None:
            await back_up()
            back_up = None
        previous = config_core.running_section(section, {section: edit.shown})
        write = functools.partial(edit_section_entries, config_file, section, edit.stored, held, edit.fields(),
                                  edit.removed, edit.new(), new)
        if by_key:
            write = functools.partial(config_core.still_a_keys, stamp, {section: lambda _, made=edit.data: made}, write)
        try:
            written = await asyncio.to_thread(write)
        except config_core.ChangedMeanwhile:
            written = False  # looked at once more on what is there now, which tells why it is refused, if it is
        except YamlPatchError as err:
            raise _not_by_entry(section, err) from err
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
    :func:`config_core.outcome`), the ``ids`` of the entries added,
    ``still_used_by``: where the configuration still names an entry removed,
    ``unknown_fields``: what was sent and the controller ignores, and
    ``warnings``: what works, but maybe not as meant.
    """
    saved = await save_entries(section, body.changes, request)
    return saved | await config_core.apply_saved(section, saved, request)

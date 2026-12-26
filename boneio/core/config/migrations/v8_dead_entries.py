"""Migration v8: Remove what never ran and the section models refuse.

Cerberus loaded these; the section models that check config.yaml from 1.7
do not. Each one did nothing at runtime, so removing it changes nothing the
controller does:

- an action with no ``action``, or without a field its type needs (Cerberus'
  ``required_if`` only checked fields that were present);
- ``pin`` on an input that names a ``boneio_input`` — the board mapping
  writes its own pin over it;
- a Modbus ``update_interval`` under a second, which the coordinator never
  honoured, raised to ``1s``.

An action that names its output or cover by ``pin``, as before 1.0, did run
and is not one of them: the key becomes ``boneio_output`` or ``boneio_cover``.

Before:
    event:
      - boneio_input: in_01
        pin: P8_37
        actions:
          single:
            - action: output
            - boneio_output: out_01
After:
    event:
      - boneio_input: in_01
        actions:
          single: []

A schedule keeps its actions when none of them can stay: without any it is
refused, and as written both this version and an earlier one start with it.
Anything else the models refuse is left for the recovery panel: a fix that
needs a guess at what was meant is not a migration's to make. The files are
edited on lines, so comments and ``!secret`` survive; each changed file is
copied to ``backups/<name>.pre-v8`` first, and an edit that would not read
back as intended is not written.
"""

from __future__ import annotations

import copy
import functools
import logging
import re
from pathlib import Path
from typing import Any

import yaml

from boneio.core.config.migrations import edit_scalars, in_place_of, note_taken_out, register_migration, replace_files
from boneio.core.config.yaml_compat import FastSafeLoader

_LOGGER = logging.getLogger(__name__)

_ACTION_SECTIONS = ("event", "binary_sensor", "remote_inputs", "virtual_switch", "schedule")
_INPUT_SECTIONS = ("event", "binary_sensor")
_DROP = object()


#: The key an action names its target by; ``pin`` was read when it was not there.
_TARGETS = {"output": "boneio_output", "cover": "boneio_cover"}


def _pin_of(action: dict) -> str | None:
    """What the ``pin`` of an action should be called; None when it is no target, which is a text."""
    target = _TARGETS.get(str(action.get("action")).lower())
    pin = action.get("pin")
    return target if target and pin and isinstance(pin, str) and not action.get(target) else None


def has_pins(doc: dict) -> bool:
    """Whether an action names its target by ``pin``."""
    return any(_pin_of(action) for action in _actions(doc))


def _actions(doc: dict) -> list[dict]:
    """Every action of a config."""
    return [
        action
        for section in _ACTION_SECTIONS
        for item in (doc[section] if isinstance(doc.get(section), list) else [])
        if isinstance(item, dict) and (actions := item.get("actions"))
        for listed in (actions.values() if isinstance(actions, dict) else [actions])
        for action in (listed if isinstance(listed, list) else [])
        if isinstance(action, dict)
    ]


def name_targets(doc: dict) -> dict:
    """Call the ``pin`` of an action what it is; the actions are changed in place."""
    for action in _actions(doc):
        if target := _pin_of(action):
            action.pop(target, None)
            renamed = {target if key == "pin" else key: value for key, value in action.items()}
            action.clear()
            action.update(renamed)
    return doc


def _pins(_section: str, node: yaml.Node) -> list[tuple[int, int, str]]:
    """The same as edits of a file: each such ``pin`` below ``node``."""
    if isinstance(node, yaml.SequenceNode):
        return [edit for item in node.value for edit in _pins(_section, item)]
    if not isinstance(node, yaml.MappingNode):
        return []
    held = {key.value: value.value for key, value in node.value if value.tag == "tag:yaml.org,2002:str"}
    target = _pin_of(held)
    return [in_place_of(key, target) for key, _ in node.value if target and key.value == "pin"] + [
        edit for _, value in node.value for edit in _pins(_section, value)]


@functools.cache
def _action_adapter() -> Any:
    from pydantic import TypeAdapter

    from boneio.core.config.models.inputs import Action

    return TypeAdapter(Action)


def _missing_field(action: Any) -> str | None:
    """The field of its own that is all the model refuses an action for, which makes it a dead one.

    A gap deeper down — a condition without its ``type`` — is not one: the
    action itself ran, so the recovery panel reports it instead.
    """
    from pydantic import ValidationError

    if not isinstance(action, dict) or _pin_of(action):
        return None
    try:
        # A start reads an empty text as nothing written.
        _action_adapter().validate_python({key: value for key, value in action.items() if value != ""})
    except ValidationError as err:
        # (type tag, field) is a field of the action itself.
        errors = err.errors()
        if all(e["type"] == "union_tag_not_found" or (e["type"] == "missing" and len(e["loc"]) == 2) for e in errors):
            return "action" if errors[0]["type"] == "union_tag_not_found" else str(errors[0]["loc"][1])
    return None


def _under_a_second(value: Any) -> bool:
    from boneio.core.config.coerce import positive_time_period

    try:
        return positive_time_period(value if isinstance(value, (int, float)) else str(value)).total_seconds < 1
    except Exception:  # noqa: BLE001 - not a period at all: the model reports it
        return False


def _fixes(doc: dict, schedules: bool = False) -> list[tuple[tuple, Any]]:
    """What to change, as (path from the document root, new value or _DROP).

    A list whose every item goes becomes ``[]`` rather than losing its key. A
    schedule is refused without an action, so its actions stay when none of
    them would, unless ``schedules``: a start tells of them (``at_start``).
    """
    fixes: list[tuple[tuple, Any]] = []

    def entries_of(section: str) -> list:
        return doc[section] if isinstance(doc.get(section), list) else []

    for section in _ACTION_SECTIONS:
        for i, item in enumerate(entries_of(section)):
            actions = item.get("actions") if isinstance(item, dict) else None
            lists = (
                [((k,), v) for k, v in actions.items()] if isinstance(actions, dict)
                else [((), actions)] if isinstance(actions, list) else []
            )
            for key, entries in lists:
                if not isinstance(entries, list):
                    continue
                dead = [j for j, action in enumerate(entries) if _missing_field(action)]
                at = (section, i, "actions", *key)
                if dead and len(dead) == len(entries):
                    if section != "schedule" or schedules:
                        fixes.append((at, []))
                else:
                    fixes += [((*at, j), _DROP) for j in dead]
    for section in _INPUT_SECTIONS:
        for i, item in enumerate(entries_of(section)):
            if isinstance(item, dict) and item.get("boneio_input") and "pin" in item:
                fixes.append(((section, i, "pin"), _DROP))
    for i, device in enumerate(entries_of("modbus_devices")):
        if isinstance(device, dict) and "update_interval" in device and _under_a_second(device["update_interval"]):
            fixes.append((("modbus_devices", i, "update_interval"), "1s"))
    return fixes


def dead_actions(doc: dict, fixes: list[tuple[tuple, Any]]) -> list[tuple]:
    """The path of every action that goes with these fixes: a list whose every action goes is one of them."""
    actions = [(path, value) for path, value in fixes if path[2] == "actions"]
    return [at for path, value in actions
            for at in ([(*path, j) for j in range(len(functools.reduce(lambda held, part: held[part], path, doc)))]
                       if value == [] else [path])]


def refused(doc: dict) -> list[tuple[tuple, Any]]:
    """What the models refuse of all this; a ``pin`` too many they read."""
    return [fix for fix in _fixes(doc, schedules=True) if fix[0][-1] != "pin"]


def _apply(doc: dict, fixes: list[tuple[tuple, Any]]) -> None:
    # From the last index down, so a drop does not move what is still to come.
    for path, value in sorted(fixes, key=lambda f: [(isinstance(p, str), p) for p in f[0]], reverse=True):
        parent = doc
        for part in path[:-1]:
            parent = parent[part]
        if value is _DROP:
            del parent[path[-1]]
        else:
            parent[path[-1]] = value


@register_migration(
    version=8,
    name="Remove dead actions, pins the board overrides, sub-second Modbus intervals",
    migrate_file=lambda config_file: _persist(config_file),
)
def migrate_v8_dead_entries(doc: dict) -> dict:
    """Make the in-memory config what the files will hold after _persist."""
    fixes = _fixes(name_targets(doc))
    for path, value in fixes:
        _LOGGER.warning(
            "Config migration v8: %s %s",
            ".".join(map(str, path)),
            "removed (it did nothing)" if value is _DROP else f"set to {value!r}",
        )
    _apply(doc, fixes)
    return doc


# --------------------------------------------------------------- the files


def _node_at(root: yaml.Node, path: tuple) -> tuple[yaml.Node | None, yaml.Node | None]:
    """The node at ``path`` and, when it is a mapping value, its key node."""
    node, key_node = root, None
    for part in path:
        if isinstance(node, yaml.MappingNode) and isinstance(part, str):
            pair = next(((k, v) for k, v in node.value if k.value == part), None)
            if pair is None:
                return None, None
            key_node, node = pair
        elif isinstance(node, yaml.SequenceNode) and isinstance(part, int) and part < len(node.value):
            key_node, node = None, node.value[part]
        else:
            return None, None
        if node.tag.startswith("!"):  # an !include deeper down: not followed
            return None, None
    return node, key_node


def _end_line(lines: list[str], mark: yaml.Mark) -> int:
    """First line after a node: its end mark's line, unless the node ends inside it."""
    if mark.line >= len(lines) or not lines[mark.line][: mark.column].strip():
        return mark.line
    return mark.line + 1


def _block(lines: list[str], start: int, end: int) -> tuple[int, int]:
    """Comment and blank lines at the end belong to what follows, not to this."""
    while end > start + 1 and (not lines[end - 1].strip() or lines[end - 1].lstrip().startswith("#")):
        end -= 1
    return start, end


def _dash_column(lines: list[str], node: yaml.SequenceNode) -> int:
    """Where the items of a non-empty block list have their dash; the list itself may start at an anchor."""
    row = lines[node.value[0].start_mark.line][: node.value[0].start_mark.column]
    return row.index("-") if "-" in row else node.start_mark.column


def _change(lines: list[str], node: yaml.Node, key: yaml.Node | None, value: Any) -> tuple[int, int, list[str]] | None:
    """One fix as lines[start:end] = replacement, or None when it cannot be made safely."""
    if value is _DROP and key is None:  # a list item
        if not re.fullmatch(r"\s*-\s*", lines[node.start_mark.line][: node.start_mark.column]):
            return None
        start, end = _block(lines, node.start_mark.line, _end_line(lines, node.end_mark))
        return start, end, []
    if value is _DROP:  # a key of a mapping, written on its own line(s)
        start, end = _block(lines, key.start_mark.line, _end_line(lines, node.end_mark))
        before = lines[start][: key.start_mark.column]
        if "-" not in before:
            return start, end, []
        # It held the item's dash: the next line of the item takes it.
        if end >= len(lines) or len(lines[end]) - len(lines[end].lstrip()) != key.start_mark.column:
            return None
        return start, end + 1, [before + lines[end].lstrip()]
    if isinstance(node, yaml.ScalarNode) and node.start_mark.line == node.end_mark.line:
        row = lines[node.start_mark.line]
        return node.start_mark.line, node.start_mark.line + 1, [
            row[: node.start_mark.column] + str(value) + row[node.end_mark.column:]
        ]
    if value == [] and key is not None and isinstance(node, yaml.SequenceNode) and not node.flow_style:
        _, end = _block(lines, node.start_mark.line, _end_line(lines, node.end_mark))
        row = lines[key.start_mark.line]
        if key.start_mark.line != node.start_mark.line - 1 and lines[node.start_mark.line - 1].strip():
            return None  # something between the key and its list
        return key.start_mark.line, end, [re.sub(r"^(\s*(?:-\s+)?[^#\s][^#]*?:)", r"\1 []", row, count=1)]
    return None


def _section_roots(main: Path) -> dict[str, tuple[Path, yaml.Node]]:
    """Each top-level section's file and node: config.yaml or, whole, the file it !includes.

    A section behind any other tag is left out. The marks count the line
    breaks as they are, a carriage return too.
    """
    from boneio.core.config.yaml_patch import read_exactly

    roots: dict[str, tuple[Path, yaml.Node]] = {}
    main_root = yaml.compose(read_exactly(main), Loader=FastSafeLoader)
    for key, value in main_root.value if isinstance(main_root, yaml.MappingNode) else []:
        if value.tag == "!include" and (main.parent / value.value).is_file():
            path = main.parent / value.value
            roots[key.value] = (path, yaml.compose(read_exactly(path), Loader=FastSafeLoader))
        elif not value.tag.startswith("!"):
            roots[key.value] = (main, value)
    return roots


def _persist(config_file: str) -> bool | None:
    """Write the fixes into the files; False when something is left for a hand.

    A start refuses what these fixes take out, so it is taken out in memory
    until the files are fixed.
    """
    from boneio.core.config.yaml_util import load_yaml_file

    main = Path(config_file)
    named = edit_scalars(config_file, _ACTION_SECTIONS, _pins, name_targets)
    doc = load_yaml_file(str(main))
    fixes = _fixes(doc)
    if not fixes:
        return None if named else False

    roots = _section_roots(main)
    planned: dict[Path, list[tuple[tuple, yaml.Node, yaml.Node | None, Any]]] = {}
    for path, value in fixes:
        file, root = roots.get(path[0], (None, None))
        node, key = _node_at(root, path[1:]) if root is not None else (None, None)
        if node is None:
            _LOGGER.warning("Config migration v8: %s needs fixing by hand", ".".join(map(str, path)))
            continue
        planned.setdefault(file, []).append((path, node, key, value))

    done = named and len(fixes) == sum(map(len, planned.values()))
    texts: dict[Path, str] = {}
    applied: list[tuple[tuple, Any]] = []
    for file, file_fixes in planned.items():
        lines = file.read_text(encoding="utf-8-sig").splitlines(keepends=True)
        # Every range read off the file as it is, then applied bottom-up.
        changes = [_change(lines, node, key, value) for _, node, key, value in file_fixes]
        ranges = sorted((c[0], c[1]) for c in changes if c is not None)
        if None in changes or any(a[1] > b[0] for a, b in zip(ranges, ranges[1:])):
            _LOGGER.warning("Config migration v8: could not edit %s safely; it needs fixing by hand", file)
            done = False
            continue
        for start, end, replacement in sorted(changes, reverse=True):  # type: ignore[type-var]
            lines[start:end] = replacement
        texts[file] = "".join(lines)
        applied += [(path, value) for path, _, _, value in file_fixes]

    before = copy.deepcopy(doc)
    _apply(doc, applied)
    # The fixes do not depend on each other, so the files may come in any order.
    if texts and not replace_files(main, 8, texts, doc):
        return False
    note_taken_out(main, 8, before, [(path, roots[path[0]][0]) for path in dead_actions(before, applied)])
    return None if done else False

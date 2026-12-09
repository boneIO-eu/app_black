"""Migration v11: Remote actions become remote outputs driven by output and cover actions.

An output or cover of another device is reached one way: an entry in
``remote_outputs`` and an ordinary ``output`` / ``cover`` action pointing at
it. The four action types that went to the device directly are rewritten:

- ``remote_output`` / ``remote_cover`` get an entry for ``remote_device`` +
  ``output_id`` / ``cover_id``, its ``remote_source`` the device's protocol
  (``light`` for an ESPHome light or a WLED, ``cover`` for a cover);
- ``output_over_mqtt`` / ``cover_over_mqtt`` go to the boneIO Black whose
  serial is ``boneio_id`` without a leading ``boneio/``: a ``boneio_black``
  device over MQTT, added when missing. They listen on ``boneio/<serial>``,
  where the old actions never sent.

Before:
    event:
      - boneio_input: in_01
        actions:
          single:
            - action: remote_output
              remote_device: esp
              output_id: lamp
              brightness: 120
After:
    event:
      - boneio_input: in_01
        actions:
          single:
            - action: output
              boneio_output: esp_lamp
              brightness: 120
    remote_outputs:
      - id: esp_lamp
        name: lamp
        remote_source: esphome_api
        device_id: esp
        output_id: lamp
        output_type: light

An entry already there for the same device, output and kind (cover or not)
is used as it is, so the action goes through its interlock and momentary
settings. A new entry's id is the sanitised ``<device>_<output>``, with
``_2``, ``_3`` … when an output, cover or remote output already has it.
An action on a device that is not in ``remote_devices`` goes over CAN when
the config has a ``can`` section; otherwise, or when the target cannot be
told without a guess, it is removed with a warning (it never ran).

The files are edited on lines, so comments, ``!include`` and ``!secret``
survive; each changed file is copied to ``backups/<path>.pre-v11`` first, its path
under the config folder with ``__`` for each ``/``.
Either every edit is made or none: when one cannot be made safely, or the
files do not read back as intended, they stay (or are put back) as they were
and keep their config_version, so each start migrates the config again in
memory.
"""

from __future__ import annotations

import copy
import logging
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from boneio.core.atomic_file import write_atomically
from boneio.core.config.migrations import register_migration
from boneio.core.config.migrations.v8_dead_entries import (
    _ACTION_SECTIONS,
    _DROP,
    _block,
    _change,
    _end_line,
    _node_at,
    _section_roots,
)
from boneio.core.config.yaml_patch import item_scalar
from boneio.core.utils.naming import slugify_id

_LOGGER = logging.getLogger(__name__)

#: Legacy action type → whether it drives a cover.
_LEGACY = {"remote_output": False, "output_over_mqtt": False, "remote_cover": True, "cover_over_mqtt": True}
_SOURCES = ("esphome_api", "can", "mqtt", "wled")
_GONE = frozenset({"remote_device", "output_id", "cover_id", "boneio_id", "topic", "action_mqtt_msg"})
#: Keys the target action type does not take, by whether it is a cover.
_NOT_TAKEN = {False: _GONE | {"action_cover"}, True: _GONE | {"transition", "action_output"}}

#: Per action key: None drops it, (new key, value) replaces it; others stay.
Ops = dict[str, tuple[str, Any] | None]


@dataclass
class _Plan:
    actions: list[tuple[tuple, Ops | None]] = field(default_factory=list)  # None: the action goes
    entries: list[dict] = field(default_factory=list)
    devices: list[dict] = field(default_factory=list)
    dropped: list[tuple[tuple, str, str]] = field(default_factory=list)  # path, item, why


def _action_lists(doc: dict):
    """(path, item, list) of every action list in the sections that hold actions."""
    for section in _ACTION_SECTIONS:
        items = doc.get(section)
        for i, item in enumerate(items if isinstance(items, list) else []):
            actions = item.get("actions") if isinstance(item, dict) else None
            if isinstance(actions, dict):
                for key, entries in actions.items():
                    if isinstance(entries, list):
                        yield (section, i, "actions", key), item, entries
            elif isinstance(actions, list):
                yield (section, i, "actions"), item, actions


def has_legacy_actions(doc: dict) -> bool:
    """Whether any action is of a type this migration rewrites."""
    return any(
        isinstance(a, dict) and str(a.get("action", "")).lower() in _LEGACY
        for _, _, actions in _action_lists(doc) for a in actions
    )


def _entry_id(entry: dict) -> str:
    """The id an entry of remote_outputs runs under."""
    return str(entry.get("id") or "").strip() or f"{entry.get('device_id', '')}_{entry.get('output_id', '')}".replace(
        "-", "_"
    )


def _plan(doc: dict) -> _Plan:
    plan = _Plan()
    devices = {str(d.get("id")): d for d in doc.get("remote_devices") or [] if isinstance(d, dict)}
    entries = [e for e in doc.get("remote_outputs") or [] if isinstance(e, dict)]
    taken = {_entry_id(e) for e in entries}
    for section in ("output", "cover"):
        for item in doc.get(section) or []:
            if isinstance(item, dict):
                taken |= {str(item.get("id") or ""), slugify_id(str(item.get("name") or "")),
                          str(item.get("boneio_output") or "").lower()}

    for path, item, actions in _action_lists(doc):
        for j, action in enumerate(actions):
            kind = str(action.get("action", "")).lower() if isinstance(action, dict) else ""
            if kind not in _LEGACY:
                continue
            is_cover = _LEGACY[kind]
            target_key = "boneio_cover" if is_cover else "boneio_output"
            new_device = None
            if kind.startswith("remote_"):
                anchor = "remote_device"
                device_id = str(action.get("remote_device") or "")
                output_id = str(action.get("cover_id" if is_cover else "output_id") or "")
                device = devices.get(device_id)
                source = "can" if device is None else device.get("protocol")
                why = (f"remote device {device_id!r} is not in remote_devices" if device is None and "can" not in doc
                       else f"remote device {device_id!r} has protocol {source!r}" if source not in _SOURCES
                       else "")
            else:
                anchor = target_key
                boneio_id = str(action.get("boneio_id") or "")
                device_id = boneio_id.removeprefix("boneio/")
                output_id = str(action.get(target_key) or "")
                device = devices.get(device_id)
                source = "mqtt"
                why = ""
                if device is None and device_id and "/" not in device_id:
                    new_device = {"id": device_id, "name": device_id, "protocol": "mqtt",
                                  "device_type": "boneio_black"}
                elif device is None or device.get("protocol") != "mqtt" \
                        or device.get("device_type", "boneio_black") != "boneio_black":
                    why = f"{boneio_id!r} is not a boneIO Black over MQTT"
            if not why and not (device_id and output_id):
                why = "it names no device or output"
            if why:
                plan.actions.append(((*path, j), None))
                plan.dropped.append(((*path, j), str(item.get("boneio_input") or item.get("id")
                                                     or item.get("name") or "?"), why))
                continue
            if new_device is not None:
                devices[device_id] = new_device
                plan.devices.append(new_device)

            entry = next((e for e in entries if str(e.get("device_id")) == device_id
                          and str(e.get("output_id")) == output_id
                          and (e.get("output_type") == "cover") == is_cover), None)
            if entry is None:
                block = (device or {}).get("esphome_api")
                lights = (block.get("lights") if isinstance(block, dict) else None) or []
                is_light = source == "wled" or (
                    source == "esphome_api" and output_id in {str(x.get("id")) for x in lights if isinstance(x, dict)})
                base = slugify_id(f"{device_id}_{output_id}") or "remote_output"
                entry_id, n = base, 2
                while entry_id in taken:
                    entry_id, n = f"{base}_{n}", n + 1
                taken.add(entry_id)
                entry = {"id": entry_id, "name": output_id, "remote_source": source, "device_id": device_id,
                         "output_id": output_id,
                         "output_type": "cover" if is_cover else "light" if is_light else "switch"}
                entries.append(entry)
                plan.entries.append(entry)

            ops: Ops = {k: None for k in action if k in _NOT_TAKEN[is_cover] or (k == target_key != anchor)}
            ops["action"] = ("action", "cover" if is_cover else "output")
            ops[anchor] = (target_key, _entry_id(entry))
            plan.actions.append(((*path, j), ops))
    return plan


def _rewritten(action: dict, ops: Ops) -> dict:
    out = {}
    for key, value in action.items():
        op = ops.get(key, (key, value))
        if op is not None:
            out[op[0]] = op[1]
    return out


def _apply(doc: dict, plan: _Plan) -> None:
    # From the last index down, so a drop does not move what is still to come.
    for path, ops in sorted(plan.actions, key=lambda a: a[0][-1], reverse=True):
        parent = doc
        for part in path[:-1]:
            parent = parent[part]
        if ops is None:
            del parent[path[-1]]
        else:
            parent[path[-1]] = _rewritten(parent[path[-1]], ops)
    for section, items in (("remote_outputs", plan.entries), ("remote_devices", plan.devices)):
        if items:
            doc[section] = [*(doc.get(section) or []), *copy.deepcopy(items)]


@register_migration(
    version=11,
    name="Remote actions become remote outputs driven by output and cover actions",
    migrate_file=lambda config_file: _persist_v11(config_file),
)
def migrate_v11_remote_actions(doc: dict) -> dict:
    """Make the in-memory config what the files will hold after _persist_v11."""
    plan = _plan(doc)
    for path, item, why in plan.dropped:
        _LOGGER.warning("Config migration v11: %s (%s) removed: %s; it never ran", _where(path), item, why)
    _apply(doc, plan)
    return doc


# --------------------------------------------------------------- the files


def _rewrite(lines: list[str], node: yaml.Node, ops: Ops) -> tuple[int, int, list[str]] | None:
    """One action rewritten as lines[start:end] = replacement, each key in place.

    None unless the action is a block mapping in a block list with each key on
    a line of its own, and each replaced value a plain scalar on its key's line.
    """
    if not isinstance(node, yaml.MappingNode) or node.flow_style or not node.value:
        return None
    starts = [k.start_mark.line for k, _ in node.value]
    col = node.value[0][0].start_mark.column
    prefix = lines[starts[0]][:col]
    if (starts != sorted(set(starts)) or not re.fullmatch(r"\s*-\s*", prefix)
            or any(k.start_mark.column != col or lines[k.start_mark.line][:col].strip() for k, _ in node.value[1:])):
        return None
    start, end = _block(lines, starts[0], _end_line(lines, node.end_mark))
    out: list[str] = []
    for (key, value), s, e in zip(node.value, starts, [*starts[1:], end]):
        op = ops.get(key.value, ())
        if op is None:
            continue
        chunk = lines[s:e]
        if op:
            if not (isinstance(value, yaml.ScalarNode) and value.tag.startswith("tag:yaml.org")
                    and value.start_mark.line == value.end_mark.line == s):
                return None
            chunk = [f"{op[0]}: {item_scalar(str(op[1]))}{lines[s][value.end_mark.column:]}", *chunk[1:]]
        else:
            chunk = [chunk[0][col:], *chunk[1:]]
        out += [(prefix if not out else " " * col) + chunk[0], *chunk[1:]]
    return start, end, out


def _items(items: list[dict], indent: int) -> list[str]:
    text = yaml.safe_dump(items, sort_keys=False, default_flow_style=False, allow_unicode=True, width=10**6)
    return [" " * indent + line + "\n" for line in text.splitlines()]


@dataclass
class _Edits:
    lines: list[str]
    changes: list[tuple[int, int, list[str]]] = field(default_factory=list)
    tail: list[str] = field(default_factory=list)  # appended once the changes are in


def _append(edits: dict[Path, _Edits], main: Path, roots: dict, doc: dict, section: str, items: list[dict]) -> bool:
    """Plan ``items`` at the end of ``section``, creating it when missing; False when it cannot be done safely."""
    if section not in doc:
        edits[main].tail += ["\n", f"{section}:\n", *_items(items, 2)]
        return True
    if section not in roots:
        return False  # behind a tag that is not a plain !include
    file, node = roots[section]
    lines = edits[file].lines
    if isinstance(node, yaml.SequenceNode) and not node.flow_style and node.value:
        _, end = _block(lines, node.start_mark.line, _end_line(lines, node.end_mark))
        last = lines[end - 1] if lines[end - 1].endswith("\n") else lines[end - 1] + "\n"
        edits[file].changes.append((end - 1, end, [last, *_items(items, node.start_mark.column)]))
        return True
    empty = node is None or (isinstance(node, yaml.SequenceNode) and not node.value) or (
        isinstance(node, yaml.ScalarNode) and node.tag == "tag:yaml.org,2002:null" and not node.value)
    if not empty:
        return False
    if file != main:  # the whole included file: the items follow what is left of it
        if node is not None and node.start_mark.line == node.end_mark.line:
            row = lines[node.start_mark.line]
            rest = row[: node.start_mark.column] + row[node.end_mark.column:]
            edits[file].changes.append((node.start_mark.line, node.start_mark.line + 1, [rest] if rest.strip() else []))
        elif node is not None:
            return False
        if lines and not lines[-1].endswith("\n"):
            edits[file].tail.append("\n")
        edits[file].tail += _items(items, 0)
        return True
    main_root = yaml.compose("".join(lines), Loader=yaml.SafeLoader)
    key = next(k for k, _ in main_root.value if k.value == section)
    row = key.start_mark.line
    if lines[row][: key.start_mark.column].strip() or (isinstance(node, yaml.SequenceNode) and node.start_mark.line != row):
        return False
    edits[main].changes.append((row, row + 1, [f"{lines[row][: key.end_mark.column]}:\n", *_items(items, 2)]))
    return True


def _where(path: tuple) -> str:
    return "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in path).lstrip(".")


def _file_edits(main: Path, doc: dict, plan: _Plan) -> dict[Path, _Edits] | str:
    """Every edit the plan needs, by file; why not, when one cannot be made safely."""
    roots = _section_roots(main)
    edits = {file: _Edits(file.read_text(encoding="utf-8").splitlines(keepends=True))
             for file in {main, *(f for f, _ in roots.values())}}

    dropped: dict[tuple, int] = {}
    for path, ops in plan.actions:
        if ops is None:
            dropped[path[:-1]] = dropped.get(path[:-1], 0) + 1
    whole = {p for p, n in dropped.items() if n == len(_at(doc, p))}  # every action goes: the list becomes []
    for list_path in whole:
        file, root = roots.get(list_path[0], (None, None))
        node, key = _node_at(root, list_path[1:]) if root is not None else (None, None)
        change = _change(edits[file].lines, node, key, []) if node is not None else None
        if change is None:
            return f"{_where(list_path)} cannot be emptied on its lines"
        edits[file].changes.append(change)
    for path, ops in plan.actions:
        if path[:-1] in whole:
            continue
        file, root = roots.get(path[0], (None, None))
        node, key = _node_at(root, path[1:]) if root is not None else (None, None)
        if node is None:
            return f"{_where(path)} is behind a tag other than !include"
        lines = edits[file].lines
        change = _change(lines, node, key, _DROP) if ops is None else _rewrite(lines, node, ops)
        if change is None:
            return f"{_where(path)} in {file.name} is not an action written one key per line"
        edits[file].changes.append(change)

    for section, items in (("remote_outputs", plan.entries), ("remote_devices", plan.devices)):
        if items and not _append(edits, main, roots, doc, section, items):
            return f"{section} cannot be added to on its lines"
    for file, file_edits in edits.items():
        ranges = sorted((c[0], c[1]) for c in file_edits.changes)
        if any(a[1] > b[0] for a, b in zip(ranges, ranges[1:])):
            return f"edits in {file.name} overlap"
    return {file: e for file, e in edits.items() if e.changes or e.tail}


def _at(doc: Any, path: tuple) -> Any:
    for part in path:
        doc = doc[part]
    return doc


def _backup_name(file: Path, config_dir: Path) -> str:
    """The backup's file name: the path under the config folder, so two
    includes of one name in different folders keep a copy each."""
    try:
        parts = file.relative_to(config_dir).parts
    except ValueError:
        parts = (file.name,)
    return "__".join(parts) + ".pre-v11"


def _persist_v11(config_file: str) -> bool | None:
    """Write the migration into the files; False when they are left as they were.

    The config then keeps its version, so every start migrates it again in
    memory until the remote actions are rewritten by hand.
    """
    from boneio.core.config.yaml_util import load_yaml_file

    main = Path(config_file)
    try:
        doc = load_yaml_file(str(main))
        plan = _plan(doc)
        if not plan.actions:
            return None
        expected = copy.deepcopy(doc)
        _apply(expected, plan)
        edits = _file_edits(main, doc, plan)
    except Exception as err:  # noqa: BLE001 - whatever stopped it, the files are untouched
        edits = f"{type(err).__name__}: {err}"
    if isinstance(edits, str):
        _LOGGER.warning("Config migration v11: could not edit %s safely (%s); config_version is left as it is "
                        "and every start migrates it again in memory until the remote actions are rewritten by "
                        "hand as remote_outputs entries with output and cover actions", main.name, edits)
        return False

    originals: dict[Path, str] = {}
    try:
        for file, file_edits in edits.items():
            lines = list(file_edits.lines)
            for start, end, replacement in sorted(file_edits.changes, key=lambda c: (c[0], c[1]), reverse=True):
                lines[start:end] = replacement
            if file_edits.tail and lines and not lines[-1].endswith("\n"):
                lines[-1] += "\n"
            backup = main.parent / "backups" / _backup_name(file, main.parent)
            backup.parent.mkdir(exist_ok=True)
            shutil.copy2(file, backup)
            originals[file] = file.read_text(encoding="utf-8")
            write_atomically(file, "".join(lines + file_edits.tail))
        applied = load_yaml_file(str(main)) == expected
    except Exception:  # noqa: BLE001 - a file that does not load is as wrong as one that reads back otherwise
        applied = False
    if not applied:
        # The files do not read back as intended: put them back; the config
        # keeps its version and is migrated in memory at every start.
        for file, text in originals.items():
            try:
                write_atomically(file, text)
            except Exception:  # noqa: BLE001 - the copy in backups/ is what is left
                _LOGGER.exception("Config migration v11 could not put %s back; it is in backups/%s",
                                  file.name, _backup_name(file, main.parent))
        _LOGGER.warning("Config migration v11: %s did not read back as intended; the files are as they were and "
                        "config_version is left as it is", main.name)
        return False
    _LOGGER.warning("Config migration v11 changed %s (copies in backups/)", ", ".join(f.name for f in originals))
    return None

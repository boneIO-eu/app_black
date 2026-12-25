"""Migration v2: Convert transition field from float to timeperiod string.

Before: transition: 2 (bare number, interpreted as seconds)
After:  transition: 2s (timeperiod string with unit)
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from pathlib import Path

import yaml

from boneio.core.config.migrations import edit_scalars, in_place_of, register_migration, rewrite
from boneio.core.config.migrations.v8_dead_entries import _section_roots

_LOGGER = logging.getLogger(__name__)

_SECTIONS = ("event", "binary_sensor")


def _persist_transition(config_file: str) -> bool:
    """Give the bare-number transitions of the inputs a unit in the files; False when that cannot be done in place.

    A ``transition: 0`` goes, as it means nothing.

    Args:
        config_file: Path to the YAML config file.
    """
    done = True
    for name, (file, _) in _section_roots(Path(config_file)).items():
        if name not in _SECTIONS:
            continue
        lines = file.read_text(encoding="utf-8-sig").splitlines(keepends=True)
        kept = [line for line in lines if not re.match(r"^\s*transition:\s*0+(?:\.0+)?\s*(?:#.*)?$", line)]
        if len(kept) < len(lines):
            done &= rewrite(file, "".join(kept), migrate, None if file == Path(config_file) else name)

    def change(_section: str, entries: yaml.Node) -> list[tuple[int, int, str]]:
        edits = []
        for pairs, i in _transitions(entries):
            key, value = pairs[i]
            number = yaml.safe_load(value.value) if value.tag.endswith((":int", ":float")) else None
            if number:
                edits.append(in_place_of(value, f"{number}s"))
            elif number is not None and i + 1 < len(pairs):  # on one line, up to what follows it
                edits.append((key.start_mark.index, pairs[i + 1][0].start_mark.index, ""))
            elif number is not None and i:
                edits.append((pairs[i - 1][1].end_mark.index, value.end_mark.index, ""))
        return edits

    return edit_scalars(config_file, _SECTIONS, change, migrate) and done


def _transitions(node: yaml.Node) -> Iterator[tuple[list, int]]:
    """The transition of every action below ``node``: the action's pairs, and which of them it is."""
    if isinstance(node, yaml.SequenceNode):
        for item in node.value:
            yield from _transitions(item)
    elif isinstance(node, yaml.MappingNode):
        for i, (key, value) in enumerate(node.value):
            if key.value == "transition":
                yield node.value, i
            else:
                yield from _transitions(value)


@register_migration(
    version=2,
    name="transition: float -> timeperiod string",
    migrate_file=_persist_transition,
)
def migrate(doc: dict) -> dict:
    """Convert transition fields from int/float to timeperiod strings.

    Walks through event and binary_sensor sections, finding action
    definitions with a bare numeric transition value and converting
    them to strings with an ``s`` suffix.

    Args:
        doc: Raw config dict.

    Returns:
        Migrated config dict.
    """
    for section_name in _SECTIONS:
        for item in doc.get(section_name, []) or []:
            if not isinstance(item, dict):
                continue
            actions = item.get("actions")
            if not isinstance(actions, dict):
                continue
            for _click_type, action_list in actions.items():
                if not isinstance(action_list, list):
                    continue
                for action_def in action_list:
                    if not isinstance(action_def, dict):
                        continue
                    if "transition" in action_def:
                        val = action_def["transition"]
                        if isinstance(val, (int, float)):
                            if val == 0:
                                _LOGGER.info(
                                    "Removing transition: 0 from %s action (not meaningful)",
                                    section_name,
                                )
                                del action_def["transition"]
                            else:
                                new_val = f"{val}s"
                                _LOGGER.info(
                                    "Migrating transition: %s -> '%s' in %s action",
                                    val,
                                    new_val,
                                    section_name,
                                )
                                action_def["transition"] = new_val

    return doc

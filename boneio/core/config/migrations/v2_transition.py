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

from boneio.core.config.migrations import edit_scalars, register_migration, rewrite

_LOGGER = logging.getLogger(__name__)

_SECTIONS = ("event", "binary_sensor")


def _persist_transition(config_file: str) -> bool:
    """Give the bare-number transitions of the inputs a unit in the files; False when that cannot be done in place.

    A line that says ``transition: 0`` goes, as it means nothing.

    Args:
        config_file: Path to the YAML config file.
    """
    main = Path(config_file)
    lines = main.read_text(encoding="utf-8").splitlines(keepends=True)
    kept = [line for line in lines if not re.match(r"^\s*transition:\s*0+(?:\.0+)?\s*$", line)]
    if len(kept) < len(lines):
        rewrite(main, "".join(kept), migrate)

    def change(_section: str, entries: yaml.Node) -> list[tuple[yaml.Node, str]]:
        edits = []
        for value in _transitions(entries):
            number = yaml.safe_load(value.value) if value.tag.endswith((":int", ":float")) else None
            if number:
                edits.append((value, f"{number}s"))
        return edits

    return edit_scalars(config_file, _SECTIONS, change, migrate)


def _transitions(node: yaml.Node) -> Iterator[yaml.Node]:
    """The transition of every action below ``node``."""
    if isinstance(node, yaml.SequenceNode):
        for item in node.value:
            yield from _transitions(item)
    elif isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            if key.value == "transition":
                yield value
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

"""Migration v11, second part: a bare delay of a remote input's action gets its unit.

1.6 did not look at the actions of ``remote_inputs``, so a number went to
what ran them as it was, and there ``delay`` and ``transition`` are seconds.
From 1.7 every action is read like those of ``event``, where a number without
a unit is milliseconds: a delay of two minutes would be over in 0.12 s.

Before:
    remote_inputs:
      - actions:
          released:
            - action: output
              delay: 120
After:
              delay: 120s

Only a file older than v11 is changed: one a 1.7 development build has already
moved past it may hold milliseconds. ``repeat_interval`` and the hold times
are milliseconds in both.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterator
from typing import Any

import yaml

from boneio.core.config.migrations import DURATIONS_LEFT, edit_scalars, in_place_of, register_migration

_LOGGER = logging.getLogger(__name__)

_FIELDS = ("delay", "transition")


def _with_unit(value: Any) -> str | None:
    """The seconds 1.6 made of a number, or of the text of one, with their unit; None for what needs none."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None  # it has a unit, or does not read
    if not seconds or not math.isfinite(seconds):
        return None
    return f"{int(seconds) if seconds.is_integer() else seconds}s"


def _bare(doc: dict) -> Iterator[tuple[dict, str, str]]:
    """Each action with a field that needs a unit: the action, the field and its new value."""
    entries = doc.get("remote_inputs")
    for entry in entries if isinstance(entries, list) else []:
        actions = entry.get("actions") if isinstance(entry, dict) else None
        for listed in actions.values() if isinstance(actions, dict) else []:
            for action in listed if isinstance(listed, list) else []:
                for field in _FIELDS if isinstance(action, dict) else ():
                    if (new := _with_unit(action.get(field))) is not None:
                        yield action, field, new


def has_bare_durations(doc: dict) -> bool:
    """Whether an action of a remote input has a duration without a unit."""
    return next(_bare(doc), None) is not None


def _persist(config_file: str) -> bool:
    """Give them the unit in the file; False when one is left."""
    from boneio.core.config.yaml_util import load_yaml_file

    def change(_section: str, entries: yaml.Node) -> list[tuple[int, int, str]]:
        return [
            in_place_of(value, new) for value in _values(entries)
            if value.tag.startswith("tag:yaml.org") and (new := _with_unit(value.value)) is not None
        ]

    return edit_scalars(config_file, ("remote_inputs",), change, migrate_remote_input_seconds) \
        and not has_bare_durations(load_yaml_file(config_file))


def _values(node: yaml.Node) -> Iterator[yaml.ScalarNode]:
    """Every value of one of the fields below ``node``."""
    if isinstance(node, yaml.SequenceNode):
        for item in node.value:
            yield from _values(item)
    elif isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            if key.value in _FIELDS and isinstance(value, yaml.ScalarNode):
                yield value
            else:
                yield from _values(value)


@register_migration(
    version=11,
    name="A bare delay of a remote input's action is in seconds",
    migrate_file=_persist,
    left_as=DURATIONS_LEFT,
)
def migrate_remote_input_seconds(doc: dict) -> dict:
    """Make the in-memory config what the files will hold after _persist."""
    for action, field, new in list(_bare(doc)):
        _LOGGER.warning("Config migration v11: %s %s in an action of remote_inputs is %s", field, action[field], new)
        action[field] = new
    return doc

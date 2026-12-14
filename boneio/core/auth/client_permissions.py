"""What each kind of client may change: the ``client_permissions`` table.

The table covers the native API (Home Assistant), the MCP server and the HTTP
routes an API key reaches (an agent), and another boneIO Black sending over
CAN. MQTT is not covered: the broker governs it.

The table only narrows. The effective right is the key's scope *and* the
table, so no field here gives a ``read`` key a write. A section the file
leaves out, or a field it leaves out, has the default of the model.
"""

from __future__ import annotations

import contextlib
from collections import defaultdict
from collections.abc import Mapping
from typing import Any, Literal

from boneio.core.auth.api_keys import ApiKey, KeyScope

Kind = Literal["home_assistant", "mcp", "boneio_black"]
SECTION = "client_permissions"
_LAST_ATTR = "_last_client_permissions"

#: Every field of the table with its default; models/misc.py holds the same, and a test holds them equal.
DEFAULTS: dict[str, dict[str, bool]] = {
    "home_assistant": {"control": True, "system": True, "areas": True, "area_names": True, "names": False},
    "mcp": {"control": True, "config": True, "areas": True, "names": True},
    "boneio_black": {"control": True, "names": False, "areas": False},
}

#: Sections whose entries are paired by ``entry_id``; every other section pairs by ``id``.
_ENTRY_ID_SECTIONS = frozenset({"output", "output_group", "cover", "event", "binary_sensor"})


def table_of(helper: Any) -> dict[str, dict[str, bool]]:
    """The table as configured, every field filled in.

    Runs for every native API command and CAN frame, so it reads only what
    the helper holds already and never loads the file. While the configuration
    is not in memory (a reload failed) the last table read from a populated
    configuration stays in force, so a failure never re-allows what the
    administrator turned off; the defaults apply only when none was ever read.
    A field that is present but not a boolean is off; a field that is absent
    has the default.

    Args:
        helper: Anything with ``cached_section(name)``, the ConfigHelper.
    """
    try:
        configured = helper.cached_section(SECTION)
        populated = getattr(helper, "config_in_memory", True)
    except Exception:  # noqa: BLE001 - a configuration that cannot be read grants nothing it did not before
        configured, populated = None, False
    if not populated and (last := getattr(helper, _LAST_ATTR, None)) is not None:
        return {kind: dict(fields) for kind, fields in last.items()}
    out = {kind: dict(fields) for kind, fields in DEFAULTS.items()}
    if isinstance(configured, Mapping):
        for kind, fields in out.items():
            column = configured.get(kind)
            if isinstance(column, Mapping):
                for action in fields:
                    if action in column:
                        fields[action] = column[action] is True
    if populated:
        with contextlib.suppress(AttributeError, TypeError):
            setattr(helper, _LAST_ATTR, {kind: dict(fields) for kind, fields in out.items()})
    return out


def allowed(helper: Any, kind: Kind, action: str) -> bool:
    """Whether ``kind`` may do ``action``; False for an action that kind has no field for."""
    return table_of(helper).get(kind, {}).get(action, False)


def kind_of(key: ApiKey) -> Kind:
    """Which column a key answers to: an integration key is Home Assistant, any other an agent."""
    return "home_assistant" if key.scope is KeyScope.INTEGRATION else "mcp"


def home_assistant_permissions(helper: Any) -> dict[str, bool]:
    """The Home Assistant column, as the native API announces it."""
    return table_of(helper)["home_assistant"]


def missing(helper: Any, key: ApiKey, actions: set[str]) -> str | None:
    """The first of ``actions`` the key's kind may not do, as ``kind.action``, or None when it may do all."""
    kind = kind_of(key)
    column = table_of(helper)[kind]
    return next((f"{kind}.{action}" for action in sorted(actions) if not column.get(action, False)), None)


def command_action(platform: str) -> str:
    """The field a native API command needs: updates and buttons are ``system``, the rest ``control``."""
    return "system" if platform in ("update", "button") else "control"


def _entries(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    return [] if value is None else [value]


def _key(section: str, entry: Any) -> str | None:
    if not isinstance(entry, dict):
        return None
    if section in _ENTRY_ID_SECTIONS:
        # Not at the top: the native API's package stays unloaded while the API is off.
        from boneio.core.native_api.areas import entry_id

        return entry_id(section, entry)
    return str(entry["id"]) if entry.get("id") not in (None, "") else None


def _nested(value: Any, key: str) -> list[Any]:
    """Every value of ``key`` anywhere inside ``value``, in order, however deep (zones, steps, lists)."""
    found: list[Any] = []
    if isinstance(value, dict):
        for k, v in value.items():
            if k == key and v not in ("", None):  # an empty one is none, as when it is left out
                found.append(v)
            found.extend(_nested(v, key))
    elif isinstance(value, list):
        for v in value:
            found.extend(_nested(v, key))
    return found


def changed_actions(section: str, old: Any, new: Any) -> set[str]:
    """Which of ``names`` and ``areas`` a save of ``section`` changes; a save as such needs ``config`` besides.

    Entries are paired by the id their manager gives them (``entry_id``) or by
    ``id``; those without one pair by position among themselves. A paired
    entry that changes ``name`` (or a nested ``name``, such as a zone's) changes
    ``names``, one that changes ``area`` likewise changes ``areas``. An entry added or removed alone is only a
    configuration change, but a save that removes and adds entries in the same
    section may be a rename in disguise, so it counts for both. The ``areas``
    section is ``areas``.

    Args:
        section: The section saved.
        old: The section as stored, in the shape the API serves it (ids filled in).
        new: The section as sent.
    """
    if section == "areas":
        return {"areas"} if old != new else set()
    pools: dict[Any, tuple[list[Any], list[Any]]] = defaultdict(lambda: ([], []))
    for side, entries in enumerate((_entries(old), _entries(new))):
        for entry in entries:
            key = _key(section, entry)
            pools[key][side].append(entry)
    changed: set[str] = set()
    removed = added = False
    for key, (before, after) in pools.items():
        pairs = min(len(before), len(after))
        for one, other in zip(before, after, strict=False):
            if not (isinstance(one, dict) and isinstance(other, dict)):
                continue
            # Any nested name or area counts too: an irrigation zone is renamed inside its controller.
            if _nested(one, "name") != _nested(other, "name"):
                changed.add("names")
            if _nested(one, "area") != _nested(other, "area"):
                changed.add("areas")
        # Entries without a key pair by position, so extras there are as good as an entry added or removed.
        removed = removed or len(before) > pairs
        added = added or len(after) > pairs
    if removed and added:
        changed |= {"names", "areas"}
    return changed


def write_requirements(section: str, old: Any, new: Any) -> set[str]:
    """Every MCP field a save of ``section`` needs: ``config`` and what ``changed_actions`` finds."""
    return {"config"} | changed_actions(section, old, new)


def refusal_text(field: str) -> str:
    """What a key is told when the table turns ``field`` (``kind.action``) off."""
    return (
        f"The administrator turned off '{field}' in Settings > Access > Client permissions, "
        "so this key may not do that. Nothing was changed."
    )

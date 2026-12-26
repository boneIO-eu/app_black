"""Action field validation helpers for WebUI config routes.

Standalone module (no FastAPI / router dependencies) so it can be imported
in unit tests without triggering python-multipart or other optional deps.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from boneio.const import LIGHT_FIELDS

_LOGGER = logging.getLogger(__name__)

# Fields allowed per action type. When an action is saved, only these fields
# (plus SHARED_FIELDS) are valid. Mirrors frontend ActionFields/helpers.ts.
ACTION_ALLOWED_FIELDS: dict[str, set[str]] = {
    "output": {"boneio_output", "action_output", "melody"} | set(LIGHT_FIELDS),
    "cover": {"boneio_cover", "action_cover", "data", "restore_tilt"},
    "mqtt": {"topic", "action_mqtt_msg"},
    # Sets a flag that conditions read. Offered by the input editor since
    # virtual switches landed, but missing here, so saving an input that used
    # it was refused as an unknown action type.
    "virtual_switch": {"boneio_virtual_switch", "action_output"},
}

SHARED_FIELDS: set[str] = {
    "action", "min_duration", "max_duration", "repeat", "repeat_interval",
    "condition", "conditions", "delay", "delay_cancel_on", "probability",
}

_EVENT_CLICK_TYPES = (
    "single", "double", "triple", "long",
    "double_then_long", "single_then_long", "double_then_single",
)
_BINARY_SENSOR_CLICK_TYPES = ("pressed", "released")


def clean_action_fields(action: dict) -> list[str]:
    """Remove fields from an action that don't belong to its action type.

    Mutates the action dict in place. Also strips empty/falsy condition
    and conditions fields.

    Args:
        action: Action dictionary to clean.

    Returns:
        List of removed field names (empty if no cleanup was needed).
    """
    action_type = (action.get("action") or "").lower()
    if not action_type:
        return []

    allowed = ACTION_ALLOWED_FIELDS.get(action_type)
    if allowed is None:
        return []

    valid_keys = SHARED_FIELDS | allowed
    removed: list[str] = []
    for key in list(action.keys()):
        if key not in valid_keys:
            del action[key]
            removed.append(key)

    # Strip empty/falsy condition fields so they don't pollute the YAML
    if "condition" in action and not action["condition"]:
        del action["condition"]
        if "condition" not in removed:
            removed.append("condition")
    if "conditions" in action:
        cond = action["conditions"]
        if not cond or (isinstance(cond, dict) and not cond.get("list")):
            del action["conditions"]
            if "conditions" not in removed:
                removed.append("conditions")

    return removed


def validate_action_fields(action: dict) -> str | None:
    """Validate that an action object does not mix fields from different action types.

    Args:
        action: Action dictionary as stored in config.

    Returns:
        Error message string if invalid, None if valid.
    """
    action_type = (action.get("action") or "").lower()
    if not action_type:
        return "Action missing 'action' field."

    allowed = ACTION_ALLOWED_FIELDS.get(action_type)
    if allowed is None:
        return f"Unknown action type: '{action_type}'."

    valid_keys = SHARED_FIELDS | allowed
    stale_keys = [k for k in action if k not in valid_keys]
    if stale_keys:
        return (
            f"Action '{action_type}' contains fields not allowed for this type: "
            f"{stale_keys}. Remove them or switch to the correct action type."
        )
    return None


def _get_conditions_from_action(action: dict) -> list[dict]:
    """Extract all condition dicts from an action.

    Args:
        action: Action dictionary.

    Returns:
        List of condition dicts (may be empty).
    """
    conditions: list[dict] = []
    if action.get("condition") and isinstance(action["condition"], dict):
        conditions.append(action["condition"])
    if action.get("conditions") and isinstance(action["conditions"], dict):
        for c in action["conditions"].get("list") or []:
            if isinstance(c, dict):
                conditions.append(c)
    return conditions


def _check_condition_self_reference(
    entity: dict, action: dict, section: str
) -> str | None:
    """Check if a condition references the entity's own binary_sensor state.

    Self-referencing conditions would create infinite loops (e.g. IN_48
    checking whether IN_48 is_on before executing its own action).

    Only applies to binary_sensor section entities.

    Args:
        entity: The entity dict containing the action.
        action: The action dict to check.
        section: Config section name.

    Returns:
        Error message if self-reference found, None otherwise.
    """
    if section != "binary_sensor":
        return None

    entity_input = entity.get("boneio_input", "")
    if not entity_input:
        return None

    for cond in _get_conditions_from_action(action):
        if cond.get("type") != "state":
            continue
        if cond.get("entity") != "binary_sensor":
            continue
        cond_entity_id = cond.get("entity_id", "")
        if cond_entity_id and cond_entity_id == entity_input:
            return (
                f"Self-referencing condition: binary_sensor '{entity_input}' "
                f"cannot check its own state (would cause an infinite loop)."
            )
    return None


def _check_sun_condition(action: dict, has_location: bool | None) -> str | None:
    """Check a sun condition's shape, and that the device knows where it is.

    A sun condition without a ``location:`` section is the worst kind of
    misconfiguration: at runtime it fails open, so the action keeps firing and
    the operator sees a feature that appears to work and never actually gates
    anything. Catching it at save time is the only place it is obvious.

    Args:
        action: The action dict to check.
        has_location: Whether the config has coordinates. None skips that part
            of the check (the caller could not tell).

    Returns:
        An error message, or None when the conditions are fine.
    """
    from boneio.core.utils.sun import ANCHOR_NAMES, PHASE_NAMES

    for cond in _get_conditions_from_action(action):
        if cond.get("type") != "sun":
            continue

        if has_location is False:
            return (
                "This action has a sun condition, but no location is "
                "configured. Set the coordinates in Settings → Device → "
                "Location first, or the condition will never block anything."
            )

        window = [key for key in ("after", "before") if cond.get(key)]
        phase = cond.get("phase")
        elevation = [key for key in ("above", "below") if cond.get(key) is not None]
        modes = [bool(window), bool(phase), bool(elevation)]

        if sum(modes) == 0:
            return (
                "Sun condition is empty: choose a window (after/before), a "
                "phase, or an elevation range."
            )
        if sum(modes) > 1:
            return (
                "Sun condition mixes a window, a phase and/or an elevation "
                "range. Use one of them."
            )

        for key in ("after", "before"):
            anchor = cond.get(key)
            if anchor and anchor not in ANCHOR_NAMES:
                return f"Unknown sun anchor '{anchor}' in '{key}'."

        if phase and phase not in PHASE_NAMES:
            return f"Unknown sun phase '{phase}'."

        above, below = cond.get("above"), cond.get("below")
        # A non-number is the schema's to report; compared here it would raise.
        numbers = all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (above, below))
        if numbers and above >= below:
            return (
                f"Sun elevation range is inverted: 'above' ({above}) must be "
                f"lower than 'below' ({below})."
            )

    return None


def validate_section_actions(
    section: str, data: list, has_location: bool | None = None
) -> list[str]:
    """Sanitize and validate all action objects in an event or binary_sensor section.

    First cleans stale fields from each action (e.g. ``data`` left over from
    a previous cover action type).  Then validates remaining fields.
    Also checks for self-referencing conditions in binary_sensor entities,
    and for sun conditions on a device with no configured location.

    Args:
        section: Config section name ('event' or 'binary_sensor').
        data: List of entity dicts from the section.
        has_location: Whether the config has a ``location:`` section, so sun
            conditions can be rejected before they reach a device that cannot
            evaluate them. None means the caller could not tell.

    Returns:
        List of error message strings (empty if all valid).
    """
    errors: list[str] = []
    click_types = (
        _EVENT_CLICK_TYPES if section == "event" else _BINARY_SENSOR_CLICK_TYPES
    )
    for entity in data:
        name = entity.get("name", entity.get("boneio_input", "unknown"))
        actions_block = entity.get("actions") or {}
        for click_type in click_types:
            for idx, action in enumerate(actions_block.get(click_type) or []):
                # Auto-clean stale fields first
                removed = clean_action_fields(action)
                if removed:
                    _LOGGER.warning(
                        "Entity '%s', %s[%d]: auto-stripped stale fields: %s",
                        name, click_type, idx, removed,
                    )
                # Then validate remaining fields
                err = validate_action_fields(action)
                if err:
                    errors.append(f"Entity '{name}', {click_type}[{idx}]: {err}")
                # Check for self-referencing conditions
                self_ref = _check_condition_self_reference(entity, action, section)
                if self_ref:
                    errors.append(f"Entity '{name}', {click_type}[{idx}]: {self_ref}")
                sun_err = _check_sun_condition(action, has_location)
                if sun_err:
                    errors.append(f"Entity '{name}', {click_type}[{idx}]: {sun_err}")
    return errors



#: The fields an action names its target with, by action type, as the runtime
#: looks the target up. A remote output or cover is an output or cover like
#: any other; ``mqtt`` points at a topic, with nothing here to check it against.
_TARGET_FIELDS: dict[str, tuple[str, ...]] = {
    "output": ("boneio_output",),
    "cover": ("boneio_cover",),
    "virtual_switch": ("boneio_virtual_switch",),
}

# An agent with a propose key adds a Zigbee socket or another controller's
# relay in two rounds, and must be told so: the target is a remote_outputs
# entry, and a proposed entry does not exist until it is approved.
_REMOTE_HINT = "; one on another device needs a remote_outputs entry first, saved (a proposal counts once approved)"

_TARGET_NAMES = {
    "output": "no output or output group '{0}'" + _REMOTE_HINT,
    "cover": "no cover '{0}'" + _REMOTE_HINT,
    "virtual_switch": "no virtual switch '{0}'",
}


def _action_targets(section_data: object):
    """Yield (entry index, path in the entry, target) for each targeted action."""
    if not isinstance(section_data, list):
        return
    for index, entry in enumerate(section_data):
        actions = entry.get("actions") if isinstance(entry, dict) else None
        if not isinstance(actions, dict):
            continue
        for click_type, items in actions.items():
            for position, action in enumerate(items if isinstance(items, list) else []):
                if not isinstance(action, dict):
                    continue
                kind = str(action.get("action") or "").lower()
                fields = _TARGET_FIELDS.get(kind)
                if not fields or not all(action.get(f) for f in fields):
                    continue
                where = f"actions.{click_type}[{position}].{fields[-1]}"
                yield index, where, (kind, *(str(action[f]) for f in fields))


def unknown_targets(
    section: str,
    data: object,
    stored: object,
    exists: Callable[[tuple[str, ...]], bool],
) -> list[str]:
    """Actions that point at something that does not exist, brought in by this save.

    The runtime skips such an action with a warning in the log, so nothing
    breaks and the button does nothing. A target the stored section already
    pointed at is let through even if it is gone: an output removed after its
    binding was made must not block every later save of the section.

    Args:
        section: Section name, for the error paths.
        data: The section being saved.
        stored: The section as stored, for the targets already there.
        exists: Whether a target, as ``(action type, *ids)``, exists.

    Returns:
        One ``path: message`` line per unknown target.
    """
    known = {target for _, _, target in _action_targets(stored)}
    return [
        f"{section}[{index}].{where}: {_TARGET_NAMES[target[0]].format(*target[1:])}"
        for index, where, target in _action_targets(data)
        if target not in known and not exists(target)
    ]


def hold_limit_errors(section: str, data: object, stored: object) -> list[str]:
    """Actions whose hold limits leave no moment to run in, brought in by this save.

    An action that is stored as it is passes: it must not block every later
    save of the section. Only where the limits apply: on a click that ends
    with a hold, of an input that tells how long it is held.

    Args:
        section: Section name, for the error paths.
        data: The section being saved.
        stored: The section as stored.

    Returns:
        One ``path: message`` line per such action.
    """
    from boneio.core.config import models
    from boneio.core.config.models.inputs import hold_time

    def held(entries: object):
        for index, entry in enumerate(entries if isinstance(entries, list) else []):
            actions = entry.get("actions") if isinstance(entry, dict) and entry.get("remote_source") != "can" else None
            for click in ("long", "double_then_long", "single_then_long"):
                items = actions.get(click) if isinstance(actions, dict) else None
                for position, action in enumerate(items if isinstance(items, list) else []):
                    if isinstance(action, dict):
                        yield f"{section}[{index}].actions.{click}[{position}]", action

    def filled(action: dict) -> object:
        """The action with its defaults, as one side may have them filled in and the other not."""
        return models.read("event", [{"id": "x", "actions": {"long": [action]}}], at_start=True)[0] or action

    errors = []
    for where, action in held(data):
        try:
            shortest, longest = (hold_time(action.get(key) or 0) for key in ("min_duration", "max_duration"))
        except ValueError:
            continue  # the model says so
        if longest and shortest >= longest and filled(action) not in [filled(old) for _, old in held(stored)]:
            errors.append(f"{where}: min_duration ({shortest:g} ms) has to be below max_duration ({longest:g} ms), "
                          "or the action never runs")
    return errors


def is_buzzer_entry(entry: dict) -> bool:
    """Whether an entry of the ``output`` section, as written, is a buzzer: by its kind or by its terminal."""
    return "buzzer" in (str(entry.get("kind")).lower(), str(entry.get("boneio_output")).lower())


def melody_errors(section: str, data: object, stored: object, is_buzzer: Callable[[str], bool | None]) -> list[str]:
    """Melodies on an output that is no buzzer, brought in by this save.

    One stored as it is passes, as in :func:`unknown_targets`: its output may
    have been made another one since.

    Args:
        section: Section name, for the error paths.
        data: The section being saved.
        stored: The section as stored.
        is_buzzer: Whether an output is a buzzer, by the id an action names it
            with; None when there is no such output, which others tell of.

    Returns:
        One ``path: message`` line per such action.
    """

    def melodies(entries: object):
        for index, entry in enumerate(entries if isinstance(entries, list) else []):
            actions = entry.get("actions") if isinstance(entry, dict) else None
            # A schedule has one list of them, everything else one for each click.
            lists = actions.items() if isinstance(actions, dict) else [("", actions)]
            for click, items in lists:
                for position, action in enumerate(items if isinstance(items, list) else []):
                    if (isinstance(action, dict) and str(action.get("action")).lower() == "output"
                            and action.get("melody") and action.get("boneio_output")):
                        where = f"{section}[{index}].actions{click and f'.{click}'}[{position}].melody"
                        yield where, (str(action["boneio_output"]), str(action["melody"]))

    known = {pair for _, pair in melodies(stored)}
    return [
        f"{where}: only a buzzer plays a melody, '{output}' is another output"
        for where, (output, melody) in melodies(data)
        if (output, melody) not in known and is_buzzer(output) is False
    ]


def buzzer_check(manager) -> Callable[[str], bool | None]:
    """``is_buzzer`` for :func:`melody_errors`, asking the running manager."""
    from boneio.components.output.buzzer import BuzzerOutput
    from boneio.core.utils import strip_accents

    def is_buzzer(output_id: str) -> bool | None:
        # As actions find them: by the id as written, else without accents and spaces.
        found = [output for key in (output_id, strip_accents(output_id))
                 if (output := manager.outputs.get_output(key) or manager.outputs.get_output_group(key))]
        return isinstance(found[0], BuzzerOutput) if found else None

    return is_buzzer


def target_check(manager) -> Callable[[tuple[str, ...]], bool]:
    """``exists`` for :func:`unknown_targets`, asking the running manager."""
    from boneio.core.utils import strip_accents

    def exists(target: tuple[str, ...]) -> bool:
        kind, *ids = target
        # As actions find them: by the id as written, else without accents and spaces.
        if kind == "output":
            return any(manager.outputs.get_output(key) or manager.outputs.get_output_group(key)
                       for key in (ids[0], strip_accents(ids[0])))
        if kind == "cover":
            return any(manager.covers.get_controllable(key) for key in (ids[0], strip_accents(ids[0])))
        return bool(manager.virtual_switches.get(ids[0]))

    return exists


def unknown_cover_group_members(data: object, stored: object, manager) -> list[str]:
    """Cover groups whose members, or own id, cannot work, brought in by this save.

    A member is a local or remote cover the manager knows. A group is not
    one: groups do not nest, and a group may not share an id with a cover,
    because both answer to the same topics. A member the stored group already
    listed passes even if it is gone, so a removed cover does not block every
    later save of the section.

    Args:
        data: The ``cover_group`` section being saved.
        stored: The section as stored, for the members already there.
        manager: The running manager, for ``covers.get_cover``.

    Returns:
        One ``path: message`` line per problem.
    """
    from boneio.core.utils import strip_accents

    entries = [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []
    # Covers and groups are keyed without accents, so an id is also tried that way.
    group_ids = {key for e in entries if e.get("id") for key in (str(e["id"]), strip_accents(str(e["id"])))}
    old = {
        str(e["id"]): {str(m) for m in e.get("covers") or []}
        for e in (stored if isinstance(stored, list) else [])
        if isinstance(e, dict) and e.get("id")
    }
    errors = []
    for index, entry in enumerate(data if isinstance(data, list) else []):
        if not isinstance(entry, dict):
            continue
        group = str(entry.get("id") or "")
        if group and any(manager.covers.get_cover(key) for key in (group, strip_accents(group))):
            errors.append(f"cover_group[{index}].id: '{group}' is already the id of a cover")
        members = entry.get("covers")
        for position, member in enumerate(members if isinstance(members, list) else []):
            member = str(member)
            where = f"cover_group[{index}].covers[{position}]"
            keys = (member, strip_accents(member))
            if member in group_ids or keys[1] in group_ids:
                errors.append(f"{where}: '{member}' is a cover group, groups cannot be members")
            elif not any(key in old.get(group, ()) for key in keys) and not any(
                manager.covers.get_cover(key) for key in keys
            ):
                errors.append(f"{where}: no cover '{member}'")
    return errors

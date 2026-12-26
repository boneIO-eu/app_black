"""What an alarm turns on is a person's: no API key, and no proposal of one, changes it or puts it to use.

The one place that knows which outputs those are and what touches them. Every
way a key's change takes to the configuration asks :func:`errors` with the
section as it will be; :func:`names` is for what switches an output itself.

Closed are the outputs the alarms name, every other entry on the same
terminal, what they work through (an expander, a remote device), and every new
reference to one: by an action, a group, a cover, a virtual switch, a template
or the topic that switches it. A reference that is there stays, and may be
taken away.
"""

from __future__ import annotations

import contextlib
import copy
import json
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from boneio.core.config.models.remote_devices import entry_scope
from boneio.core.config.secret_masking import mask_secrets
from boneio.core.config.sections import AGENT_ENTRY_PLATFORMS, AGENT_SECRET_KEYS
from boneio.core.config.yaml_util import (
    _i2c_address,
    merge_board_config,
    normalize_section,
    normalize_version,
)
from boneio.core.utils.naming import serial_key
from boneio.core.utils.timeperiod import plain_time_periods
from boneio.exceptions import ConfigurationException
from boneio.webui.template_entries import _listed, _same_name, is_alarm

#: Said of every such output, and nothing else of the alarm.
REFUSAL = "an alarm uses it, so only a person changes it or puts it to use, in the panel"

#: The expander behind an output, by its ``kind``: the field that names it, and its section.
_EXPANDERS = {"mcp": ("mcp_id", "mcp23017"), "pcf": ("pcf_id", "pcf8575"), "pca": ("pca_id", "pca9685")}
_EXPANDER_SECTIONS = frozenset(section for _, section in _EXPANDERS.values())
#: Sections whose entries switch the outputs they name, and what they are to those that name them.
_DRIVERS = {"output_group": "output", "cover": "cover", "cover_group": "cover", "virtual_switch": "virtual_switch"}
#: What a command topic of this controller switches, by its kind.
_COMMANDS = {"output": "output", "group": "output", "cover": "cover", "virtual_switch": "virtual_switch"}
#: Action types that name an output of another device themselves; a start rewrites them.
_OLDER_ACTIONS = frozenset({"remote_output", "remote_cover", "output_over_mqtt", "cover_over_mqtt"})
#: An action, by the list it is in: that of a click, or the one a schedule has.
_ACTION = re.compile(r"(actions(?:[._]\w+)?)\[\d+\]")


@dataclass
class _Closed:
    """What the alarms of a configuration turn on; each value is the output it is told of by."""

    #: Every id the outputs are called by.
    names: dict[str, str] = field(default_factory=dict)
    #: Where they are connected.
    places: dict[tuple, str] = field(default_factory=dict)
    interlocks: dict[str, str] = field(default_factory=dict)
    #: The expanders and remote devices they work through, as (section, id), and the addresses of the expanders,
    #: which are on one bus whatever kind they are, as ("address", address).
    behind: dict[tuple[str, Any], str] = field(default_factory=dict)
    #: By kind, what switches one when it is switched itself: the outputs, groups, covers and virtual switches.
    reach: dict[str, dict[str, str]] = field(default_factory=dict)
    #: The topics of other devices that switch one.
    topics: dict[str, str] = field(default_factory=dict)


def _entries(config: dict, section: str) -> list[dict]:
    return [entry for entry in _listed(config.get(section)) if isinstance(entry, dict)]


def _alarm_names(config: dict) -> dict[str, str]:
    """The ids the alarms name their outputs by."""
    platforms = AGENT_ENTRY_PLATFORMS["template"]
    return {_same_name(output["id"]): str(output["id"]) for entry in _entries(config, "template") if is_alarm(entry, platforms)
            for output in _listed(entry.get("outputs")) if isinstance(output, dict) and output.get("id")}


def _names(section: str, entry: dict) -> set[str]:
    """Everything an entry is called by: its id, the one it runs under, and its terminal on the board."""
    from boneio.webui.routes.config_core import _slug
    from boneio.webui.routes.config_entries import runtime_id

    names = [entry.get("id"), runtime_id(section, entry)]
    if section == "output":
        names.append(entry.get("boneio_output"))
        if entry.get("name") and entry.get("id") == _slug(str(entry["name"])):
            names.append(entry["name"])  # the id is made up for who reads it; it runs under its name
    return {_same_name(name) for name in names if name}


def _places(section: str, entry: dict, config: dict) -> set[tuple]:
    """Where an output is connected: its terminal, or the output of another device by each way that device is known."""
    if section == "output":
        if (kind := entry.get("kind")) == "buzzer":
            return {("buzzer",)}  # there is one, whatever an entry says of it
        return {(kind, str(entry.get(_EXPANDERS[kind][0])) if kind in _EXPANDERS else "", str(entry.get("pin")))} if kind else set()
    if not entry.get("device_id") or not entry.get("output_id"):
        return set()
    known = {str(entry["device_id"])}
    for device in _entries(config, "remote_devices"):
        if str(device.get("id")) == str(entry["device_id"]):
            blocks = [device[key] for key in ("boneio_api", "esphome_api", "wled", "can") if isinstance(device.get(key), dict)]
            known |= {str(block[key]) for block in blocks for key in ("serial", "host") if block.get(key)}
    return {("remote", serial_key(name), _same_name(entry["output_id"])) for name in known}


def _outputs(section: str, config: dict) -> Iterator[tuple[int, dict]]:
    """The entries of a section an alarm could name, with their index; a remote cover is none."""
    for index, entry in enumerate(_listed(config.get(section))):
        if isinstance(entry, dict) and entry_scope(section, entry) == "output":
            yield index, entry


def _with_board(config: dict) -> dict:
    """The configuration with what the board's map says of its outputs and expanders."""
    own = {section: copy.deepcopy(config[section]) for section in ("boneio", "output", "mcp23017") if config.get(section)}
    # A terminal the board has not is refused by the save's own checks.
    with contextlib.suppress(ConfigurationException, AttributeError, KeyError, TypeError):
        own = merge_board_config(own)
    return {**config, **own}


def _closed(config: dict, manager: Any) -> _Closed | None:
    """What the alarms of ``config``, which has its board's map in it, turn on; None when they turn on nothing."""
    from boneio.webui.routes.config_entries import _references

    if not (named := _alarm_names(config)):
        return None
    held = _Closed(names=dict(named))
    outputs = [(section, entry) for section in ("output", "remote_outputs") for _, entry in _outputs(section, config)]
    for section, entry in outputs:
        if found := next((named[name] for name in _names(section, entry) if name in named), None):
            held.places |= dict.fromkeys(_places(section, entry, config), found)
    for section, entry in outputs:
        if (found := _one_of(held, section, entry, config)) is None:
            continue
        held.names |= dict.fromkeys(_names(section, entry), found)
        held.interlocks |= dict.fromkeys(_interlocks(entry), found)
        if section == "remote_outputs":
            held.behind["remote_devices", str(entry.get("device_id"))] = found
            held.topics |= dict.fromkeys(_topics(entry, config, manager), found)
        elif entry.get("kind") in _EXPANDERS:
            by, where = _EXPANDERS[entry["kind"]]
            held.behind[where, str(entry.get(by))] = found
    for (section, name), found in list(held.behind.items()):
        for entry in _entries(config, section) if section != "remote_devices" else ():
            if name in (str(entry.get("id")), str(entry.get("address"))):
                held.behind["address", _i2c_address(entry.get("address"))] = found
    held.reach = {"output": dict(held.names), "cover": {}, "virtual_switch": {}}
    drivers = [(section, entry) for section in _DRIVERS for entry in _entries(config, section)]
    grown = True
    while grown:
        grown = False
        for section, entry in drivers:
            reach, names = held.reach[_DRIVERS[section]], _names(section, entry)
            if names <= reach.keys():
                continue
            found = next((found for path, kind, name in _references(section, entry) if not path.endswith("entity_id")
                          and (found := _reached(held, kind, name, manager))), None)
            if found:
                reach |= dict.fromkeys(names, found)
                grown = True
    return held


def _one_of(held: _Closed, section: str, entry: dict, config: dict) -> str | None:
    """The alarm's output an entry is, or shares its terminal with."""
    return next((held.names[name] for name in _names(section, entry) if name in held.names), None) or next(
        (held.places[place] for place in _places(section, entry, config) if place in held.places), None)


def _interlocks(entry: dict) -> set[str]:
    groups = entry.get("interlock_group") or []
    return {str(group).strip() for group in (groups if isinstance(groups, list) else [groups]) if group}


def _topics(entry: dict, config: dict, manager: Any) -> Iterator[str]:
    """The beginnings of the topics another device takes commands for an output on."""
    name, output = str(entry.get("device_id")), str(entry.get("output_id"))
    device = next((one for one in _entries(config, "remote_devices") if str(one.get("id")) == name), {})
    protocol = device.get("protocol")
    if protocol == "mqtt":
        yield f"boneio/{name}/cmd/output/{output}/"
        yield f"{name}/cmd/output/{output}/"
        yield f"{name}/switch/{output}/"
    elif protocol == "boneio_api":
        yield f"boneio/{(device.get('boneio_api') or {}).get('serial')}/cmd/output/{output}/"
    elif protocol == "zigbee2mqtt":
        base = (device.get("zigbee2mqtt") or {}).get("base_topic") or "zigbee2mqtt"
        ieee = output.split("/", 1)[0]
        yield f"{base}/{ieee}/"
        # The bridge takes the name people gave the device as well.
        running = getattr(getattr(manager, "remote_devices", None), "get_device", lambda _name: None)(name)
        known = getattr(running, "_by_ieee", None)
        if isinstance(known, dict) and ieee in known:
            yield f"{base}/{known[ieee].friendly_name}/"


def _reached(held: _Closed, kind: str, name: str, manager: Any) -> str | None:
    """The alarm's output that what a reference names is, or switches."""
    if kind != "topic":
        return held.reach.get(kind, {}).get(_same_name(name))
    if found := next((found for topic, found in held.topics.items() if name.lower().startswith(topic.lower())), None):
        return found
    own = f"{getattr(manager.config_helper, 'topic_prefix', None)}/cmd/"
    what, _, rest = name.removeprefix(own).partition("/")
    if not name.startswith(own) or not rest:
        return None
    thing = rest.split("/", 1)[0]
    if what == "can_output":
        # An output of a boneIO Black on CAN, by the name Home Assistant knows it by.
        keys = getattr(getattr(getattr(manager, "canopen", None), "slave_entities", None), "keys", None)
        target = keys.get(thing) if isinstance(keys, dict) else None
        return held.places.get(("remote", serial_key(target[0]), _same_name(target[2]))) if target else None
    return held.reach.get(_COMMANDS.get(what, ""), {}).get(_same_name(thing))


# ------------------------------------------------------------------ a change


def _normal(section: str, entry: dict) -> dict:
    """An entry as the application reads it, however it is written: what a key was shown and what the file holds alike."""
    entry = plain_time_periods(copy.deepcopy(entry))
    read = normalize_section(section, [entry]) or [entry]
    entry = mask_secrets(plain_time_periods(read[0]), AGENT_SECRET_KEYS)
    return {name: value for name, value in entry.items() if value not in (None, "", [], {})}


def _text(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _called(section: str, entry: dict) -> str:
    from boneio.webui.routes.config_entries import runtime_id

    return str(entry.get("id") or runtime_id(section, entry) or entry.get("name") or "")


def _of_an_alarm(section: str, config: dict, held: _Closed) -> list[tuple[int, dict, str]]:
    """The entries of a section that are closed themselves: index, entry, and the output it is about."""
    if section in ("output", "remote_outputs"):
        return [(index, entry, found) for index, entry in _outputs(section, config)
                if (found := _one_of(held, section, entry, config))]
    return [(index, entry, found) for index, entry in enumerate(_listed(config.get(section))) if isinstance(entry, dict)
            and (found := held.behind.get((section, str(entry.get("id"))))
                 or "address" in entry and held.behind.get(("address", _i2c_address(entry["address"]))))]


def _changed(section: str, before: dict, after: dict, held: _Closed) -> list[str]:
    """Closed entries that are not as they were, are gone, or are new."""
    old = [(_normal(section, entry), entry, found) for _, entry, found in _of_an_alarm(section, before, held)]
    errors, new = [], []
    for index, entry, found in _of_an_alarm(section, after, held):
        normal = _normal(section, entry)
        same = next((one for one in old if _text(one[0]) == _text(normal)), None)
        if same is None:
            new.append((index, entry, normal, found))
        else:
            old.remove(same)
    itself = section in ("output", "remote_outputs")

    def about(name: str, found: str) -> str:
        if _same_name(name) == _same_name(found):
            return REFUSAL
        return f"it {'is connected as' if itself else 'serves'} '{found}': {REFUSAL}"

    for index, entry, normal, found in new:
        name = _called(section, entry)
        same = next((one for one in old if _called(section, one[1]) == name), None)
        if same is None:
            what = f"'{name}' takes the id or the {'terminal' if itself else 'address'} of one there is"
        else:
            old.remove(same)
            what = f"'{name}' gets another " + ", ".join(
                key for key in sorted(normal.keys() | same[0].keys()) if _text(normal.get(key)) != _text(same[0].get(key)))
        errors.append(f"{section}[{index}]: {what}: {about(name, found)}.")
    return errors + [f"{section}: '{(name := _called(section, entry))}' is left out: {about(name, found)}."
                     for _, entry, found in old]


def _joined(section: str, before: dict, after: dict, held: _Closed) -> list[str]:
    """Outputs that join an interlock group of a closed one, which one of them on keeps off."""
    was = {_called(section, entry): _interlocks(entry) for _, entry in _outputs(section, before)}
    return [
        f"{section}[{index}].interlock_group: '{group}' is the interlock group of '{held.interlocks[group]}': {REFUSAL}."
        for index, entry in _outputs(section, after) if not _one_of(held, section, entry, after)
        for group in sorted((_interlocks(entry) & held.interlocks.keys()) - was.get(_called(section, entry), set()))
    ]


def _uses(section: str, entry: dict, held: _Closed, manager: Any) -> list[tuple[str, str, str, str]]:
    """What in an entry refers to a closed output: the path, the name there, the output, and what makes it the same use.

    An action is the same use as long as the whole of it is, on the same click.
    """
    from boneio.webui.routes.config_entries import _references

    def actions(entry: dict) -> Iterator[tuple[str, dict]]:
        lists = {name: value for name, value in entry.items() if str(name).startswith("actions")}
        if isinstance(entry.get("actions"), dict):
            lists |= {f"actions.{click}": value for click, value in entry["actions"].items()}
        for name, value in lists.items():
            yield from ((f"{name}[{index}]", action) for index, action in enumerate(_listed(value)) if isinstance(action, dict))

    def older(action: dict) -> bool:
        return "pin" in action or str(action.get("action")).lower() in _OLDER_ACTIONS

    # Reading one as the application does takes time: only of what may be one.
    if not any(_reached(held, kind, name, manager) for _, kind, name in _references(section, entry)) and not any(
        older(action) for _, action in actions(entry)
    ):
        return []
    entry = _normal(section, entry)
    by_path = dict(actions(entry))

    def use(path: str, name: str) -> str:
        at = _ACTION.match(path)
        if at and not path.endswith("entity_id"):
            return _text([at[1], by_path[at[0]]])
        return _text([re.sub(r"\[\d+\]", "", path), name])

    uses = [(path, name, found, use(path, name)) for path, kind, name in _references(section, entry)
            if (found := _reached(held, kind, name, manager))]
    return uses + [(path, "", "", _text(action)) for path, action in by_path.items() if older(action)]


def _new_uses(section: str, before: dict, after: dict, held: _Closed, manager: Any) -> list[str]:
    """References to a closed output, or to what switches one, that were not there."""
    was: Counter = Counter()
    for entry in _listed(before.get(section)):
        if isinstance(entry, dict) and (uses := _uses(section, entry, held, manager)):
            was.update((_called(section, entry), same) for *_, same in uses)
    errors = []
    for index, entry in enumerate(_listed(after.get(section))):
        for path, name, found, same in _uses(section, entry, held, manager) if isinstance(entry, dict) else ():
            use = (_called(section, entry), same)
            if was[use]:
                was[use] -= 1
            elif not name:
                errors.append(f"{section}[{index}].{path}: an action in an older form; send it as boneio_get_config "
                              "shows actions, with boneio_output or boneio_cover.")
            elif _same_name(name) == _same_name(found):
                errors.append(f"{section}[{index}].{path}: '{name}': {REFUSAL}.")
            else:
                errors.append(f"{section}[{index}].{path}: '{name}' is, or switches, '{found}': {REFUSAL}.")
    return errors


def errors(section: str, data: Any, config: dict, manager: Any) -> list[str]:
    """Why a key may not make ``section`` into ``data``, one line for each thing that touches an alarm's output.

    Asked of data that passed the checks of a save. Not on the event loop:
    what an alarm may be about is read as the application reads it.

    Args:
        section: The section changed.
        data: The whole section as it will be.
        config: The whole configuration as it is served now. Not modified.
        manager: The running manager, for the topics it and other devices listen on.
    """
    from boneio.webui.routes.config_core import api_shape

    if not _alarm_names(config):
        return []
    before = _with_board(config)
    held = _closed(before, manager)
    if held is None:
        return []
    if section == "boneio":
        old, new = config.get("boneio") or {}, data if isinstance(data, dict) else {}
        found = next((found for (kind, *_), found in held.places.items() if kind != "remote"), None)
        return [f"boneio.{name}: another board has other terminals, and it is about '{found}': {REFUSAL}."
                for name, read in (("device_type", str), ("version", normalize_version))
                if found and read(old.get(name) or "") != read(new.get(name) or "")]
    if not isinstance(data, list):
        return []
    # As it would be served, as the other sections are: ids filled in, a click's actions in one place.
    after = {**config, **api_shape({section: copy.deepcopy(data)})}
    if section in ("output", "mcp23017"):
        after = _with_board(after)
    if section in ("output", "remote_outputs"):
        return _changed(section, before, after, held) + _joined(section, before, after, held)
    if section == "remote_devices" or section in _EXPANDER_SECTIONS:
        return _changed(section, before, after, held)
    return _new_uses(section, before, after, held, manager)


def names(config: dict, manager: Any) -> frozenset[str]:
    """Every id the outputs the alarms turn on are called by, as :func:`_same_name` writes them."""
    held = _closed(_with_board(config), manager) if _alarm_names(config) else None
    return frozenset(held.names) if held else frozenset()

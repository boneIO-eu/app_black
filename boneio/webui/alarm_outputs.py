"""What an alarm turns on is a person's: no API key, and no proposal of one, changes it or puts it to use.

The one place that knows which outputs those are and what touches them. Every
way a key's change takes to the configuration asks :func:`errors` with the
section as it will be; :func:`names` is for what switches an output itself.

Closed are the outputs the alarms name, every other entry on the same
terminal, what they work through (an expander, a remote device), and every new
reference to one: by an action, a group, a cover, a virtual switch, a template
or the topic that switches it, and so are the topics an alarm itself takes
commands on. A reference that is there stays, and may be taken away; as long
as it is there, what makes it run stays as well.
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
from boneio.core.utils.naming import host_key, serial_key
from boneio.core.utils.timeperiod import plain_time_periods
from boneio.exceptions import ConfigurationException
from boneio.webui.template_entries import _listed, _same_name, is_alarm

#: Said of every such output, and nothing else of the alarm.
REFUSAL = "an alarm uses it, so only a person changes it or puts it to use, in the panel"
#: Said of a topic an alarm takes commands on.
ALARM_TOPIC_REFUSAL = "an alarm takes commands there, so only a person has something sent to it, in the panel"

#: The expander behind an output, by its ``kind``: the field that names it, and its section.
_EXPANDERS = {"mcp": ("mcp_id", "mcp23017"), "pcf": ("pcf_id", "pcf8575"), "pca": ("pca_id", "pca9685")}
_EXPANDER_SECTIONS = frozenset(section for _, section in _EXPANDERS.values())
#: Sections whose entries switch the outputs they name, and what they are to those that name them.
_DRIVERS = {
    "output_group": "output", "cover": "cover", "cover_group": "cover", "virtual_switch": "virtual_switch",
    "schedule": "schedule", "irrigation": "irrigation",
}
#: The same of the entries of the ``template`` section, by platform.
_TEMPLATES = {"thermostat": "climate", "gate_cover": "gate", "irrigation": "irrigation"}
#: What a command topic of this controller switches, by the kind in it.
_COMMANDS = {
    "output": ("output",), "group": ("output",), "cover": ("cover", "gate"), "virtual_switch": ("virtual_switch",),
    "schedule": ("schedule",), "climate": ("climate",), "irrigation": ("irrigation",),
}
#: Where an alarm takes commands, of this controller or another one.
_ALARM_TOPIC = re.compile(r"(?:^|/)cmd/alarm/", re.IGNORECASE)
#: Where an output of another controller, or of an ESPHome device over MQTT, takes commands: whose it is, and which.
_REMOTE_TOPIC = re.compile(r"(.+?)/(?:cmd/output|switch|light)/([^/]+)/", re.IGNORECASE)
#: Action types that name an output of another device themselves; a start rewrites them.
_OLDER_ACTIONS = frozenset({"remote_output", "remote_cover", "output_over_mqtt", "cover_over_mqtt"})
#: An action, by the list it is in: that of a click, or the one a schedule has.
_ACTION = re.compile(r"(actions(?:[._]\w+)?)\[\d+\]")
#: References that only read: the state in a condition, the window a schedule waits for.
_READS = re.compile(r"(?:^|\.)(?:entity_id|trigger\.cover)$")
#: Sections whose entries run something themselves, and their fields that say nothing of when they do. Their actions
#: are looked at one by one.
_RUN_THEMSELVES = frozenset({
    "event", "binary_sensor", "remote_inputs", "threshold", "schedule", "virtual_switch", "template", "irrigation"})
_BESIDE = frozenset({"id", "name", "description", "area", "icon", "show_in_ha", "device_class"})


@dataclass(frozen=True)
class _Remote:
    """An output of another device, as far as what is known tells which one it is."""

    #: The id of the device in the configuration.
    device: str
    #: What kind of device it is, whatever link it is reached over, and what tells it from others; None when nothing does.
    family: str
    key: str | None
    #: The output by its number and by its id there; None when that is not known.
    number: int | None = None
    name: str | None = None


@dataclass
class _Closed:
    """What the alarms of a configuration turn on; each value is the output it is told of by."""

    #: Every id the outputs are called by.
    names: dict[str, str] = field(default_factory=dict)
    #: The terminals they are connected to, and the outputs of other devices.
    places: dict[tuple, str] = field(default_factory=dict)
    remotes: dict[_Remote, str] = field(default_factory=dict)
    interlocks: dict[str, str] = field(default_factory=dict)
    #: The expanders and remote devices they work through, as (section, id), and the addresses of the expanders,
    #: which are on one bus whatever kind they are, as ("address", address).
    behind: dict[tuple[str, Any], str] = field(default_factory=dict)
    #: By kind, what switches one when it is switched itself: the outputs, groups, covers, thermostats and so on.
    reach: dict[str, dict[str, str]] = field(default_factory=dict)
    #: The beginnings of the topics of Zigbee devices that switch one, and the command topics of outputs with their own.
    topics: dict[str, str] = field(default_factory=dict)


def _entries(config: dict, section: str) -> list[dict]:
    return [entry for entry in _listed(config.get(section)) if isinstance(entry, dict)]


def _alarms(config: dict) -> list[dict]:
    platforms = AGENT_ENTRY_PLATFORMS["template"]
    return [entry for entry in _entries(config, "template") if is_alarm(entry, platforms)]


def _ids_in(value: Any) -> Iterator[str]:
    """The ids in an alarm's ``outputs``, also in one written another way than as a list of blocks."""
    if isinstance(value, list):
        for one in value:
            yield from _ids_in(one)
    elif isinstance(value, dict):
        named = [one for key, one in value.items() if str(key).lower() == "id"]
        yield from _ids_in(named or list(value.values()))
    elif value not in (None, "") and not isinstance(value, bool):
        yield str(value)


def _alarm_names(config: dict, manager: Any) -> dict[str, str]:
    """The ids the alarms name their outputs by: those configured, and those that run.

    An alarm whose entry does not read goes on as it was.
    """
    running = getattr(getattr(getattr(manager, "templates", None), "alarm_manager", None), "items", None) or ()
    names = [str(name) for alarm in running for name, _ in getattr(alarm, "named_outputs", ())]
    names += [name for entry in _alarms(config) for name in _ids_in(entry.get("outputs"))]
    return {_same_name(name): name for name in names}


def _names(section: str, entry: dict) -> set[str]:
    """Everything an entry is called by: its id, and the one it runs under."""
    from boneio.webui.routes.config_core import _slug
    from boneio.webui.routes.config_entries import runtime_id

    names = [entry.get("id"), runtime_id(section, entry)]
    if section == "output" and entry.get("name") and entry.get("id") == _slug(str(entry["name"])):
        names.append(entry["name"])  # the id is made up for who reads it; it runs under its name
    return {_same_name(name) for name in names if name}


def _place(entry: dict) -> tuple | None:
    """The terminal an output of this controller is connected to."""
    if (kind := entry.get("kind")) == "buzzer":
        return ("buzzer",)  # there is one, whatever an entry says of it
    at = _same_name(entry.get(_EXPANDERS[kind][0])) if kind in _EXPANDERS else ""
    return (kind, at, str(entry.get("pin"))) if kind else None


def _black(name: Any) -> str:
    """A boneIO Black by its serial, from that or from the beginning of its topics."""
    return serial_key(str(name).lower().removeprefix("boneio/"))


def _remote(entry: dict, config: dict, manager: Any) -> _Remote:
    """Which output of which other device an entry of ``remote_outputs`` is."""
    name, output = str(entry.get("device_id")), str(entry.get("output_id")).strip()
    if topic := entry.get("command_topic"):
        # Whatever device and output it is called, the topic is what switches it.
        return _Remote(str(topic), "topic", str(topic), name=_same_name(str(topic)))
    device = next((one for one in _entries(config, "remote_devices") if str(one.get("id")) == name), {})
    protocol = str(device.get("protocol") or "")
    block = device.get(protocol) if isinstance(device.get(protocol), dict) else {}
    if protocol == "wled":
        # "main" is the whole device, every segment of it.
        return _Remote(name, "wled", host_key(block.get("host")), int(output) if output.isdecimal() else None)
    if protocol == "esphome_api" or protocol == "mqtt" and device.get("device_type") == "esphome":
        # Its topics begin with its name, which its host name is as well.
        return _Remote(name, "esphome", host_key(block.get("host") or name), name=_same_name(output))
    if protocol == "zigbee2mqtt":
        return _Remote(name, "zigbee", str(block.get("base_topic") or "zigbee2mqtt"), name=_same_name(output))
    if protocol == "can":
        # The serial there is the low half of the MAC address, that of everything else its end.
        serial = str(block.get("serial") or "")
        described = _description(name, manager)
        found = next((one for one in described if one.id == output), None)
        number = found.index if found else int(output) if output.isdecimal() else None
        found = found or next((one for one in described if one.index == number), None)
        known = found.id if found else None if output.isdecimal() else output
        return _Remote(name, "black", f"blk{serial[-6:].lower()}" if serial else None, number,
                       _same_name(known) if known else None)
    return _Remote(name, "black" if protocol else "", _black((device.get("boneio_api") or {}).get("serial") or name),
                   name=_same_name(output))


def _description(device: str, manager: Any) -> list:
    """The outputs a boneIO Black on CAN told of; none when it was not heard."""
    running = getattr(getattr(manager, "remote_devices", None), "get_device", lambda _name: None)(device)
    nodes = getattr(getattr(manager, "canopen", None), "nodes", None)
    node = nodes.get(getattr(running, "node_id", None)) if isinstance(nodes, dict) else None
    return list(getattr(getattr(node, "description", None), "outputs", None) or ())


def _is_other(one: _Remote, two: _Remote) -> bool:
    """Whether it is certain that these are two outputs."""
    if one.device != two.device:
        if one.family != two.family:
            return True
        if one.key and two.key and one.key != two.key:
            return True
    if one.number is not None and two.number is not None:
        return one.number != two.number
    return one.name is not None and two.name is not None and one.name != two.name


def _outputs(section: str, config: dict) -> Iterator[tuple[int, dict]]:
    """The entries of a section an alarm could name, with their index; a remote cover is none."""
    for index, entry in enumerate(_listed(config.get(section))):
        if isinstance(entry, dict) and entry_scope(section, entry) == "output":
            yield index, entry


def _with_board(config: dict, *sections: str) -> dict:
    """The configuration with what the board's map says of these sections: outputs, inputs, its expanders."""
    own = {section: copy.deepcopy(config[section]) for section in ("boneio", *sections) if config.get(section)}
    # A terminal the board has not is refused by the save's own checks.
    with contextlib.suppress(ConfigurationException, AttributeError, KeyError, TypeError):
        own = merge_board_config(own)
    return {**config, **own}


def _closed(config: dict, manager: Any) -> _Closed | None:
    """What the alarms of ``config`` turn on; None when there is no alarm."""
    from boneio.webui.routes.config_entries import _references

    named = _alarm_names(config, manager)
    if not named and not _alarms(config):
        return None
    config = _with_board(config, "output", "mcp23017")
    held = _Closed(names=dict(named))
    outputs = [(section, entry) for section in ("output", "remote_outputs") for _, entry in _outputs(section, config)]
    for section, entry in outputs:
        if found := next((named[name] for name in _names(section, entry) if name in named), None):
            if section == "remote_outputs":
                held.remotes[_remote(entry, config, manager)] = found
            elif place := _place(entry):
                held.places[place] = found
    for section, entry in outputs:
        if (found := _one_of(held, section, entry, config, manager)) is None:
            continue
        held.names |= dict.fromkeys(_names(section, entry), found)
        held.interlocks |= dict.fromkeys(_interlocks(entry), found)
        if section == "remote_outputs":
            held.behind["remote_devices", str(entry.get("device_id"))] = found
            held.topics |= dict.fromkeys(_zigbee_topics(_remote(entry, config, manager), manager), found)
            if topic := entry.get("command_topic"):
                held.topics[str(topic)] = found
        elif entry.get("kind") in _EXPANDERS:
            by, where = _EXPANDERS[entry["kind"]]
            held.behind[where, str(entry.get(by))] = found
    for (section, name), found in list(held.behind.items()):
        for entry in _entries(config, section) if section != "remote_devices" else ():
            if name in (str(entry.get("id")), str(entry.get("address"))):
                held.behind["address", _i2c_address(entry.get("address"))] = found
    held.reach = {kind: {} for kind in {*_DRIVERS.values(), *_TEMPLATES.values()}} | {"output": dict(held.names)}
    drivers = [(section, kind, entry) for section, kind in _DRIVERS.items() for entry in _entries(config, section)]
    drivers += [("template", _TEMPLATES[entry["platform"]], entry) for entry in _entries(config, "template")
                if entry.get("platform") in _TEMPLATES]
    grown = True
    while grown:
        grown = False
        for section, kind, entry in drivers:
            reach, names = held.reach[kind], _names(section, entry)
            if names <= reach.keys():
                continue
            found = next((found for path, what, name in _references(section, entry)
                          if (found := _reached(held, path, what, name, manager)) and not _READS.search(path)), None)
            if found:
                reach |= dict.fromkeys(names, found)
                grown = True
    return held


def _one_of(held: _Closed, section: str, entry: dict, config: dict, manager: Any) -> str | None:
    """The alarm's output an entry is, or shares its terminal with."""
    if found := next((held.names[name] for name in _names(section, entry) if name in held.names), None):
        return found
    if section != "remote_outputs":
        return held.places.get(_place(entry) or ())
    if (topic := entry.get("command_topic")) and (found := _on_topic(held, str(topic), manager)):
        return found
    return _switched(held, _remote(entry, config, manager), manager)


def _switched(held: _Closed, remote: _Remote, manager: Any) -> str | None:
    """The alarm's output that an output of another device is, or cannot be told from."""
    if remote.key and remote.key == _black(_own_topics(manager)) and remote.family == "black" and remote.name in held.names:
        return held.names[remote.name]  # the other controller is this one
    return next((found for one, found in held.remotes.items() if not _is_other(one, remote)), None)


def _own_topics(manager: Any) -> str:
    return str(getattr(getattr(manager, "config_helper", None), "topic_prefix", None))


def _interlocks(entry: dict) -> set[str]:
    groups = entry.get("interlock_group") or []
    return {str(group).strip() for group in (groups if isinstance(groups, list) else [groups]) if group}


def _zigbee_topics(remote: _Remote, manager: Any) -> Iterator[str]:
    """The beginnings of the topics a bridge takes commands for a Zigbee device on: by its address, and by its name."""
    if remote.family != "zigbee":
        return
    ieee = str(remote.name).split("/", 1)[0]
    yield f"{remote.key}/{ieee}/"
    running = getattr(getattr(manager, "remote_devices", None), "get_device", lambda _name: None)(remote.device)
    known = getattr(running, "_by_ieee", None)
    if isinstance(known, dict):
        yield from (f"{remote.key}/{one.friendly_name}/" for name, one in known.items() if str(name).lower() == ieee)


def _reached(held: _Closed, path: str, kind: str, name: str, manager: Any) -> str | None:
    """The alarm's output that what a reference names is, or switches; of one that only reads, that it is.

    For a topic an alarm takes commands on, the topic itself.
    """
    if _READS.search(path):
        return held.names.get(_same_name(name)) if kind == "output" else None
    if kind != "topic":
        return held.reach.get(kind, {}).get(_same_name(name))
    if not _ACTION.match(path):
        return None  # one that is listened to
    return _on_topic(held, name, manager)


def _on_topic(held: _Closed, name: str, manager: Any) -> str | None:
    """The alarm's output that a message on this topic switches; the topic itself when an alarm takes commands on it."""
    if _ALARM_TOPIC.search(name):
        return name
    asked = name.lower()
    if found := next((found for topic, found in held.topics.items()
                      if asked == topic.lower() or topic.endswith("/") and asked.startswith(topic.lower())), None):
        return found
    own = f"{_own_topics(manager)}/cmd/"
    if not name.lower().startswith(own.lower()):
        if not (at := _REMOTE_TOPIC.match(name)):
            return None
        whose = at[1].lower().removeprefix("boneio/")
        output = _same_name(at[2])
        device = next((one.device for one in held.remotes if _same_name(one.device) == whose), at[1])
        families = [_Remote(device, "black", _black(at[1]), name=output), _Remote(device, "esphome", host_key(at[1]), name=output)]
        return next((found for one in families if (found := _switched(held, one, manager))), None)
    what, _, rest = name[len(own):].partition("/")
    thing = _same_name(rest.split("/", 1)[0])
    if what.lower() == "can_output":
        return next((found for one, found in held.remotes.items() if _is_can_key(thing, one)), None)
    return next((held.reach[kind][thing] for kind in _COMMANDS.get(what.lower(), ()) if thing in held.reach.get(kind, {})), None)


def _is_can_key(key: str, remote: _Remote) -> bool:
    """Whether Home Assistant's name for an output of a boneIO Black on CAN may be this one's."""
    from boneio.core.manager.can_slave_ha import entity_key

    if remote.name is None:
        return key.startswith(_same_name(entity_key(remote.device, "")))
    return key == _same_name(entity_key(remote.device, remote.name))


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


def _of_an_alarm(section: str, config: dict, held: _Closed, manager: Any) -> list[tuple[int, dict, str]]:
    """The entries of a section that are closed themselves: index, entry, and the output it is about."""
    if section in ("output", "remote_outputs"):
        return [(index, entry, found) for index, entry in _outputs(section, config)
                if (found := _one_of(held, section, entry, config, manager))]
    return [(index, entry, found) for index, entry in enumerate(_listed(config.get(section))) if isinstance(entry, dict)
            and (found := held.behind.get((section, str(entry.get("id"))))
                 or "address" in entry and held.behind.get(("address", _i2c_address(entry["address"]))))]


def _changed(section: str, before: dict, after: dict, held: _Closed, manager: Any) -> list[str]:
    """Closed entries that are not as they were, are gone, or are new."""
    old = [(_normal(section, entry), entry, found) for _, entry, found in _of_an_alarm(section, before, held, manager)]
    errors, new = [], []
    for index, entry, found in _of_an_alarm(section, after, held, manager):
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


def _kind_of(device: dict) -> str | None:
    """What kind of device it is, as far as another entry may be the same one; None when its own id or serial tells."""
    protocol, kind = device.get("protocol"), device.get("device_type") or "boneio_black"
    if protocol == "wled":
        return "WLED"
    if protocol == "esphome_api" or kind == "esphome":
        return "ESPHome"
    if kind == "boneio_black":
        return "boneIO Black on CAN" if protocol == "can" else "boneIO Black on the network"
    return None


#: Which device an entry of a kind may be once more: an ESPHome or WLED device by another address, a boneIO Black by its
#: other link. On CAN that goes by its MAC address, on the network by a serial that may have been set.
_MAY_BE = {
    "WLED": "WLED", "ESPHome": "ESPHome",
    "boneIO Black on CAN": "boneIO Black on the network", "boneIO Black on the network": "boneIO Black on CAN",
}


def _added_again(before: dict, after: dict, held: _Closed) -> list[str]:
    """New remote devices that may be one an alarm uses an output of. Nobody is asked: no name is looked up."""
    devices = _entries(before, "remote_devices")
    there = {str(device.get("id")) for device in devices}
    used = {remote.device for remote in held.remotes}
    kinds = {_kind_of(device) for device in devices if str(device.get("id")) in used}
    return [
        f"remote_devices[{index}]: an alarm uses an output of a device of the kind {_MAY_BE[kind]}, and '{device.get('id')}' "
        "may be that one, so only a person adds it, in the panel."
        for index, device in enumerate(_listed(after.get("remote_devices")))
        if isinstance(device, dict) and str(device.get("id")) not in there
        and (kind := _kind_of(device)) and _MAY_BE[kind] in kinds
    ]


def _joined(section: str, before: dict, after: dict, held: _Closed, manager: Any) -> list[str]:
    """Outputs that join an interlock group of a closed one, which one of them on keeps off."""
    was = {_called(section, entry): _interlocks(entry) for _, entry in _outputs(section, before)}
    return [
        f"{section}[{index}].interlock_group: '{group}' is the interlock group of '{held.interlocks[group]}': {REFUSAL}."
        for index, entry in _outputs(section, after) if not _one_of(held, section, entry, after, manager)
        for group in sorted((_interlocks(entry) & held.interlocks.keys()) - was.get(_called(section, entry), set()))
    ]


@dataclass
class _Entry:
    """What an entry has to do with the alarms' outputs."""

    called: str
    has_id: bool
    #: Each reference: the path, the name there, the output, and what makes it the same one.
    uses: list[tuple[str, str, str, str]]
    #: What says when its own actions, or the entry itself, switch one; None when they switch none.
    runs: dict | None


def _read(section: str, entry: dict, held: _Closed, manager: Any) -> _Entry | None:
    """An entry that refers to a closed output, None for another one.

    An action is the same reference as long as the whole of it is, on the same
    click; one that only reads, as long as it names the same.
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
    if not any(_reached(held, *one, manager) for one in _references(section, entry)) and not any(
        older(action) for _, action in actions(entry)
    ):
        return None
    # A click's actions written beside ``actions`` are no field of an entry, and are looked at all the same.
    entry = _normal(section, entry) | {name: value for name, value in entry.items() if str(name).startswith("actions_")}
    by_path = dict(actions(entry))

    def use(path: str, name: str) -> str:
        at = _ACTION.match(path)
        if at and not _READS.search(path):
            return _text([at[1], by_path[at[0]]])
        return _text([re.sub(r"\[\d+\]", "", path), name])

    uses = [(path, name, found, use(path, name)) for path, kind, name in _references(section, entry)
            if (found := _reached(held, path, kind, name, manager))]
    runs = None
    if section in _RUN_THEMSELVES and any(not _READS.search(path) for path, *_ in uses):
        # What follows from the terminal on the board is told by that.
        beside = _BESIDE | {"pin", "gpiochip", "line"} if entry.get("boneio_input") else _BESIDE
        runs = {name: value for name, value in entry.items() if name not in beside and not name.startswith("actions")}
    uses += [(path, "", "", _text(action)) for path, action in by_path.items() if older(action)]
    return _Entry(_called(section, entry), bool(entry.get("id")), uses, runs)


def _new_uses(section: str, before: dict, after: dict, held: _Closed, manager: Any) -> list[str]:
    """References to a closed output, or to what switches one, that were not there, and another moment for one that was."""
    entries = [_listed(config.get(section)) for config in (before, after)]
    # Most entries are as they were: those are not read.
    same = Counter(map(_plain, entries[0])) & Counter(map(_plain, entries[1]))
    changed: tuple[list, list] = ([], [])
    for side, listed in enumerate(entries):
        left = same.copy()
        for index, entry in enumerate(listed):
            if left[text := _plain(entry)]:
                left[text] -= 1
            elif isinstance(entry, dict) and (read := _read(section, entry, held, manager)):
                changed[side].append((index, read))
    was = [read for _, read in changed[0]]
    errors = []
    for index, entry in changed[1]:
        old = next((one for one in was if one.called == entry.called), None) or next(
            # Known by its name alone, it may get another: the rest says that it is the same.
            (one for one in was if not (one.has_id or entry.has_id) and one.runs == entry.runs
             and Counter(use[-1] for use in one.uses) == Counter(use[-1] for use in entry.uses)), None)
        if old is not None:
            was.remove(old)
        had = Counter(use[-1] for use in old.uses) if old else Counter()
        kept = None
        for path, name, found, use in entry.uses:
            where = f"{section}[{index}].{path}"
            if had[use]:
                had[use] -= 1
                kept = kept or (None if _READS.search(path) else found)
            elif not name:
                errors.append(f"{where}: an action in an older form; send it as boneio_get_config shows actions, with "
                              "boneio_output or boneio_cover.")
            elif _ALARM_TOPIC.search(found):
                errors.append(f"{where}: '{name}': {ALARM_TOPIC_REFUSAL}.")
            elif _same_name(name) == _same_name(found):
                errors.append(f"{where}: '{name}': {REFUSAL}.")
            else:
                errors.append(f"{where}: '{name}' is, or switches, '{found}': {REFUSAL}.")
        if kept and old is not None and old.runs is not None and entry.runs is not None:
            what = ALARM_TOPIC_REFUSAL if _ALARM_TOPIC.search(kept) else REFUSAL
            errors += [f"{section}[{index}].{name}: it says when this entry switches '{kept}': {what}. Its name, its area "
                       "and its other actions are free, and so is taking that one out."
                       for name in sorted(old.runs.keys() | entry.runs.keys())
                       if _text(old.runs.get(name)) != _text(entry.runs.get(name))]
    return errors


def _plain(entry: Any) -> str:
    return _text(plain_time_periods(entry))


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

    if (held := _closed(config, manager)) is None:
        return []
    mapped = section in ("output", "mcp23017", "event", "binary_sensor")
    before = _with_board(config, section) if mapped else config
    if section == "boneio":
        old, new = config.get("boneio") or {}, data if isinstance(data, dict) else {}
        found = next(iter(held.places.values()), None)
        return [f"boneio.{name}: another board has other terminals, and it is about '{found}': {REFUSAL}."
                for name, read in (("device_type", str), ("version", normalize_version))
                if found and read(old.get(name) or "") != read(new.get(name) or "")]
    if not isinstance(data, list):
        return []
    # As it would be served, as the other sections are: ids filled in, a click's actions in one place.
    after = {**config, **api_shape({section: copy.deepcopy(data)})}
    if mapped:
        after = _with_board(after, section)
    if section in ("output", "remote_outputs"):
        return _changed(section, before, after, held, manager) + _joined(section, before, after, held, manager)
    if section == "remote_devices":
        return _changed(section, before, after, held, manager) + _added_again(before, after, held)
    if section in _EXPANDER_SECTIONS:
        return _changed(section, before, after, held, manager)
    return _new_uses(section, before, after, held, manager)


def names(config: dict, manager: Any) -> frozenset[str]:
    """Every id the outputs the alarms turn on are called by, as :func:`_same_name` writes them."""
    held = _closed(config, manager)
    return frozenset(held.names) if held else frozenset()

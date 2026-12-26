"""What an agent may set in the ``template`` section, and what an entry there needs to run.

The section is one flat list of fields for every platform, and nothing ties a
field to its platform. Thermostats, gates and irrigation are an agent's to
set; an alarm is a person's, with its codes, whatever a change calls it.

The entries of the ``irrigation`` section are checked here as well: they are
the irrigation of a template without its ``platform``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from functools import cache
from pathlib import Path
from typing import Any

from boneio.const import SENSOR, TEXT_SENSOR
from boneio.core.config.secret_masking import SECRET_KEYS
from boneio.core.config.sections import AGENT_ENTRY_PLATFORMS, AGENT_SECRET_KEYS
from boneio.core.utils import strip_accents
from boneio.core.utils.timeperiod import ensure_time_period, read_clock_time

#: Said of every change that touches an alarm, whatever it is: it tells
#: nothing about the alarm.
ALARM_IS_A_PERSONS = (
    "An alarm is set by a person, in the panel only. No key and no proposal adds, changes or removes one, takes its "
    "id, or puts codes, passwords or fields of an alarm into another entry. Nothing was changed."
)

ALARM = "alarm_control_panel"
COMMON_FIELDS = ("id", "name", "platform", "area")
#: The fields of each platform, beside the common ones.
PLATFORM_FIELDS = {
    "thermostat": ("sensor_ids", "sensor_id", "output_id", "mode", "target_temperature", "hysteresis",
                   "min_temperature", "max_temperature"),
    "gate_cover": ("control_mode", "pulse_output", "open_output", "close_output", "stop_output", "pulse_duration",
                   "closed_sensor", "open_sensor", "device_class"),
    "irrigation": ("zones", "water_sources", "schedule", "standby", "valve_open_delay", "valve_overlap", "multiplier",
                   "repeat", "auto_advance", "reverse", "pause_timeout"),
    ALARM: ("codes", "code_arm_required", "allow_frontend_control", "arming_time", "delay_time", "trigger_time",
            "outputs", "zones"),
}
#: The fields of an alarm's zone that a zone of irrigation has not.
ALARM_ZONE_FIELDS = frozenset({"inputs", "arm_modes", "entry_delay"})

#: Keys no change may name, at any depth.
_NEVER = SECRET_KEYS | AGENT_SECRET_KEYS | ALARM_ZONE_FIELDS | frozenset(PLATFORM_FIELDS[ALARM]) - {"outputs", "zones"}
#: Keys an entry has only when it is, or was, an alarm, or holds a secret.
_SECRET = SECRET_KEYS | AGENT_SECRET_KEYS | {"codes"}


def _keys(value: Any) -> Iterator[str]:
    """Every key at any depth, lower case; of a name with dots each part."""
    if isinstance(value, dict):
        for key, inner in value.items():
            yield from re.split(r"[^a-z0-9_]+", str(key).lower())
            yield from _keys(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _keys(inner)


def _folded(name: Any) -> str:
    return re.sub(r"[^a-z]", "", str(name).lower())


def _same_name(name: Any) -> str:
    return strip_accents(str(name)).casefold().strip()


def is_alarm(entry: Any, platforms: frozenset[str]) -> bool:
    """Whether a stored entry is an alarm, or could be one.

    Also one whose platform is none of ``platforms``: what runs under a
    misspelled one goes on as what it was. And one that holds a code.
    """
    return not isinstance(entry, dict) or entry.get("platform") not in platforms or not _SECRET.isdisjoint(_keys(entry))


def alarm_op(section: str, stored: Any, op: Any) -> bool:
    """Whether a change, however it is written, touches an alarm or would make one.

    Decided by the ids, platforms and field names stored and sent, never by a value.
    """
    if not isinstance(op, dict):
        return False
    platforms = AGENT_ENTRY_PLATFORMS[section]
    entries = stored if isinstance(stored, list) else []
    alarms = {str(entry["id"]) for entry in entries
              if isinstance(entry, dict) and entry.get("id") is not None and is_alarm(entry, platforms)}
    others = {str(entry["id"]) for entry in entries
              if isinstance(entry, dict) and entry.get("id") is not None and not is_alarm(entry, platforms)}
    like_alarms = {_same_name(name) for name in alarms}
    named = op.get("id")
    if named is not None and (str(named) in alarms or str(named) not in others and _same_name(named) in like_alarms):
        return True
    added, fields, gone = op.get("add"), op.get("set"), op.get("unset")
    # The platform the entry will have.
    given = next((part["platform"] for part in (added, fields) if isinstance(part, dict) and "platform" in part), None)
    waters = "irrigation" == (given or next(
        (entry.get("platform") for entry in entries if isinstance(entry, dict) and str(entry.get("id")) == str(named)), None))
    for part in (added, fields):
        for value in part if isinstance(part, list) else [part]:
            if not isinstance(value, dict):
                continue
            # Of irrigation it is a mistake, told as one: the outputs of a water source.
            if _folded(value.get("platform")) == _folded(ALARM) or not waters and "outputs" in map(str.lower, map(str, value)):
                return True
    if isinstance(added, dict) and added.get("id") is not None and _same_name(added["id"]) in like_alarms:
        return True
    names = [*_keys(added), *_keys(fields), *_keys(dict.fromkeys(map(str, gone)) if isinstance(gone, list) else None)]
    return not _NEVER.isdisjoint(names)


def platform_error(section: str, op: Any) -> str | None:
    """Why the platform a change gives is none an agent may set; None when it is, or when it gives none it has to."""
    if not isinstance(op, dict):
        return None
    platforms = AGENT_ENTRY_PLATFORMS[section]
    added, fields, gone = op.get("add"), op.get("set"), op.get("unset")
    if isinstance(added, dict) and added:
        good = str(added.get("platform")) in platforms
    elif isinstance(fields, dict) and "platform" in fields:
        good = str(fields["platform"]) in platforms
    else:
        good = not (isinstance(gone, list) and "platform" in gone)
    return None if good else f"'platform' is one of {', '.join(sorted(platforms))}, written exactly so."


# ------------------------------------------------------------ what it needs


def known_sensors(manager: Any) -> list[dict]:
    """The numeric sensors running now, by the id a thermostat or a threshold listens to, and what they read."""
    from boneio.webui.routes.sensors import _power_monitor_entries, _zigbee_sensors

    sensors = manager.sensors
    found = [
        {"id": one.id, "name": one.name, "unit": getattr(one, "unit_of_measurement", None)}
        for one in (*sensors.get_dallas_sensors(), *sensors.get_all_temp_sensors(), *sensors.get_adc_sensors(),
                    *sensors.get_system_sensors(), *sensors.get_sun_sensors())
    ]
    found += _power_monitor_entries(manager)
    for one in sensors.get_virtual_energy_sensors():
        kinds = (("power", "W"), ("energy", "Wh")) if one._sensor_type == "power" else (("flow", "L/h"), ("water", "L"))
        found += [{"id": f"{one.id}_{kind}", "name": f"{one.name} {kind}", "unit": unit} for kind, unit in kinds]
    for device in manager.modbus.get_all_coordinators().values():
        for entities in (*device.get_all_entities(), *device.get_all_additional_entities()) if device else ():
            found += [
                {"id": one.id, "name": f"{device.name} {one.name}", "unit": getattr(one, "unit_of_measurement", None),
                 "device_class": getattr(one, "_device_class", None)}
                for one in entities.values() if one.entity_type in (SENSOR, TEXT_SENSOR)
            ]
    found += [{"id": one["id"], "name": one["name"], "unit": one["unit"]} for one in _zigbee_sensors(manager)]
    return list({one["id"]: {key: one.get(key) for key in ("id", "name", "unit", "device_class")} for one in found}.values())


def _reads_temperature(sensor: dict) -> bool:
    return sensor.get("device_class") == "temperature" or "°" in str(sensor.get("unit") or "")


def temperature_sensors(manager: Any) -> list[dict]:
    """Those of :func:`known_sensors` that read a temperature."""
    return [{"id": one["id"], "name": one["name"]} for one in known_sensors(manager) if _reads_temperature(one)]


def _is_awaited(name: str, config: dict, manager: Any) -> bool:
    """Whether a sensor that does not run could be one of a configured device that was not heard or did not come up."""
    from boneio.webui.routes.config_entries import runtime_id

    def entries(section: str) -> list[dict]:
        return [entry for entry in _listed(config.get(section)) if isinstance(entry, dict)]

    if any(name in (runtime_id(section, entry), str(entry.get("id") or "").replace(" ", ""))
           for section in ("sensor", "adc", "lm75", "mcp9808") for entry in entries(section)):
        return True
    for entry in entries("virtual_energy_sensor"):
        kinds = ("flow", "water") if entry.get("sensor_type") == "water" else ("power", "energy")
        if name in (f"{runtime_id('virtual_energy_sensor', entry)}_{kind}" for kind in kinds):
            return True
    remote = getattr(manager, "remote_devices", None)
    bridges = remote.get_all_available_devices() if remote else {}
    for entry in entries("remote_devices"):
        # A bridge that was heard tells its devices; what is not among them is none.
        if entry.get("protocol") == "zigbee2mqtt" and not getattr(bridges.get(entry.get("id")), "devices", None) and (
            re.fullmatch(rf"{re.escape(str(entry.get('id')))}_0x[0-9a-fA-F]{{16}}_.+", name)
        ):
            return True
    running = manager.modbus.get_all_coordinators()
    return any(name.startswith(known) and len(name) > len(known) and not running.get(known)
               for entry in entries("modbus_devices") if (known := runtime_id("modbus_devices", entry)))


def _alarm_outputs(config: dict) -> tuple[set[str], set[tuple]]:
    """What the configured alarms turn on: the ids of the outputs, and where each is connected.

    The one place that knows. It is asked for thermostats, gates and
    irrigation only: an action, a schedule, a group and the output itself are
    not kept from a key that may save.
    """
    platforms = AGENT_ENTRY_PLATFORMS["template"]
    ids = {_same_name(output["id"]) for entry in _listed(config.get("template"))
           if isinstance(entry, dict) and is_alarm(entry, platforms)
           for output in _listed(entry.get("outputs")) if isinstance(output, dict) and output.get("id")}
    return ids, {place for name in ids for place in _places(name, config)}


def _places(name: str, config: dict) -> set[tuple]:
    """Where the outputs called ``name`` are connected: the terminal, or the output of another device."""
    from boneio.webui.routes.config_entries import runtime_id

    found = set()
    for section, keys in (("output", ("kind", "mcp_id", "pcf_id", "pca_id", "pin")),
                          ("remote_outputs", ("device_id", "output_id"))):
        for entry in _listed(config.get(section)):
            if isinstance(entry, dict) and name in (_same_name(runtime_id(section, entry) or ""), _same_name(entry.get("id"))):
                place = tuple(str(entry.get(key)) for key in keys)
                if set(place) != {"None"}:
                    found.add((section, *place))
    return found


def _is_an_alarms(name: str, config: dict, alarms: tuple[set[str], set[tuple]]) -> bool:
    """Whether an output, or an output in the group of that name, is one an alarm turns on, under whatever id."""
    names = {_same_name(name)}
    for group in _listed(config.get("output_group")):
        if isinstance(group, dict) and _same_name(group.get("id")) in names:
            names |= {_same_name(member) for member in _listed(group.get("outputs"))}
    ids, places = alarms
    return not ids.isdisjoint(names) or any(not places.isdisjoint(_places(one, config)) for one in names)


def _listed(value: Any) -> list:
    return value if isinstance(value, list) else []


def _named(entry: dict, platform: str) -> Iterator[tuple[str, str, Any]]:
    """What an entry names of others: the path, what it is (output, any_output, input, sensor), and the id."""
    if platform == "thermostat":
        yield "output_id", "any_output", entry.get("output_id")
        if entry.get("sensor_ids"):
            for index, sensor in enumerate(_listed(entry["sensor_ids"])):
                yield f"sensor_ids[{index}]", "sensor", sensor
        else:
            yield "sensor_id", "sensor", entry.get("sensor_id")
    elif platform == "gate_cover":
        separate = entry.get("control_mode") == "separate"
        for name in ("open_output", "close_output", "stop_output") if separate else ("pulse_output",):
            yield name, "output", entry.get(name)
        for name in ("closed_sensor", "open_sensor"):
            yield name, "input", entry.get(name)
    else:
        for index, zone in enumerate(_listed(entry.get("zones"))):
            if isinstance(zone, dict):
                yield f"zones[{index}].valve_id", "output", zone.get("valve_id")
        for index, source in enumerate(_listed(entry.get("water_sources"))):
            for number, output in enumerate(_listed(source.get("outputs")) if isinstance(source, dict) else ()):
                yield f"water_sources[{index}].outputs[{number}]", "output", output


def _lacks(entry: dict, platform: str) -> Iterator[tuple[str, str]]:
    """What an entry needs to run and has not: the path, and what is needed there."""
    if platform == "thermostat":
        if not entry.get("sensor_ids") and not entry.get("sensor_id"):
            yield "sensor_ids", "a thermostat needs the ids of one or more temperature sensors"
        if not entry.get("output_id"):
            yield "output_id", "a thermostat needs the output or output group that heats"
    elif platform == "gate_cover":
        mode = entry.get("control_mode", "cycle")
        if mode == "separate":
            if not entry.get("open_output") and not entry.get("close_output"):
                yield "open_output", "a gate with control_mode 'separate' needs 'open_output' or 'close_output', or both"
        elif not entry.get("pulse_output"):
            yield "pulse_output", f"a gate with control_mode '{mode}' needs the output that gives the pulse"
    else:
        if not entry.get("zones"):
            yield "zones", "irrigation needs at least one zone"
        for index, zone in enumerate(_listed(entry.get("zones"))):
            for name in ("id", "valve_id"):
                if isinstance(zone, dict) and not zone.get(name):
                    yield f"zones[{index}].{name}", f"a zone needs {'an id of its own' if name == 'id' else 'its valve, an output'}"
        for index, source in enumerate(_listed(entry.get("water_sources"))):
            for name in ("id", "outputs"):
                if isinstance(source, dict) and not source.get(name):
                    yield f"water_sources[{index}].{name}", (
                        "a water source needs " + ("an id of its own" if name == "id" else "at least one output"))


def _seconds(value: Any) -> float | None:
    """A duration in seconds; None when it does not read, which the model says."""
    try:
        return ensure_time_period(value).total_in_seconds
    except (TypeError, ValueError):
        return None


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _twice(items: list, what: str, path: str) -> Iterator[tuple[str, str]]:
    seen: set[str] = set()
    for index, item in enumerate(items):
        name = str(item.get("id") or "") if isinstance(item, dict) else ""
        if name and name in seen:
            yield f"{path}[{index}].id", f"'{name}' is used twice: each {what} has an id of its own"
        seen.add(name)


def _breaks(entry: dict, platform: str, names: set[str]) -> Iterator[tuple[str, str]]:
    """The rules of a platform that fields a change names break: the path, and what is right there."""
    if platform == "thermostat":
        low, high = entry.get("min_temperature", 5.0), entry.get("max_temperature", 35.0)
        if names & {"min_temperature", "max_temperature"} and _is_number(low) and _is_number(high) and low >= high:
            yield "min_temperature", f"it is {low}, and has to be below max_temperature ({high})"
        if "hysteresis" in names and _is_number(entry.get("hysteresis")) and entry["hysteresis"] < 0:
            yield "hysteresis", "0 or more, in degrees, such as 0.5"
    elif platform == "gate_cover":
        if "pulse_duration" in names and _seconds(entry.get("pulse_duration")) == 0:
            yield "pulse_duration", 'a pulse of no length moves no gate: give one such as "500ms"'
        if entry.get("control_mode") == "separate" and names & {"control_mode", "open_output", "close_output"} and (
            entry.get("open_output") and entry.get("open_output") == entry.get("close_output")
        ):
            yield "close_output", ("it is open_output too, and one output cannot both open and close: a gate moved by "
                                   "one relay has control_mode 'cycle' and pulse_output")
    else:
        if "outputs" in names:
            yield "outputs", ('irrigation has no outputs of its own; a pump or master valve is '
                              '\'water_sources\': [{"id": …, "outputs": […]}]')
        if "zones" in names:
            zones = _listed(entry.get("zones"))
            yield from _twice(zones, "zone", "zones")
            for index, zone in enumerate(zones):
                time = zone.get("run_duration") if isinstance(zone, dict) else None
                if time is not None and (_is_number(time) or re.fullmatch(r"[\d.\s]+", str(time))
                                         or (seconds := _seconds(time)) is not None and seconds < 1):
                    yield f"zones[{index}].run_duration", f'{time!r} is no time to water: give it with its unit, such as "10min"'
        if "water_sources" in names:
            yield from _twice(_listed(entry.get("water_sources")), "water source", "water_sources")
        if "schedule" in names:
            for index, run in enumerate(_listed(entry.get("schedule"))):
                time = run.get("time") if isinstance(run, dict) else None
                if time is not None and read_clock_time(time) is None:
                    yield f"schedule[{index}].time", f'{time!r} is no time of day: give hours and minutes, such as "18:00"'
        if names & {"valve_open_delay", "valve_overlap"} and _seconds(entry.get("valve_open_delay")) and (
            _seconds(entry.get("valve_overlap"))
        ):
            yield "valve_overlap", "it and valve_open_delay exclude each other: unset one"


def _short_runs(entry: dict, names: set[str]) -> Iterator[tuple[str, str]]:
    """Zones that water for another time than the change says, or says none."""
    for index, zone in enumerate(_listed(entry.get("zones")) if "zones" in names else ()):
        if not isinstance(zone, dict):
            continue
        seconds = _seconds(zone.get("run_duration"))
        if zone.get("run_duration") is None:
            yield f"zones[{index}].run_duration", "none is given: the zone runs for 1min"
        elif seconds is not None and 1 <= seconds < 60:
            yield f"zones[{index}].run_duration", "the zone runs for 1min, the shortest run there is"


def entry_errors(
    section: str, entry: dict, old: dict | None, names: Iterable[str], manager: Any, config: dict
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Why a changed or new entry would not run or not as meant, each as (path, what is wrong).

    What its manager would refuse at the reload, the rules nothing else
    checks, and an output that belongs to an alarm. An output, sensor or input
    is let through where the stored entry named it already, as in the targets
    of actions, and so is a rule broken in a field the change does not name.

    Args:
        entry: The entry as it will be; its fields read.
        old: The entry as stored, None for a new one.
        names: The fields the change names.
        manager: The running manager.
        config: The whole configuration with the change made.

    Returns:
        What refuses the change, and what it is only told of.
    """
    platform = entry.get("platform") if section == "template" else "irrigation"
    if platform not in PLATFORM_FIELDS or platform == ALARM:
        return [], []
    names = set(names)
    errors = [*_lacks(entry, platform), *_breaks(entry, platform, names)]
    warnings: list[tuple[str, str]] = []
    if platform == "thermostat" and "sensor_id" in names and "sensor_ids" not in names and entry.get("sensor_ids") and (
        entry.get("sensor_id") not in _listed(entry["sensor_ids"])
    ):
        errors.append(("sensor_id", "the entry has 'sensor_ids', which is what counts: set 'sensor_ids' instead"))
    was = {(kind, str(name)) for _, kind, name in _named(old or {}, platform)}
    outputs, alarms = manager.outputs, _alarm_outputs(config)
    sensors: dict[str, dict] | None = None
    for path, kind, name in _named(entry, platform):
        if not name or (kind, str(name)) in was:
            continue
        name = str(name)
        if kind == "sensor":
            if sensors is None:
                sensors = {one["id"]: one for one in known_sensors(manager)}
            if (sensor := sensors.get(name)) is None:
                if _is_awaited(name, config, manager):
                    warnings.append((path, f"the sensor '{name}' is not running yet: its device was not heard or did not "
                                           "come up, and the thermostat waits for it"))
                    continue
                there = ", ".join(f"{one['id']} ({one['name']})" for one in temperature_sensors(manager)[:40])
                errors.append((path, f"no sensor '{name}'; the temperature sensors running now: {there or 'none'}. One "
                                     "that is not there is added in its own section first"))
            elif (sensor.get("unit") or sensor.get("device_class")) and not _reads_temperature(sensor):
                what = f"in {sensor['unit']}" if sensor.get("unit") else f"a {sensor['device_class']}"
                warnings.append((path, f"'{name}' ({sensor['name']}) reads {what}, not a temperature"))
        elif kind == "input":
            if name not in manager.inputs.get_all_inputs():
                errors.append((path, f"no input '{name}'; boneio_list_inputs lists them"))
        elif _is_an_alarms(name, config, alarms):
            errors.append((path, f"'{name}': an alarm uses it, or an output in this group, and no thermostat, gate or "
                                 "irrigation may turn it off: choose another output"))
        elif outputs.get_output(name) is None:
            group = outputs.get_output_group(name) is not None
            if kind == "output" and group:
                errors.append((path, f"'{name}' is an output group; here it has to be one output"))
            elif not group:
                what = "output or output group" if kind == "any_output" else "output"
                errors.append((path, f"no {what} '{name}'; boneio_list_outputs lists them, and one on another device "
                                     "needs a remote_outputs entry first"))
    if platform == "irrigation":
        warnings += _short_runs(entry, names)
    return errors, warnings


# ---------------------------------------------------------- what an agent reads

_NOTES = {
    "thermostat": "Turns output_id on below target_temperature and off above it, by hysteresis. With several sensor_ids "
                  "the average counts. Someone changes target and mode later in Home Assistant without this entry.",
    "gate_cover": "control_mode cycle (default) and open_only need pulse_output; separate needs open_output or "
                  "close_output, or both, and may have stop_output. closed_sensor and open_sensor are inputs.",
    "irrigation": "Opens the valves of its zones in turn, each for run_duration (1min at least). water_sources are pumps "
                  "or master valves. valve_open_delay and valve_overlap exclude each other. schedule starts a cycle.",
}
_REQUIRED = {
    "thermostat": ["id", "platform", "sensor_ids", "output_id"],
    "gate_cover": ["id", "platform"],
    "irrigation": ["id", "platform", "zones"],
}
_EXAMPLES = {
    "thermostat": {"id": "bath_heating", "name": "Bathroom", "platform": "thermostat", "area": "bath",
                   "sensor_ids": ["bath_temp"], "output_id": "bath_floor", "target_temperature": 22, "hysteresis": 0.3},
    "gate_cover": {"id": "gate", "name": "Gate", "platform": "gate_cover", "control_mode": "cycle",
                   "pulse_output": "gate_relay", "pulse_duration": "500ms", "closed_sensor": "gate_closed"},
    "irrigation": {"id": "garden", "name": "Garden", "platform": "irrigation",
                   "zones": [{"id": "lawn", "name": "Lawn", "valve_id": "valve_1", "run_duration": "10min"}],
                   "water_sources": [{"id": "pump", "outputs": ["pump_relay"]}],
                   "schedule": [{"time": "06:00", "days": "daily"}]},
}
_OWN_ID = "An id of its own, by which Home Assistant knows it; it cannot be changed later."


@cache
def _platforms() -> dict[str, dict]:
    """Each platform's fields, out of the published flat schema."""

    def told(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: told(inner) for key, inner in value.items() if key not in ("title", "examples", "markdownDescription")}
        if isinstance(value, list):
            return [told(inner) for inner in value]
        return re.sub(r" \((?:thermostat|gate_cover|irrigation) only\)", "", value) if isinstance(value, str) else value

    path = Path(__file__).parent / "schema" / "template.schema.json"
    fields = told(json.loads(path.read_text(encoding="utf-8"))["properties"]["template"]["items"]["properties"])
    fields["id"] = {"type": "string", "description": _OWN_ID}
    zone = fields["zones"]["items"]
    zone["properties"] = {name: about for name, about in zone["properties"].items() if name not in ALARM_ZONE_FIELDS}
    zone["required"] = ["id", "valve_id", "run_duration"]
    fields["water_sources"]["items"]["required"] = ["id", "outputs"]
    for part in (zone, fields["water_sources"]["items"]):
        part["properties"]["id"] = {"type": "string", "description": "An id of its own in this entry."}
    fields["zones"]["description"] = "The zones, watered in this order."
    fields["area"] = {"type": "string", "description": "The id of an entry in the areas section."}
    fields["sensor_id"] = {"type": "string", "description": "The older form for one sensor; use sensor_ids."}
    return {
        platform: {
            "note": _NOTES[platform],
            "required": _REQUIRED[platform],
            "properties": {name: fields[name] for name in (*COMMON_FIELDS, *PLATFORM_FIELDS[platform])}
            | {"platform": {"const": platform}},
            "example": _EXAMPLES[platform],
        }
        for platform in sorted(AGENT_ENTRY_PLATFORMS["template"])
    }


def described(manager: Any) -> dict:
    """What an agent needs to set an entry right: the fields by platform, an example, and the sensors there are."""
    return {
        "section": "template",
        "note": "A list; each entry has the fields of its platform only. Change it by 'changes', never as a whole. An "
                "entry of the platform alarm_control_panel is set by a person in the panel only.",
        "platforms": _platforms(),
        "temperature_sensors": temperature_sensors(manager),
    }

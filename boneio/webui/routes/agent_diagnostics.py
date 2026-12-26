"""What is wrong with the controller, for an API key's agent helping a person with it.

Read by a language model on behalf of somebody who says that something does
not work: the problems first, each with what to do about it, and the rest in
one word. Two rules hold for both answers:

- Nothing comes from the text of an exception or of the log, which may quote
  a secret; a reason is told as :class:`~boneio.exceptions.Reason` words it for
  readers.
- Every source is in memory already. Nothing is asked of a bus, a device or
  another program, and nothing is loaded for the question.
"""

from __future__ import annotations

import logging
import re
import shutil
import time
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Query

from boneio.core.config.sections import entry_sections
from boneio.core.manager.overheat_monitor import HOT_CELSIUS
from boneio.core.manager.supply_monitor import LOW_VOLTS
from boneio.core.utils.problem_log import PROBLEMS, at
from boneio.exceptions import Reason
from boneio.version import __version__
from boneio.webui.routes import config_core

_LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix="/api/agent", tags=["agent"])

HOURS, MAX_HOURS = 24, 168
LINES, MAX_LINES = 30, 100

NOT_USED = "not used"
STARTING = "starting"
#: Below this the root filesystem is about to stop saves and updates.
LOW_DISK_BYTES = 200 * 1024 * 1024

#: The problems of one part of the controller, or one word for how it is.
Found = list[dict[str, str]] | str


#: An id longer than any that is meant to be read.
_LONG = re.compile(r"[^\s'\";,]{65,}")


def _short(name: str) -> str:
    return name if len(name) <= 64 else name[:63] + "…"


def _problem(what: str, do: str, since: str | None = None) -> dict[str, str]:
    what = _LONG.sub(lambda word: _short(word[0]), " ".join(what.split()))
    return {"what": what, **({"since": since} if since else {}), "do": do}


def _names(names: Iterable[str], most: int = 8) -> str:
    return _listed([f"'{_short(str(name))}'" for name in names], most)


def _listed(known: list[str], most: int = 8, between: str = ", ") -> str:
    more = f" and {len(known) - most} more" if len(known) > most else ""
    return between.join(known[:most]) + more


def _for(seconds: float) -> str:
    minutes = int(seconds // 60)
    days, hours, minutes = minutes // 1440, minutes // 60 % 24, minutes % 60
    return f"{days} d {hours} h" if days else f"{hours} h {minutes} min" if hours else f"{minutes} min"


def _dead_outputs(manager: Any) -> list[str]:
    """The outputs that do not work for want of their expander."""
    return [error.get("name") or error.get("id") for error in manager._hardware_errors if error.get("type") == "output"]


def _hardware(manager: Any) -> Found:
    found, expanders = [], []
    for error in manager._hardware_errors:
        kind, name = error.get("type"), error.get("name") or error.get("id")
        address = error.get("address")
        where = f" at address 0x{address:02X}" if isinstance(address, int) else ""
        why = f": {error['error'].told()}" if isinstance(error.get("error"), Reason) else ""
        if kind == "expander":
            expanders.append(f"'{error.get('id')}'{where}")
        elif kind == "display":
            found.append(_problem("the display did not start", "The person restarts the controller; if it has no "
                                  "display, turn it off in the oled section."))
        elif kind == "sensor":
            found.append(_problem(
                f"{error.get('sensor_type', kind)} sensor '{name}'{where} does not work{why}",
                "Check its section (lm75, mcp9808, ina219, ina226) and wiring; it is set up again at a restart.",
            ))
    dead = _dead_outputs(manager)
    if expanders:
        without = f"; without it these outputs do not work: {_names(dead)}" if dead else ""
        found.insert(0, _problem(
            f"output expander {', '.join(expanders)} did not answer at the start{without}",
            "The person switches the controller off and on. If it is still so and the expander is the controller's "
            "own, it is a fault for boneIO support; one that was added: check its wiring and address.",
        ))
    elif dead:
        found.append(_problem(f"outputs without their expander do not work: {_names(dead)}",
                              "Correct kind and the expander's id in the output section, or restart the controller if "
                              "the expander was only added now."))
    return found


def _supply(manager: Any) -> Found:
    monitor = manager.supply_monitor
    if not monitor.attached:
        return NOT_USED
    if monitor.value is None:
        return "unknown"
    if not monitor.raised:
        return []
    return [_problem(
        f"the supply is {monitor.value:.1f} V, below {LOW_VOLTS:.0f} V: relays may click without switching",
        "The person checks the power supply: the controller needs 24 V.", at(monitor.raised_since),
    )]


def _temperature(manager: Any) -> Found:
    monitor = manager.overheat_monitor
    if not monitor.attached:
        return NOT_USED
    if monitor.value is None:
        return "unknown"
    if not monitor.raised:
        return []
    return [_problem(
        f"the controller is overheating for over an hour: {monitor.value:.1f} °C, the limit is {HOT_CELSIUS:.0f} °C",
        "The person gives the cabinet air, keeps the controller away from what gets hot and checks what it feeds; the "
        "alarm ends by itself once it has cooled down.", at(monitor.raised_since),
    )]


def _inputs(manager: Any) -> Found:
    silent = manager.inputs.silent()
    if not silent:
        return [] if manager.inputs.get_all_inputs() else NOT_USED
    return [_problem(
        f"presses are not read on inputs {_names(silent)}",
        "The person restarts the controller. If it is still so: compare the entries (event, binary_sensor) with the "
        "terminals.",
    )]


def _clock(manager: Any) -> Found:
    if manager.sun.clock_ready():
        return []
    return [_problem("the clock is not set: schedules and time conditions wait for it",
                     "The controller gets the time over the network (NTP): check that it has internet access. "
                     "In the panel: Settings > Device > Time zone.")]


def _configuration(manager: Any) -> Found:
    dead = manager.outputs.dead_ids()
    follows: list[str] = []
    # One broken file is the reason of every section that was to be reloaded.
    sections: dict[str, list[str]] = {}
    for section, whys in manager.faults.items():
        faults = []
        for why in whys:
            only_follows = why.lacks is not None and all(output.lower() in dead for output in why.lacks)
            (follows if only_follows else faults).append(why.told())
        if faults:
            sections.setdefault("; ".join(faults), []).append(entry_sections(section))
    found = [
        _problem(
            told,
            f"Correct the entry named, in section {', '.join(names)}, and save it again; where your key may not "
            "save, the person does it in the panel (a file that does not load: Settings > Advanced > YAML editor). "
            "The log has every reason in full: Diagnostics > Device log.",
        )
        for told, names in sections.items()
    ]
    if follows:
        found.insert(0, _problem(
            f"only for want of the outputs or covers that do not work: {_listed(follows, between='; ')}",
            "Change nothing in these entries. Put right what they need, told beside this: after an expander and its "
            "outputs restart the controller; after a cover's own entry save these again.",
        ))
    return found


def _restart(manager: Any) -> Found:
    waiting = dict.fromkeys(sorted(manager.config_helper.restart_required_sections))
    told = [f"{part.told()} (section {entry_sections(section)})"
            for section, why in manager.failed_reloads.items() if section not in waiting
            for part in why.parts if part.restart]
    if waiting:
        told.insert(0, f"saved changes in {', '.join(waiting)} run only after a restart")
    if not told:
        return []
    return [_problem("; ".join(told), "The person restarts it in the panel: Settings > Maintenance > Restart and "
                                      "shutdown. Nothing else needs to be changed.")]


def _mqtt(manager: Any) -> Found:
    # By what only this bus has: importing its class would load a client nobody uses.
    mqtt = next((bus for bus in manager.message_bus.buses if hasattr(bus, "tls_error")), None)
    if mqtt is None:
        return NOT_USED
    if mqtt.state:
        return []
    if mqtt.tls_error:
        return [_problem("MQTT is not connected: TLS is on and its certificates cannot be used",
                         "In the panel: Settings > Connections > MQTT shows why.")]
    return [_problem("MQTT is not connected: the broker does not answer or refuses the login",
                     "Check that the broker runs, and host, port, user and password. In the panel: Settings > "
                     "Connections > MQTT.")]


def _can(manager: Any) -> Found:
    if manager.canopen is None:
        return NOT_USED
    trouble = manager.canopen.trouble
    return [] if trouble is None else [_problem(
        f"CAN: {trouble}", "Check the wiring, the termination at both ends, and that every controller has the same "
        "bitrate and its own node_id (section can). In the panel: Diagnostics > CAN network.")]


def _modbus(manager: Any) -> Found:
    devices = list(manager.modbus.get_all_coordinators().values())
    if not devices:
        # Why none was started is told with the configuration.
        return "problem" if "modbus_devices" in manager.failed_reloads else NOT_USED
    if any(device._modbus.is_suspended for device in devices):
        return [_problem("Modbus is paused: somebody uses the Modbus tools of the panel",
                         "It goes on when they are closed, by itself after a few minutes.")]
    found = [
        _problem(
            f"Modbus device '{_short(device.name)}' (id '{device.id}') does not answer, or not all of it",
            "Check that it has power, the A and B wires, and address, bus and model in modbus_devices.",
            at(device.failing_since) if device.failing_since is not None else None,
        )
        for device in devices if device.failing and device.polling_enabled
    ]
    if off := [device.name for device in devices if not device.polling_enabled]:
        found.append(_problem(f"Modbus devices {_names(off)} are not read: polling is turned off",
                              "The person turns it on in the panel, under Modbus."))
    return found


#: What to do about a controller used over its native API, by its link; the rest is as for any device.
_LINKS = {
    "not_paired": "is not paired",
    "pair_again": "does not accept the key any more and has to be paired again",
    "certificate_changed": "has another certificate than when it was paired and has to be paired again",
    "api_off": "has its native API turned off",
    "full": "has no room for another client",
    "version": "has a version of the native API that does not fit; update both controllers",
}


def _remote_devices(manager: Any) -> Found:
    remote = manager.remote_devices
    devices = list(remote.get_all_devices().values())
    if not remote._initialized:
        return STARTING
    if not devices:
        return NOT_USED
    found, offline, lost = [], [], []
    for device in devices:
        if device.reachable:
            lost += device.lost() if hasattr(device, "lost") else []
        elif device.reachable is not None:
            trouble = _LINKS.get(getattr(device, "link", None))
            if trouble is None:
                offline.append(f"'{_short(device.name)}'" + (f" (since {at(device.lost_at)})" if device.lost_at else ""))
            else:
                found.append(_problem(f"the controller '{_short(device.name)}' {trouble}",
                                      "In the panel: Settings > Connections > Remote Devices.",
                                      device.since.astimezone().strftime("%Y-%m-%d %H:%M:%S")))
    if offline:
        found.append(_problem(f"remote devices cannot be reached, their outputs and inputs do nothing: {_listed(offline)}",
                              "Check that each has power and is on the network (or on the CAN bus), and its address in "
                              "remote_devices."))
    if lost:
        found.append(_problem(f"Zigbee devices {_names(lost)} cannot be reached",
                              "Check the power or the battery, and the distance to the next Zigbee device."))
    return found


def _disk(manager: Any) -> Found:
    free = shutil.disk_usage("/").free
    if free >= LOW_DISK_BYTES:
        return []
    return [_problem(f"the disk is nearly full: {free >> 20} MB free; saves and updates may fail",
                     "In the panel: Diagnostics > Disk shows what fills it and can clean up.")]


#: In the order the problems are told: what stops the most comes first.
PARTS: dict[str, Callable[[Any], Found]] = {
    "supply": _supply,
    "temperature": _temperature,
    "hardware": _hardware,
    "inputs": _inputs,
    "configuration": _configuration,
    "restart": _restart,
    "remote_devices": _remote_devices,
    "modbus": _modbus,
    "can": _can,
    "mqtt": _mqtt,
    "clock": _clock,
    "disk": _disk,
}
#: Not connected is no problem of these while the controller starts.
_CONNECTED_LATE = frozenset({"remote_devices", "can", "mqtt"})


@router.get("/diagnostics")
async def diagnostics() -> dict:
    """What does not work now, with what to do about it."""
    manager = config_core._get_app_state().manager
    problems: list[dict[str, str]] = []
    parts: dict[str, str] = {}
    if not manager._startup_complete:
        problems.append(_problem("the controller is still starting; not everything is connected yet",
                                 "Ask again in a minute."))
    for name, look in PARTS.items():
        try:
            found = look(manager)
            if found and not isinstance(found, str) and name in _CONNECTED_LATE and not manager._startup_complete:
                found = STARTING
        except Exception:  # noqa: BLE001 - the other parts are told all the same
            _LOGGER.debug("Could not tell how %s is", name, exc_info=True)
            found = "unknown"
        if isinstance(found, str):
            parts[name] = found
        else:
            parts[name] = "problem" if found else "ok"
            problems += found
    return {
        "problems": problems,
        "parts": parts,
        "version": __version__,
        "running_for": _for(time.monotonic() - PROBLEMS.started),
        "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


@router.get("/problems")
async def problems(
    hours: int = Query(HOURS, ge=1, le=MAX_HOURS), limit: int = Query(LINES, ge=1, le=MAX_LINES)
) -> dict:
    """The warnings and errors logged of late, without the values in them."""
    lines, left_out = PROBLEMS.recent(hours * 3600, limit)
    quiet = any(logging.getLogger(name).getEffectiveLevel() > logging.WARNING for name in (None, "boneio"))
    return {
        "lines": lines,
        **({"older_not_shown": left_out} if left_out else {}),
        "kept_since": at(PROBLEMS.started),
        "note": "Kept since the application started. '…' is a value left out; the whole text is in the panel: Diagnostics > Device log."
                + (" Warnings are turned off in the logger section, so some may be missing." if quiet else ""),
    }

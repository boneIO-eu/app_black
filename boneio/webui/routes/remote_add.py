"""Adding a device the controller found, without typing it in.

``remote_devices`` holds passwords, so an API key may not write the section.
This route builds the one new entry itself, from what discovery reports, and
takes no secret: a boneIO controller announced over MQTT, a WLED device, an
ESPHome device that answers without credentials (one that wants its key gets a
panel link instead, where a person pastes it), or an Edge Input 4 module
or a slave Black the CAN master found (with their inputs in remote_inputs), or a
Zigbee2MQTT bridge that announced itself on the broker. A boneIO controller over
its native API is never added here: a person pairs with it in the panel, by a
code, and the answer is a link there. A Ropam alarm panel,
which announces nothing, is added from the Home Assistant file its own program
writes, with the lines chosen from it in remote_inputs. Only the new entries
are written, at the end of their sections in the file: entries already there
keep every line as it is, ``!secret`` references included. A key that may
only propose files the sections, as the panel is shown them, for an
administrator to approve.
"""

from __future__ import annotations

import asyncio
import copy
import functools
import re
import unicodedata
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from boneio.core.auth.api_keys import KeyScope
from boneio.core.config import yaml_patch
from boneio.core.config.models.remote_devices import (
    EspCover,
    EspLight,
    EspSwitch,
    serial_key,
    zigbee2mqtt_topic_errors,
)
from boneio.core.config.write_lock import CONFIG_WRITE_LOCK
from boneio.core.config.yaml_util import load_yaml_file, validate_section
from boneio.core.remote import ropam_import
from boneio.webui import security_events
from boneio.webui.routes import config_backups, config_core
from boneio.webui.routes import proposals as proposal_routes

router = APIRouter(prefix="/api/remote-devices", tags=["remote_devices"])

SECTION = "remote_devices"
INPUTS_SECTION = "remote_inputs"
OUTPUTS_SECTION = "remote_outputs"


class NewDevice(BaseModel):
    kind: Literal["boneio", "esphome", "wled", "edge_input4", "can_black", "zigbee2mqtt", "boneio_api"]
    #: An Edge Input 4 or a slave Black on CAN: its serial, as the CAN panel lists it. Another controller over its
    #: native API: its serial, as discovery lists it, or its host.
    serial: str | None = None
    #: A boneIO controller: its id, as discovery lists it.
    device_id: str | None = None
    #: An ESPHome or WLED device: where it answers.
    host: str | None = None
    port: int | None = None
    #: A Zigbee2MQTT bridge: its base topic, as discovery lists it.
    base_topic: str | None = None
    name: str | None = None
    rationale: str = ""


def _slug(text: str) -> str:
    """Lowercase letters, digits and underscores; accented letters keep their base letter."""
    # NFKD splits ż into z and a mark; ł has no decomposition, so it is mapped by hand.
    text = unicodedata.normalize("NFKD", text.replace("ł", "l").replace("Ł", "L"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9_]+", "_", text.lower()).strip("_") or "device"


def _only(model, entities: list) -> list[dict]:
    """Discovery reports more than the config holds; keep the schema's fields."""
    fields = set(model.model_fields)
    return [{k: v for k, v in e.items() if k in fields} for e in entities if isinstance(e, dict)]


async def _esphome_name(host: str) -> str:
    """What the device calls itself on mDNS; its address when it cannot be found."""
    from boneio.webui.routes import remote_devices

    try:
        scanned = (await remote_devices.scan_esphome_network(timeout=3.0)).get("devices", [])
    except HTTPException:
        scanned = []
    match = next((d for d in scanned if host in (d.get("ip"), d.get("host"))), None)
    if match and match.get("name"):
        return match["name"]
    return host.split(".")[0] if not host.replace(".", "").isdigit() else "esphome_" + host.replace(".", "_")


def _key_link(host: str, port: int, name: str, kind: str = "esphome") -> str:
    """The panel page that opens this device, ready for its key or pairing code."""
    query = urlencode({"add": kind, "host": host, "port": port, "name": name})
    base = config_core._get_app_state().manager.config_helper.configuration_url
    return f"{base or ''}/settings/remote_devices?{query}"


async def _pair_in_the_panel(body: NewDevice, current: list) -> HTTPException:
    """Why another controller over its native API is not added here, with the page where a person pairs with it."""
    from boneio.webui.routes import remote_pair

    host, port, name = body.host, body.port or 8443, body.name or ""
    addresses = [(block.get("host"), block.get("port") or 8443) for d in current if (block := d.get("boneio_api"))]
    if (host, port) in addresses or (body.serial and remote_pair.neighbour_entry(current, body.serial)):
        return HTTPException(status_code=409, detail="That controller is already configured over its native API.")
    if host:
        try:
            host = remote_pair.checked_host(host)
        except remote_pair.Refused as err:
            return HTTPException(status_code=422, detail=err.body["detail"])
    elif body.serial:
        found = next((row for row in (await remote_pair.scan_boneio())["devices"]
                      if serial_key(row["serial"]) == serial_key(body.serial)), None)
        if found is None:
            return HTTPException(
                status_code=404, detail="No boneIO Black with that serial announces itself on the network; give its host.")
        host, port, name = found["host"], found["port"], name or found["name"]
    else:
        return HTTPException(status_code=422, detail="Give the controller's serial or host, as discovery listed it.")
    return HTTPException(
        status_code=422,
        detail="Only a person pairs with another boneIO Black. Give them this link: it opens the pairing, filled in, in the "
        "panel, where they type the code that the other controller's panel shows under Settings > Access > API access - the code "
        f"never passes through here. {_key_link(host, port, name, 'boneio_api')}",
    )


def _edge_input4_entry(body: NewDevice) -> dict:
    serial = (body.serial or "").lower()
    canopen = getattr(config_core._get_app_state().manager, "canopen", None)
    found = canopen is not None and any(
        node.kind == "edge_input4" and node.serial == serial for node in canopen.nodes.values()
    )
    if not found:
        raise HTTPException(status_code=404, detail="No CAN input controller with that serial is on the CAN bus.")
    return {
        "id": f"ein4_{serial}",
        "name": body.name or f"CAN input controller {serial}",
        "protocol": "can",
        "device_type": "edge_input4",
        "can": {"serial": serial},
    }


def _edge_input4_inputs(device: dict) -> list[dict]:
    """The module's four inputs, as click events shown in Home Assistant."""
    return [
        {
            "id": f"{device['id']}_{n}",
            "name": f"{device['name']} IN{n}",
            "remote_source": "can",
            "device_id": device["id"],
            "input_id": str(n),
            "mode": "event",
            "show_in_ha": True,
        }
        for n in range(1, 5)
    ]


def _can_black(body: NewDevice):
    """The slave Black on the bus with this serial."""
    serial = (body.serial or "").lower()
    canopen = getattr(config_core._get_app_state().manager, "canopen", None)
    node = next(
        (n for n in (canopen.nodes.values() if canopen is not None else []) if n.kind == "black" and n.serial == serial),
        None,
    )
    if node is None:
        raise HTTPException(status_code=404, detail="No boneIO Black with that serial is on the CAN bus.")
    return node


def _can_black_entry(body: NewDevice) -> dict:
    node = _can_black(body)
    return {
        "id": f"black_{node.serial}",
        "name": body.name or f"boneIO Black {node.serial}",
        "protocol": "can",
        "device_type": "boneio_black",
        "can": {"serial": node.serial},
    }


def _can_black_inputs(body: NewDevice, device: dict) -> list[dict]:
    """The slave's inputs as it describes them: its names and modes.

    Shown in Home Assistant only for a slave without its own network - one
    with it shows them itself. Triple clicks as the slave sends them: it
    sends one only when its own input has them on.
    """
    description = _can_black(body).description
    if description is None:
        return []  # a Black from before it described itself: inputs by hand
    return [
        {
            "id": _slug(f"{device['id']}_{i.id}"),
            "name": i.name,
            "remote_source": "can",
            "device_id": device["id"],
            "input_id": str(i.number),
            "mode": i.mode,
            "show_in_ha": not description.own_network,
            **({"device_class": i.device_class} if i.device_class else {}),
            **({"enable_triple_click": True} if i.mode == "event" else {}),
        }
        for i in description.inputs
    ]


def _zigbee2mqtt_entry(body: NewDevice) -> dict:
    """Only a bridge seen on the broker: the entry subscribes ``<base_topic>/#``."""
    base = body.base_topic or "zigbee2mqtt"
    remote = getattr(config_core._get_app_state().manager, "remote_devices", None)
    if not remote or not remote.zigbee2mqtt_bridge_seen(base):
        raise HTTPException(
            status_code=404, detail=f"No Zigbee2MQTT bridge has announced itself on {base}/bridge/state."
        )
    return {
        "id": _slug(body.name or base),
        "name": body.name or ("Zigbee2MQTT" if base == "zigbee2mqtt" else f"Zigbee2MQTT {base}"),
        "protocol": "zigbee2mqtt",
        "device_type": "zigbee2mqtt",
        "zigbee2mqtt": {"base_topic": base},
    }


async def _entry(body: NewDevice) -> dict:
    if body.kind == "zigbee2mqtt":
        return _zigbee2mqtt_entry(body)
    if body.kind == "edge_input4":
        return _edge_input4_entry(body)
    if body.kind == "can_black":
        return _can_black_entry(body)
    if body.kind == "boneio":
        remote = getattr(config_core._get_app_state().manager, "remote_devices", None)
        device = remote.get_autodiscovered_device(body.device_id) if remote and body.device_id else None
        if device is None:
            raise HTTPException(status_code=404, detail="No boneIO controller with that id was discovered.")
        found = device.to_dict()
        lists = found.get("mqtt") or {}
        return {
            "id": found["id"],
            "name": body.name or found.get("name") or found["id"],
            "protocol": "mqtt",
            "device_type": "boneio_black",
            "mqtt": {
                # As discovery reported them: an output's type and a cover's
                # kind and tilt decide what the panel offers for them.
                "outputs": lists.get("outputs") or [],
                "covers": lists.get("covers") or [],
            },
        }

    if not body.host:
        raise HTTPException(status_code=422, detail="Give the device's host, as discovery listed it.")
    from boneio.webui.routes import remote_devices

    if body.kind == "wled":
        port = body.port or 80
        info = await remote_devices.discover_wled(remote_devices.WLEDDiscoverRequest(host=body.host, port=port))
        return {
            "id": _slug(body.name or info.get("name") or body.host),
            "name": body.name or info.get("name") or body.host,
            "protocol": "wled",
            "device_type": "wled",
            "wled": {"host": body.host, "port": port},
        }

    port = body.port or 6053
    try:
        found = await remote_devices.discover_esphome(
            remote_devices.ESPHomeDiscoverRequest(host=body.host, port=port)
        )
    except HTTPException as err:
        if err.status_code == 502:
            name = body.name or await _esphome_name(body.host)
            raise HTTPException(
                status_code=422,
                detail="The ESPHome device did not answer without credentials; a stock ESPHome "
                "device encrypts its API. Give the person this link: it opens the device, filled "
                "in, in the panel, where they paste its API encryption key and save - the key "
                f"never passes through here. {_key_link(body.host, port, name)}",
            ) from err
        raise
    name = body.name or await _esphome_name(body.host)
    return {
        "id": _slug(name),
        "name": name,
        "protocol": "esphome_api",
        "device_type": "esphome",
        "esphome_api": {
            "host": body.host,
            "port": port,
            "switches": _only(EspSwitch, found.get("switches") or []),
            "lights": _only(EspLight, found.get("lights") or []),
            "covers": _only(EspCover, found.get("covers") or []),
        },
    }


@router.post("/add-discovered")
async def add_discovered_device(body: NewDevice, request: Request):
    """Add one discovered device to remote_devices; propose it, for a propose key."""
    # The section as the panel is shown it, for the checks and a proposal; never written.
    current = copy.deepcopy(await proposal_routes._current(SECTION) or [])
    if body.kind == "boneio_api":
        raise await _pair_in_the_panel(body, current)
    entry = await _entry(body)
    if any(d.get("id") == entry["id"] for d in current):
        raise HTTPException(status_code=409, detail=f"A remote device with id '{entry['id']}' is already configured.")
    host = (entry.get("wled") or entry.get("esphome_api") or {}).get("host")
    if host and any(host == (d.get("wled") or d.get("esphome_api") or {}).get("host") for d in current):
        raise HTTPException(status_code=409, detail=f"A remote device at {host} is already configured.")
    serial = (entry.get("can") or {}).get("serial")
    if serial and any(serial == str((d.get("can") or {}).get("serial", "")).lower() for d in current):
        raise HTTPException(status_code=409, detail=f"The CAN device {serial} is already configured.")
    base = (entry.get("zigbee2mqtt") or {}).get("base_topic")
    if base and any(
        d.get("protocol") == "zigbee2mqtt" and (d.get("zigbee2mqtt") or {}).get("base_topic", "zigbee2mqtt") == base
        for d in current
    ):
        raise HTTPException(status_code=409, detail=f"A Zigbee2MQTT bridge on {base} is already configured.")
    if base and (clash := zigbee2mqtt_topic_errors([entry], config_core._controller_topics())):
        raise HTTPException(status_code=422, detail=clash[0])

    changes = {SECTION: (current, [entry])}
    if body.kind in ("edge_input4", "can_black"):
        new_inputs = _edge_input4_inputs(entry) if body.kind == "edge_input4" else _can_black_inputs(body, entry)
        inputs = copy.deepcopy(await proposal_routes._current(INPUTS_SECTION) or [])
        # Removing a device leaves its inputs: added again, it gets them back
        # as they were, actions included, and only the missing ones are new.
        taken = {i.get("id") for i in inputs}
        new_inputs = [i for i in new_inputs if i["id"] not in taken]
        if new_inputs:
            changes[INPUTS_SECTION] = (inputs, new_inputs)
    rationale = body.rationale or f"Add the discovered {body.kind} device '{entry['name']}'."
    return {"added": entry, **await _save_or_propose(changes, rationale, request, "The new device would not save")}


class _Taken(Exception):
    """An entry's id is in the file already."""


def _append_to_file(config_file: str, new: dict[str, list[dict]]) -> None:
    """Add the new entries to the file, section by section in the order given.

    Their ids are checked against the file and the entries written under the
    write lock, so an entry saved from elsewhere since the panel's view was
    read is refused rather than added twice. A failure part way leaves the
    sections written before it in the file and the rest unwritten.
    """
    with CONFIG_WRITE_LOCK:
        stored = load_yaml_file(config_file) or {}
        for section, entries in new.items():
            ids = {e.get("id") for e in stored.get(section) or [] if isinstance(e, dict)}
            if taken := next((e["id"] for e in entries if e.get("id") in ids), None):
                raise _Taken(f"'{taken}' is already in {section}.")
        for section, entries in new.items():
            yaml_patch.append_list_entries(config_file, section, entries)


async def _save_or_propose(
    changes: dict[str, tuple[list, list]], rationale: str, request: Request, refused: str
) -> dict:
    """Check every changed section, then add the new entries and reload, or file the sections for a key that may only propose.

    ``changes`` gives each section as the panel is shown it and the entries to
    add, the device's section first. Nothing is saved or filed unless every
    section passes. Saved, only the new entries reach the file, the device
    before the inputs that name it.
    """
    sections = {section: [*have, *new] for section, (have, new) in changes.items()}
    key = getattr(request.state, "api_key", None)
    # Only a write key saves; any other key that gets here files a proposal.
    saves = key is None or key.scope is KeyScope.WRITE
    stamp = await config_core.files_stamp() if key is not None else None
    boneio = await config_core._stored_boneio()
    for section, data in sections.items():
        errors = await asyncio.to_thread(validate_section, section, data, boneio)
        if saves:
            errors += await config_core._section_errors(section, data)
        if key is not None and not errors:
            errors = await config_core.alarm_output_errors(section, data)
        if errors:
            raise HTTPException(status_code=422, detail={"message": refused, "errors": errors})

    if not saves:
        made = [await proposal_routes.file_proposal(section, data, rationale, request)
                for section, data in sections.items()]
        return {"proposal": made[0] if len(made) == 1 else made}
    # Nobody looked at an agent's change before it is written, so there must be a way back.
    if key is not None and not await config_backups.restore_point(
        f"before API key '{key.name}' saves '{', '.join(sections)}'"
    ):
        raise HTTPException(status_code=503, detail="Could not back up the configuration first, so nothing was saved.")
    try:
        write = functools.partial(_append_to_file, config_core._get_app_state().yaml_config_file,
                                  {section: new for section, (_, new) in changes.items()})
        if key is not None:
            write = functools.partial(config_core.still_a_keys, stamp, {
                section: lambda now, new=new: [*(now or []), *new] for section, (_, new) in changes.items()}, write)
        await asyncio.to_thread(write)
    except HTTPException:
        raise
    except _Taken as err:
        raise HTTPException(status_code=409, detail=str(err)) from None
    except Exception as err:  # noqa: BLE001 - say why, as a section save does
        raise config_core.ReasonError("Error saving section", err) from err
    finally:
        config_core.invalidate_config_cache()
    if key is not None:
        for section in sections:
            security_events.emit(
                "config_saved_by_key",
                username=key.owner,
                client=getattr(getattr(request, "client", None), "host", None),
                where=f"'{section}' by '{key.name}'",
            )
    cleared: list[str] = []
    not_applied = await config_core.reload_after_save(list(sections), request, cleared)
    return {"saved": True, **config_core.outcome(not_applied, cleared)}


class RopamFile(BaseModel):
    #: The text of the Home Assistant file the panel's program wrote.
    content: str


class RopamImport(RopamFile):
    #: input_ids of the inputs and outputs to add, as the preview lists them; none given, the ones it ticks.
    selected: list[str] | None = Field(None, max_length=ropam_import.MAX_ENTRIES * len(ropam_import.IMPORTED))
    rationale: str = ""


def _value_key(value) -> str | None:
    return None if value in (None, "") else str(value)


async def _ropam_plan(content: str) -> tuple[dict, dict[str, list], list[dict], dict]:
    """The panel's device entry, the sections as they are, every input and output the file has, and what it skipped.

    One marked ``exists`` is configured already (an input with the same topic
    and value_key, an output with the same command topic) and is never added
    again; a new one gets an id no remote input or output has.
    """
    try:
        # Pure-Python YAML: off the event loop, which a large file would hold up.
        panel, found, skipped = await asyncio.to_thread(ropam_import.parse, content)
    except ropam_import.RopamFileError as err:
        raise HTTPException(status_code=422, detail=str(err)) from err
    device = {"id": _slug(f"ropam_{panel}"), "name": f"Ropam {panel}", "protocol": "mqtt", "device_type": "generic"}
    # The sections as the panel is shown them, for the checks and a proposal; never written.
    have = {section: copy.deepcopy(await proposal_routes._current(section) or [])
            for section in (SECTION, OUTPUTS_SECTION, INPUTS_SECTION)}
    inputs, outputs = ([e for e in have[section] if isinstance(e, dict)] for section in (INPUTS_SECTION, OUTPUTS_SECTION))
    known = {(i.get("topic"), _value_key(i.get("value_key"))) for i in inputs}
    known |= {o["command_topic"] for o in outputs if o.get("command_topic")}
    taken = {e.get("id") for e in (*inputs, *outputs)}
    rows = []
    for f in found:
        what = f.get("command_topic") or (f["topic"], f.get("value_key"))
        exists = what in known
        known.add(what)
        new_id = None
        if not exists:
            base = _slug(f"{device['id']}_{f['input_id']}")
            new_id = next(i for i in (base, *(f"{base}_{n}" for n in range(2, len(taken) + 3))) if i not in taken)
            taken.add(new_id)
        rows.append({
            "id": new_id,
            "name": f["name"],
            "remote_source": "mqtt",
            "device_id": device["id"],
            **{k: v for k, v in f.items() if k not in ("kind", "name")},
            "show_in_ha": False,  # Home Assistant has these from the panel's own package
            "kind": f["kind"],
            # The state alone of an output that cannot be switched is seldom wanted, and a siren only on purpose.
            "selected": f["kind"] != "switch" or ("command_topic" in f and not ropam_import.sounds(f["name"])),
            "exists": exists,
        })
    return device, have, rows, skipped


def _ropam_entry(row: dict) -> dict:
    """A row of the plan as the entry its section gets."""
    entry = {k: v for k, v in row.items() if k not in ("kind", "selected", "exists")}
    if "command_topic" not in entry:
        return entry
    return {("output_id" if k == "input_id" else k): v for k, v in entry.items()}


@router.post("/import/ropam/preview")
async def preview_ropam_import(body: RopamFile):
    """What importing a Ropam panel's file would add; saves nothing."""
    device, have, rows, skipped = await _ropam_plan(body.content)
    exists = any(d.get("id") == device["id"] for d in have[SECTION] if isinstance(d, dict))
    return {"device": device, "device_exists": exists, "inputs": rows, "skipped": skipped}


@router.post("/import/ropam")
async def import_ropam(body: RopamImport, request: Request):
    """Add the chosen inputs and outputs of a Ropam panel's file, and the panel as a device if it is not there.

    Existing entries are kept as they are; one already configured is
    skipped, so importing the same file twice adds nothing the second time.
    Proposed instead of saved for a key that may only propose.
    """
    device, have, rows, _ = await _ropam_plan(body.content)
    if body.selected is None:
        wanted = {r["input_id"] for r in rows if r["selected"]}
    else:
        wanted = set(body.selected)
        if unknown := wanted - {r["input_id"] for r in rows}:
            raise HTTPException(status_code=422, detail=f"The file has no input or output {', '.join(sorted(unknown))}.")
    chosen = [r for r in rows if r["input_id"] in wanted and not r["exists"]]
    new = {
        SECTION: [] if any(d.get("id") == device["id"] for d in have[SECTION] if isinstance(d, dict)) else [device],
        OUTPUTS_SECTION: [_ropam_entry(r) for r in chosen if "command_topic" in r],
        INPUTS_SECTION: [_ropam_entry(r) for r in chosen if "command_topic" not in r],
    }
    added = [*new[INPUTS_SECTION], *new[OUTPUTS_SECTION]]
    if not added:
        return {"device": device, "added": []}
    changes = {section: (have[section], entries) for section, entries in new.items() if entries}
    rationale = body.rationale or (
        f"Import {len(new[INPUTS_SECTION])} inputs and {len(new[OUTPUTS_SECTION])} outputs of the Ropam panel {device['id']}.")
    return {"device": device, "added": added,
            **await _save_or_propose(changes, rationale, request, "The inputs and outputs would not save")}

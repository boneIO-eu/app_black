"""Load a whole configuration from one YAML text: preview it, then save it at once.

For somebody who prepared a configuration elsewhere - in the demo, in an
editor, with an AI - and wants it on this controller. The sections are checked
against each other rather than against what is stored, because a button in the
text may switch an output the text adds beside it, and they are saved together
or not at all.

Only what describes the house is taken. Everything that belongs to this
controller - the board, the broker, the panel, who may reach it - stays as it
is and is listed as left out.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import yaml
from fastapi import HTTPException
from pydantic import BaseModel, Field

from boneio.core.atomic_file import write_atomically
from boneio.core.config import models as config_models
from boneio.core.config.area_references import AREA_SECTIONS, dangling_area_errors
from boneio.core.config.migrations import (
    CURRENT_SCHEMA_VERSION,
    LEFT,
    get_config_version,
    migrations_left,
    run_migrations,
)
from boneio.core.config.modbus_buses import bus_reference_errors
from boneio.core.config.models.remote_devices import (
    ENTRY_ID_SECTIONS,
    boneio_api_serial_errors,
    duplicate_entry_errors,
    zigbee2mqtt_topic_errors,
)
from boneio.core.config.secret_masking import MASK, mask_secrets
from boneio.core.config.write_lock import CONFIG_WRITE_LOCK
from boneio.core.config.yaml_util import (
    _strip_empty_strings_deep,
    load_config_from_file,
    load_yaml_file,
    normalize_board_name,
    update_config_section,
    validate_section,
)
from boneio.core.utils import strip_accents
from boneio.core.utils.timeperiod import plain_time_periods
from boneio.webui.action_validation import (
    is_buzzer_entry,
    melody_errors,
    unknown_cover_group_members,
    unknown_targets,
    validate_section_actions,
)
from boneio.webui.input_validation import validate_bounce_times
from boneio.webui.routes import config_backups, config_core
from boneio.webui.routes.config_entries import runtime_id
from boneio.webui.routes.proposals import _diff

_LOGGER = logging.getLogger(__name__)

#: What the text may set. ``adc``, the expanders and the on-board sensors name
#: pins and addresses of the board the text was written for, so they are not here.
IMPORTED_SECTIONS = (
    "areas",
    "location",
    "output",
    "output_group",
    "cover",
    "cover_group",
    "virtual_switch",
    "event",
    "binary_sensor",
    "remote_devices",
    "remote_outputs",
    "remote_inputs",
    "modbus_devices",
    "sensor",
    "virtual_energy_sensor",
    "template",
    "threshold",
    "irrigation",
    "schedule",
    "oled",
)
_ACTION_SECTIONS = ("event", "binary_sensor", "threshold")
_TARGETING_SECTIONS = (*_ACTION_SECTIONS, "remote_inputs")
#: A full house runs to some tens of kilobytes.
MAX_TEXT = 1_000_000


class YamlImport(BaseModel):
    text: str = Field(max_length=MAX_TEXT)
    #: Sections to take; all that can be taken when left out.
    sections: list[str] | None = None


class _Tag(str):
    """A ``!include`` or ``!secret`` in the text, which names a file this controller does not have."""


class _TextLoader(yaml.SafeLoader):
    """Reads pasted text without following any tag."""


_TextLoader.add_multi_constructor("!", lambda loader, suffix, node: _Tag(suffix))


def _refused(code: str, message: str, **params: Any) -> HTTPException:
    """The whole text cannot be used; the panel words ``code`` in its language."""
    return HTTPException(status_code=422, detail={"code": code, "message": message, **params})


def _parse(text: str) -> dict[str, Any]:
    try:
        doc = yaml.load(text, Loader=_TextLoader)  # noqa: S506 - a SafeLoader subclass
    except (yaml.YAMLError, ValueError, RecursionError) as err:
        mark = getattr(err, "problem_mark", None)
        raise _refused("unparsable", f"This is not valid YAML: {err}", line=mark.line + 1 if mark else 0) from err
    if not isinstance(doc, dict) or not any(name in config_models.SECTIONS for name in doc):
        raise _refused("shape", "There is no configuration section at the top level, such as output:.")
    return doc


def _unusable(value: Any) -> str | None:
    """Why a section cannot be read from the text alone: ``include``, ``secret`` or ``masked``."""
    if isinstance(value, _Tag):
        return "include" if value == "include" else "secret"
    if value == MASK:
        return "masked"
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    return next((why for why in map(_unusable, items) if why), None)


def _migrated(sections: dict, version: int, boneio: dict, stored: dict) -> dict:
    """The sections as this release writes them.

    A migration may make a section the text did not have, from actions that
    used to reach another device directly. Its entries join the stored ones.
    """
    doc = {**copy.deepcopy(sections), "boneio": {**boneio, "config_version": version}}
    doc, _ = run_migrations(doc, version)
    result = {}
    for name in IMPORTED_SECTIONS:
        if name not in doc:
            continue
        data = doc[name]
        if name not in sections and isinstance(data, list):
            held = stored.get(name) or []
            ids = {e.get("id") for e in held}
            data = [*held, *(e for e in data if e.get("id") not in ids)]
        result[name] = data
    return result


def _keep_used_areas(sections: dict, stored: dict) -> None:
    """Add to the imported areas the stored ones that sections left alone still use."""
    if not isinstance(sections.get("areas"), list):
        return
    known = {str(a.get("id")) for a in sections["areas"] if isinstance(a, dict)}
    used = {
        str(entry["area"])
        for name in AREA_SECTIONS
        if name not in sections
        for entry in stored.get(name) or []
        if isinstance(entry, dict) and entry.get("area")
    }
    sections["areas"] += [a for a in stored.get("areas") or [] if str(a.get("id")) in used - known]


def _ids(shaped: dict, *names: str) -> set[str]:
    """Ids the entries of these sections go by, also without accents, as actions look them up."""
    ids = {
        str(entry["id"])
        for name in names
        for entry in (shaped.get(name) if isinstance(shaped.get(name), list) else [])
        if isinstance(entry, dict) and entry.get("id")
    }
    return ids | {strip_accents(i) for i in ids}


def _dangling(config: dict) -> list[str]:
    """What points at something the configuration does not have. The controller runs without it."""
    shaped = config_core.api_shape(copy.deepcopy(config))
    known = {
        "output": _ids(shaped, "output", "output_group", "remote_outputs"),
        "cover": _ids(shaped, "cover", "cover_group", "remote_outputs"),
        "virtual_switch": _ids(shaped, "virtual_switch"),
    }

    def exists(target: tuple[str, ...]) -> bool:
        kind, *names = target
        return names[0] in known[kind] or strip_accents(names[0]) in known[kind]

    lines = dangling_area_errors(config)
    for section in _TARGETING_SECTIONS:
        lines += unknown_targets(section, shaped.get(section), [], exists)
    covers = _ids(shaped, "cover", "remote_outputs")
    manager = SimpleNamespace(covers=SimpleNamespace(get_cover=lambda key: key in covers))
    return lines + unknown_cover_group_members(config.get("cover_group"), [], manager)


def _plays_melodies(config: dict, output_id: str) -> bool | None:
    """Whether the output of this id is a buzzer in this configuration; None when it has no such output."""
    ids = {output_id, strip_accents(output_id)}
    for section in ("output", "output_group", "remote_outputs"):
        for entry in config[section] if isinstance(config.get(section), list) else []:
            own = str(runtime_id(section, entry) or "") if isinstance(entry, dict) else ""
            if own and ids & {own, strip_accents(own)}:
                return section == "output" and is_buzzer_entry(entry)
    return None


def _section_errors(section: str, data: Any, merged: dict, boneio: dict) -> list[str]:
    """Why this section cannot be saved; its actions are cleaned in place, as a save does."""
    errors = validate_section(section, data, boneio)
    if errors:
        return errors  # the checks below expect the section's shape
    if section in _ACTION_SECTIONS:
        errors += validate_section_actions(section, data, has_location=bool(merged.get("location")))
        errors += validate_bounce_times(data, [])
    if section == "modbus_devices":
        buses = merged.get("modbus")
        errors += bus_reference_errors(data, buses if isinstance(buses, list) else [])
    if section == "remote_devices":
        errors += zigbee2mqtt_topic_errors(data, config_core._controller_topics())
        errors += boneio_api_serial_errors(data, config_core._controller_serials())
    return errors


def _shown(section: str, data: Any) -> Any:
    """A section as the panel shows it to an administrator."""
    return plain_time_periods(mask_secrets(config_core.api_shape(copy.deepcopy({section: data}))[section]))


def _plan(text: str, chosen: list[str] | None, config_file: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """What the text would change: the sections to write, and the report for the panel."""
    doc = _parse(text)
    try:
        stored = load_yaml_file(config_file) or {}
    except Exception as err:
        raise HTTPException(
            status_code=409,
            detail={"code": "stored", "message": f"The configuration on the controller does not load. {getattr(err, 'reason', err)}"},
        ) from err
    boneio = stored.get("boneio") if isinstance(stored.get("boneio"), dict) else {}

    theirs = doc.get("boneio") if isinstance(doc.get("boneio"), dict) else {}
    board, own_board = theirs.get("device_type"), boneio.get("device_type")
    if board and own_board and normalize_board_name(str(board)) != normalize_board_name(str(own_board)):
        raise _refused(
            "board",
            f"This configuration is for a {board}, and this controller is a {own_board}.",
            theirs=str(board),
            own=str(own_board),
        )
    version = get_config_version(doc)
    if not isinstance(version, int) or version > CURRENT_SCHEMA_VERSION:
        raise _refused("newer", "This configuration was made by a newer version of the application.")

    skipped = [
        {"section": str(name), "reason": "controller" if name in config_models.SECTIONS else "unknown"}
        for name in doc
        if name not in IMPORTED_SECTIONS
    ]
    offered = {name: doc[name] for name in IMPORTED_SECTIONS if doc.get(name) is not None}
    if chosen is not None:
        skipped += [{"section": name, "reason": "not_chosen"} for name in offered if name not in chosen]
        offered = {name: data for name, data in offered.items() if name in chosen}
    problems = {name: why for name, data in offered.items() if (why := _unusable(data))}
    readable = {
        name: _strip_empty_strings_deep(plain_time_periods(data))
        for name, data in offered.items()
        if name not in problems
    }
    try:
        sections = _migrated(readable, version, {**boneio, LEFT: sorted(migrations_left(doc))}, stored)
    except Exception as err:  # noqa: BLE001 - migrations expect the shape a loaded config has
        _LOGGER.warning("Migrating a pasted configuration failed: %s", err)
        sections = readable  # the models below say what is wrong with it
    _keep_used_areas(sections, stored)

    merged = {**stored, **sections}
    report = [{"section": name, "problem": why, "errors": [], "diff": ""} for name, why in problems.items()]
    unchanged = []
    for name, data in list(sections.items()):
        errors = _section_errors(name, data, merged, boneio)
        if name in ENTRY_ID_SECTIONS and isinstance(data, list):
            # As a save: what this controller already holds twice may come back twice.
            errors += duplicate_entry_errors(name, data, stored.get(name) or [])
        # By the buzzer of the merged configuration: it may come with the text.
        errors += melody_errors(name, data, stored.get(name), lambda output: _plays_melodies(merged, output))
        diff = ""
        if not errors:
            diff = _diff(name, _shown(name, stored[name]) if stored.get(name) else None, _shown(name, data) or None)
            if not diff:
                unchanged.append(name)
                del sections[name]
                continue
        report.append({"section": name, "problem": None, "errors": errors, "diff": diff})

    valid = not any(entry["problem"] or entry["errors"] for entry in report)
    warnings = []
    if valid:
        before = set(_dangling(stored))
        warnings = [line for line in _dangling(merged) if line not in before]
    return sections, {
        "valid": valid,
        "sections": report,
        "unchanged": unchanged,
        "skipped": skipped,
        "warnings": warnings,
    }


def _write(sections: dict[str, Any], config_file: str) -> None:
    """Write every section, or leave every file as it was."""
    files = {path: path.read_bytes() for path in Path(config_file).parent.rglob("*.y*ml") if path.is_file()}
    try:
        for name, data in sections.items():
            result = update_config_section(config_file, name, data)
            if result["status"] != "success":
                raise RuntimeError(f"{name}: {result.get('message')}")
        # The next start reads it exactly so.
        load_config_from_file(config_file=config_file)
    except Exception:
        for path, content in files.items():
            if path.read_bytes() != content:
                write_atomically(path, content)
        raise


@config_core.router.post("/config/import_yaml/preview")
async def preview_yaml_import(body: YamlImport) -> dict:
    """What loading this text would change; nothing is written."""
    config_file = config_core._get_app_state().yaml_config_file
    _, report = await asyncio.to_thread(_plan, body.text, body.sections, config_file)
    return report


@config_core.router.post("/config/import_yaml")
async def import_yaml(body: YamlImport) -> dict:
    """Back up the configuration and save the sections of this text, all or none."""
    config_file = config_core._get_app_state().yaml_config_file

    def run() -> tuple[dict, dict]:
        with CONFIG_WRITE_LOCK:
            sections, report = _plan(body.text, body.sections, config_file)
            if not report["valid"]:
                raise HTTPException(status_code=422, detail={"code": "invalid", "message": "Nothing was saved."})
            if not sections:
                return {}, {}
            backup = config_backups._create_backup()
            if backup.get("status") != "success":
                raise HTTPException(
                    status_code=503,
                    detail={"code": "backup", "message": "Could not back up the configuration, so nothing was saved."},
                )
            try:
                _write(sections, config_file)
            except Exception as err:
                reason = getattr(err, "reason", err)  # only an administrator gets here
                _LOGGER.error("Loading a configuration from YAML failed, the files are as before: %s", reason)
                raise HTTPException(
                    status_code=500, detail={"code": "write", "message": f"Nothing was saved: {reason}"}
                ) from err
            return sections, backup

    sections, backup = await asyncio.to_thread(run)
    # Until the restart the panel must work on what is in the files: saving a
    # section shown as it was before would undo what was just loaded.
    helper = config_core._get_app_state().manager.config_helper
    for name, data in sections.items():
        config_core.invalidate_config_cache(name, data)
        helper.set_restart_required(name)
    if sections:
        await config_core.tell_stored(list(sections))
    _LOGGER.info("Loaded from YAML: %s", ", ".join(sections) or "nothing new")
    return {"saved": list(sections), "backup": backup.get("filename"), "restart_required": bool(sections)}

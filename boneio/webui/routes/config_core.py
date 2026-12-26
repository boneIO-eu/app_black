"""Core configuration routes and state management for BoneIO Web UI."""

from __future__ import annotations

import asyncio
import copy
import functools
import hashlib
import json
import logging
import re
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse

if TYPE_CHECKING:
    from starlette.datastructures import State

from boneio.core import containers
from boneio.core.auth import client_permissions
from boneio.core.auth.models import Role
from boneio.core.config import models as config_models
from boneio.core.config.area_references import AREA_SECTIONS, dangling_area_errors
from boneio.core.config.coerce import output_command
from boneio.core.config.config_helper import same_section
from boneio.core.config.modbus_buses import bus_change_errors, bus_reference_errors
from boneio.core.config.models.remote_devices import (
    ENTRY_ID_SECTIONS,
    boneio_api_serial_errors,
    duplicate_entry_errors,
    entry_id,
    entry_scope,
    zigbee2mqtt_topic_errors,
)
from boneio.core.config.secret_masking import mask_secrets, restore_secrets
from boneio.core.config.sections import ACCESS_SECTIONS, AGENT_SECRET_KEYS, RELOADED_AS, RESTART_REQUIRED_SECTIONS
from boneio.core.config.write_lock import CONFIG_WRITE_LOCK
from boneio.core.config.yaml_util import (
    _strip_empty_strings_deep,
    clear_config_cache,
    config_stamp,
    edit_config_section,
    load_config_from_file,
    load_yaml_file,
    merge_board_config,
    update_config_section,
    validate_section,
)
from boneio.core.manager import Manager
from boneio.core.utils.timeperiod import plain_time_periods
from boneio.exceptions import HIDDEN, NEEDS_RESTART, ConfigurationException, Reason, as_reason, reason_of
from boneio.webui import alarm_outputs, security_events
from boneio.webui.action_validation import (
    buzzer_check,
    hold_limit_errors,
    melody_errors,
    target_check,
    unknown_cover_group_members,
    unknown_targets,
)
from boneio.webui.action_validation import validate_section_actions as _validate_section_actions
from boneio.webui.bind import DEFAULT_PROXY_PORT, proxy_is_serving_cached
from boneio.webui.input_validation import has_long_bounce_time, validate_bounce_times
from boneio.webui.middleware.auth import require_fresh_password

_LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["config"])

# The configuration as last served, with the stamp the files had before it was read
_config_cache: dict = {"data": None, "stamp": None}

# App state reference - set by app initialization
_app_state: State | None = None
_websocket_manager = None


def set_app_state(app_state: State) -> None:
    """Set app state reference."""
    global _app_state
    _app_state = app_state


#: Sends the current state of every entity to every connected panel.
#:
#: Injected from app.py rather than imported: the helper that builds those
#: payloads lives beside the WebSocket endpoint, and importing it here would
#: close a cycle (app.py imports these routers).
_broadcast_states = None


def set_state_broadcaster(broadcaster) -> None:
    """Attach the callable that pushes entity states to connected panels.

    Args:
        broadcaster: Async callable taking the manager, or None.
    """
    global _broadcast_states
    _broadcast_states = broadcaster


def set_websocket_manager(ws_manager) -> None:
    """Set websocket manager reference."""
    global _websocket_manager
    _websocket_manager = ws_manager


def runs(manager: Manager) -> bool:
    """Whether the panel is served for this manager."""
    return getattr(_app_state, "manager", None) is manager


def _get_app_state() -> State:
    """Get app state, raising an error if not initialized."""
    if _app_state is None:
        raise HTTPException(status_code=500, detail="App state not initialized")
    return _app_state


def get_manager():
    """Get manager instance - will be overridden by app initialization."""
    raise NotImplementedError("Manager not initialized")


def _get_config_yaml_files(config_dir: Path) -> list[Path]:
    """
    Get sorted list of all YAML config files (same set as download_config).

    Args:
        config_dir: Root config directory.

    Returns:
        Sorted list of Path objects for all YAML files.
    """
    files: list[Path] = []
    for pattern in ["*.yaml", "*.yml"]:
        for yaml_file in config_dir.glob(pattern):
            if yaml_file.is_file():
                files.append(yaml_file)
    for subdir in config_dir.iterdir():
        if subdir.is_dir() and not subdir.name.startswith("."):
            for pattern in ["*.yaml", "*.yml"]:
                for yaml_file in subdir.glob(pattern):
                    if yaml_file.is_file():
                        files.append(yaml_file)
    files.sort(key=lambda p: str(p))
    return files


def _config_checksum() -> dict:
    """SHA256 over all YAML config files as they are now, and how many there are; None when they cannot be read.

    The hash is deterministic: files are sorted by path, and both
    the relative path and content of each file are fed into the digest.
    """
    try:
        config_dir = Path(_get_app_state().yaml_config_file).parent
        files = _get_config_yaml_files(config_dir)

        hasher = hashlib.sha256()
        for f in files:
            rel = str(f.relative_to(config_dir))
            hasher.update(rel.encode("utf-8"))
            hasher.update(f.read_bytes())
        return {"sha256": hasher.hexdigest(), "file_count": len(files)}
    except Exception as exc:
        _LOGGER.warning("Failed to compute config checksum: %s", exc)
        return {"sha256": None, "file_count": 0}


def invalidate_config_cache(
    section: str | None = None,
    section_data: object = None,
) -> None:
    """Invalidate route-level config cache and disk validation cache.

    Clears the route-level cache and the disk .pkl cache, then schedules
    a debounced background rebuild. The rebuild runs 30 seconds after the last
    config change so that rapid edits don't trigger multiple full validations.

    When *section* and *section_data* are provided, the section also changes
    in the configuration the application works on, without a reload. What
    ``GET /api/config`` serves does not depend on this call: it is read again
    whenever the files changed (see :func:`current_config`).
    """
    _config_cache["data"] = None
    _config_cache["stamp"] = None

    # Patch ConfigHelper in-place when caller provides section data
    if section is not None and section_data is not None:
        try:
            app_state = _get_app_state()
            if (
                app_state
                and hasattr(app_state, "manager")
                and app_state.manager
                and hasattr(app_state.manager, "config_helper")
                and app_state.manager.config_helper
            ):
                app_state.manager.config_helper.update_config_section(
                    section, section_data,
                )
        except Exception as err:
            _LOGGER.debug(
                "Could not update config_helper section '%s' in-place: %s",
                section, err,
            )

    try:
        config_file = _get_app_state().yaml_config_file
        clear_config_cache(config_file)
        # Schedule debounced rebuild — not immediate
        _schedule_debounced_cache_rebuild(config_file)
    except Exception:
        clear_config_cache()


# Debounced cache rebuild timer — cancels previous timer on each config change
_cache_rebuild_timer: threading.Timer | None = None
_cache_rebuild_lock: threading.Lock = threading.Lock()

# How long to wait after the last config edit before rebuilding disk cache
_CACHE_REBUILD_DELAY_SECONDS: float = 30.0


def _schedule_debounced_cache_rebuild(config_file: str) -> None:
    """Schedule a debounced background cache rebuild."""
    global _cache_rebuild_timer

    with _cache_rebuild_lock:
        if _cache_rebuild_timer is not None:
            _cache_rebuild_timer.cancel()
            _LOGGER.debug("Cancelled pending config cache rebuild timer")

        _cache_rebuild_timer = threading.Timer(
            _CACHE_REBUILD_DELAY_SECONDS,
            _do_cache_rebuild,
            args=(config_file,),
        )
        _cache_rebuild_timer.daemon = True
        _cache_rebuild_timer.name = "config-cache-rebuild-timer"
        _cache_rebuild_timer.start()
        _LOGGER.debug(
            "Scheduled config cache rebuild in %.0fs",
            _CACHE_REBUILD_DELAY_SECONDS,
        )


def _do_cache_rebuild(config_file: str) -> None:
    """Execute the actual disk cache rebuild."""
    global _cache_rebuild_timer

    try:
        _LOGGER.info("Background config cache rebuild started")
        load_config_from_file(config_file)
        _LOGGER.info("Background config cache rebuild completed")
    except Exception as e:
        _LOGGER.warning("Background config cache rebuild failed: %s", getattr(e, "reason", e))
    finally:
        with _cache_rebuild_lock:
            _cache_rebuild_timer = None


def _slug(name: str) -> str:
    """The id the panel is served for an entry that has none, from its name."""
    import re

    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def _without_served_ids(stored: object, data: object) -> object:
    """``data`` with the id api_shape made up taken off an entry the file keeps without one.

    The manager registers an output with no ``id`` under its name (without
    accents and spaces), not under the slug the panel is served, so an id
    written from that slug would change the entity. An id the file never had
    and that is the served slug of the entry's name is not the author's.
    """
    if not (isinstance(stored, list) and isinstance(data, list)):
        return data
    bare = {
        e["name"] for e in stored
        if isinstance(e, dict) and e.get("name") and not e.get("id") and not e.get("boneio_output")
    }
    return [
        {k: v for k, v in e.items() if k != "id"}
        if isinstance(e, dict) and e.get("name") in bare and e.get("id") == _slug(str(e["name"]))
        else e
        for e in data
    ]


def api_shape(source_config: dict) -> dict:
    """The config as GET /api/config serves it, from the config as loaded.

    Fills in the ids the panel addresses entries by, folds legacy
    ``actions_<type>`` keys into ``actions`` and gives an unquoted ``on`` or
    ``off`` as the command. Every way into the route cache
    goes through here, so the panel and agents get one shape whether the
    cache was filled at start-up or rebuilt after a save.
    """
    config_data = dict(source_config)

    if "output" in config_data and isinstance(config_data["output"], list):
        import re

        enriched: list[dict] = []
        for output in config_data["output"]:
            if not output.get("id"):
                out = dict(output)
                if out.get("boneio_output"):
                    out["id"] = out["boneio_output"]
                elif out.get("name"):
                    out["id"] = _slug(out["name"])
                enriched.append(out)
            else:
                enriched.append(output)
        config_data["output"] = enriched

    if "cover" in config_data and isinstance(config_data["cover"], list):
        enriched_covers: list[dict] = []
        for cover in config_data["cover"]:
            if not cover.get("id"):
                cov = dict(cover)
                open_relay = cov.get("open_relay", "")
                close_relay = cov.get("close_relay", "")
                if open_relay and close_relay:
                    cov["id"] = f"cover_{open_relay}_{close_relay}".lower().replace(" ", "_")
                enriched_covers.append(cov)
            else:
                enriched_covers.append(cover)
        config_data["cover"] = enriched_covers

    if "output_group" in config_data and isinstance(config_data["output_group"], list):
        import re

        enriched_groups: list[dict] = []
        for group in config_data["output_group"]:
            if not group.get("id") and group.get("name"):
                grp = dict(group)
                name = grp["name"].lower()
                name = re.sub(r"[^a-z0-9]+", "_", name)
                grp["id"] = name.strip("_")
                enriched_groups.append(grp)
            else:
                enriched_groups.append(group)
        config_data["output_group"] = enriched_groups

    _EVENT_ACTION_TYPES = (
        "single", "double", "triple", "long",
        "double_then_long", "single_then_long", "double_then_single",
    )
    for section_key in ("event", "remote_inputs"):
        if section_key in config_data and isinstance(config_data[section_key], list):
            for entry in config_data[section_key]:
                if not isinstance(entry, dict):
                    continue
                for act_type in _EVENT_ACTION_TYPES:
                    flat_key = f"actions_{act_type}"
                    if flat_key in entry:
                        if "actions" not in entry or not isinstance(entry.get("actions"), dict):
                            entry["actions"] = {}
                        # Merge (don't overwrite) in case actions.single already exists
                        existing = entry["actions"].get(act_type, [])
                        entry["actions"][act_type] = existing + entry.pop(flat_key)
    for section_key in config_models.WITH_ACTIONS.intersection(config_data):
        config_data[section_key] = with_commands(config_data[section_key])
    return config_data


def with_commands(value: Any) -> Any:
    """The entries with an ``action_output`` YAML read as true or false as the command it is."""
    if isinstance(value, dict):
        return {k: output_command(v) if k == "action_output" and isinstance(v, bool) else with_commands(v)
                for k, v in value.items()}
    return [with_commands(v) for v in value] if isinstance(value, list) else value


def reads_only(request: Request | None) -> bool:
    """Whether whoever asks may not change the configuration as they like: a read-only account or an API key."""
    state = getattr(request, "state", None)
    return getattr(state, "api_key", None) is not None or getattr(state, "role", None) is Role.VIEWER


class ReasonError(HTTPException):
    """A 500 about the configuration files, whose reason may quote what stands in them.

    ``detail`` names the place only; ``full`` is for an administrator, who
    gets it from :func:`tell_reason`.
    """

    def __init__(self, what: str, err: Exception, cleared: list[str] | None = None) -> None:
        super().__init__(status_code=500, detail=f"{what}: {err}")
        self.full = f"{what}: {getattr(err, 'reason', err)}"
        #: ``cleared_sections`` of the reload this is about.
        self.cleared = cleared or []


async def tell_reason(request: Request, err: ReasonError) -> JSONResponse:
    """The answer to a request that ended in a :class:`ReasonError`."""
    body: dict[str, Any] = {"detail": err.detail if reads_only(request) else err.full}
    if err.cleared:
        body["cleared_sections"] = err.cleared
    return JSONResponse(body, status_code=err.status_code)


def _masked(config: dict, request: Request | None) -> dict:
    """The config as the caller may see it: secrets masked, durations as text.

    ESPHome encryption keys and alarm codes are masked too for anyone who
    cannot change them - a read-only account, and an API key, whose reads end
    up with its model's vendor. An administrator sees them: they edit them,
    and the save puts back only the secrets masked for everyone.
    """
    extra = AGENT_SECRET_KEYS if reads_only(request) else frozenset()
    return plain_time_periods(mask_secrets(config, extra))


def _read_config() -> dict:
    """The configuration as the files hold it now; off the event loop."""
    try:
        return _get_app_state().manager.config_helper.get_config(as_stored=True)
    except Exception:
        source_config = load_yaml_file(_get_app_state().yaml_config_file)
        try:
            return merge_board_config(source_config)
        except Exception as merge_err:
            _LOGGER.warning("Failed to merge board config for API response: %s", merge_err)
            return source_config


async def current_config() -> dict:
    """The configuration as GET /api/config serves it, secrets in clear; never older than the files are now.

    Shared with every other caller: not to be changed.

    Raises:
        ReasonError: The files do not load.
    """
    # Before the read: a file written meanwhile is read again for the next request.
    stamp = await asyncio.to_thread(config_stamp, _get_app_state().yaml_config_file)
    held = _config_cache["data"]
    if held is not None and _config_cache["stamp"] == stamp:
        return held
    try:
        config = api_shape(await asyncio.to_thread(_read_config))
    except Exception as err:
        _LOGGER.error("Error loading parsed configuration: %s", err)
        raise ReasonError("Error loading configuration", err) from err
    _config_cache["data"] = config
    _config_cache["stamp"] = stamp
    return config


async def known_config() -> tuple[dict, str | None]:
    """:func:`current_config`; when the files do not load, what was known before, and why they do not.

    For what may put them right, as saving the section that does not load
    does. Raises as :func:`current_config` when nothing is known.
    """
    try:
        return await current_config(), None
    except HTTPException as err:
        known = _get_app_state().manager.config_helper.last_known
        if known is None:
            raise
        return api_shape(known), str(err.detail)


@router.get("/config")
async def get_parsed_config(request: Request = None):  # type: ignore[assignment]
    """Get parsed configuration data with !include resolved, as the files hold it now."""
    # Masked on the way out, always on a copy: the cache is shared with
    # the rest of the process, which needs the real values.
    return {"config": await asyncio.to_thread(_masked, await current_config(), request)}


def _apply_entity_labels_to_coordinators(manager: Manager, devices_data: list) -> None:
    """Hot-apply entity_labels from saved config to running Modbus coordinators."""
    from boneio.const import ADDRESS, ID, MODEL

    if not hasattr(manager, "modbus") or manager.modbus is None:
        return

    coordinators = manager.modbus.get_all_coordinators()
    if not coordinators:
        return

    for device_config in devices_data:
        entity_labels = device_config.get("entity_labels")
        if entity_labels is None:
            continue

        has_custom_id = bool(device_config.get(ID))
        if has_custom_id:
            device_id = str(device_config[ID]).replace(" ", "").lower()
        else:
            addr = device_config.get(ADDRESS, "")
            model = device_config.get(MODEL, "")
            device_id = f"{addr}_{model}".lower().replace(" ", "_")

        coordinator = coordinators.get(device_id)
        if coordinator:
            coordinator.update_entity_labels(entity_labels)
            _LOGGER.info("Hot-applied entity labels for coordinator %s", device_id)


def _cloud_enabled(section: object) -> bool:
    """Whether a ``web`` section asks for cloud registration.

    Args:
        section: A ``web`` section, or anything else.

    Returns:
        True when ``cloud.enabled`` is set.
    """
    if not isinstance(section, dict):
        return False
    cloud = section.get("cloud")
    return bool(isinstance(cloud, dict) and cloud.get("enabled"))


def _web_changed_apart_from_cloud(previous: object, current: object) -> bool:
    """Whether anything outside ``cloud`` differs between two web sections.

    Args:
        previous: The section as it was.
        current: The section as saved.

    Returns:
        True when some other setting changed, so a restart is still needed.
    """
    def rest(section: object) -> dict:
        if not isinstance(section, dict):
            return {}
        # Both sides read the way config.yaml is loaded: the previous section
        # comes from the loaded config, defaults filled in down to
        # ``security.map_tiles``, while the panel sends its section with the
        # defaults stripped. Compared raw, every save looked like a change.
        loaded = config_models.read("web", copy.deepcopy(section), at_start=True)[0]
        return {k: v for k, v in (loaded or section).items() if k != "cloud"}

    return rest(previous) != rest(current)


#: The keys of the ``mqtt`` section the running client can adopt in place.
#: Everything else there — the topic prefix, discovery, the update channel —
#: is read into entity names and subscriptions while the application starts.
MQTT_HOT_RELOADABLE_KEYS = frozenset({"host", "port", "username", "password"})


def _mqtt_changed_apart_from_credentials(previous: object, current: object) -> bool:
    """Whether anything outside the broker credentials differs.

    Args:
        previous: The section as it was.
        current: The section as saved.

    Returns:
        True when some other setting changed, so a restart is still needed.
    """
    before = (
        {k: v for k, v in previous.items() if k not in MQTT_HOT_RELOADABLE_KEYS}
        if isinstance(previous, dict) else {}
    )
    after = (
        {k: v for k, v in current.items() if k not in MQTT_HOT_RELOADABLE_KEYS}
        if isinstance(current, dict) else {}
    )
    return before != after


def _mqtt_credentials_changed(previous: object, current: object) -> bool:
    """Whether the broker, the account or its password differs.

    Args:
        previous: The section as it was.
        current: The section as saved.

    Returns:
        True when a reconnect would present something different.
    """
    before = (
        {k: v for k, v in previous.items() if k in MQTT_HOT_RELOADABLE_KEYS}
        if isinstance(previous, dict) else {}
    )
    after = (
        {k: v for k, v in current.items() if k in MQTT_HOT_RELOADABLE_KEYS}
        if isinstance(current, dict) else {}
    )
    return before != after


async def _apply_mqtt_credentials(app_state, previous: object, current: object) -> str | None:
    """Reconnect to the broker with what was just saved.

    The credentials are read once, when the client is built, so a new password
    used to sit in the file doing nothing until the service was restarted. That
    is the other half of "changing the mosquitto password does not work": the
    broker had the new password, this client kept presenting the old one.

    Args:
        app_state: The running application state.
        previous: The ``mqtt`` section before the save.
        current: The ``mqtt`` section being saved.

    Returns:
        What happened, or None when the credentials did not change.
    """
    if not _mqtt_credentials_changed(previous, current):
        return None

    try:
        result = await app_state.manager.reload_config(reload_sections=["mqtt"])
    except Exception as err:  # noqa: BLE001
        # The file is written either way. Failing the request here would
        # report a save that did happen as broken.
        _LOGGER.warning("Could not reconnect to the broker: %s", err)
        return "failed"

    if result.get("status") == "success":
        return "reconnecting"
    _LOGGER.warning("Broker reconnect did not complete: %s", result)
    return "failed"


async def _guard_expose_change(previous: object, current: object) -> None:
    """Refuse to take the panel off the network when nothing else serves it.

    Setting ``web.expose: proxy`` is the fix for the panel being served in the
    clear, and it is also the one setting here whose failure mode is a
    controller answering on no port at all. It is only safe while the reverse
    proxy is actually serving this panel — not merely listening, which it does
    whether or not it can reach the application behind it.

    So the proxy is asked, over the loopback, for something only the
    application can answer, and the save is refused if the answer does not come
    back. A hand-edited config.yaml still goes through: somebody at a console
    who has decided to do this deserves to be able to.

    Args:
        previous: The ``web`` section before the save.
        current: The ``web`` section being saved.

    Raises:
        HTTPException: If the proxy is not serving this panel.
    """
    was = (previous or {}).get("expose") if isinstance(previous, dict) else None
    now = (current or {}).get("expose") if isinstance(current, dict) else None
    if now != "proxy" or was == "proxy":
        return

    port = DEFAULT_PROXY_PORT
    if isinstance(current, dict) and isinstance(current.get("proxy_port"), int):
        port = current["proxy_port"]

    loop = asyncio.get_running_loop()
    serving, reason = await loop.run_in_executor(None, proxy_is_serving_cached, port)
    if not serving:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Not moving the panel behind the proxy: {reason}. It would "
                "leave this device reachable on no port at all."
            ),
        )


#: Ports the proxy's generator falls back to (and Node-RED's). If the panel took
#: one, the fallback would collide with it and Caddy could not bind.
_PROXY_FALLBACK_PORTS = frozenset({8091, 8443, 1880})


def _reserved_proxy_ports() -> set[int]:
    """Ports the panel may not use: the proxy's fallbacks and its configured ones."""
    ports = set(_PROXY_FALLBACK_PORTS)
    try:
        lines = containers.ENV_FILE.read_text().splitlines()
    except OSError:
        return ports
    for line in lines:
        name, _, value = line.removeprefix("export ").partition("=")
        if name.strip() in ("HTTP_PORT", "HTTPS_PORT") and value.strip().isdigit():
            ports.add(int(value.strip()))
    return ports


def _check_web_port_free(previous: object, data: object) -> None:
    """Refuse moving ``web.port`` onto a port the reverse proxy needs for itself.

    Only a change is refused: a device already sitting on such a port must
    still be able to save the rest of the section.

    Raises:
        HTTPException: 422 naming the port.
    """
    try:
        port = int(data["port"]) if isinstance(data, dict) else None
    except (KeyError, TypeError, ValueError):
        return
    was = previous.get("port") if isinstance(previous, dict) else None
    if port != was and port in _reserved_proxy_ports():
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Invalid web configuration",
                "errors": [f"Port {port} is used by the reverse proxy or Node-RED; choose another."],
            },
        )


async def _apply_web_port_change(previous: object, current: object) -> str | None:
    """Tell Caddy the panel's port when it moves.

    The Caddyfile is generated at container start from ``WEB_PORT``, so a port
    change that does not reach the compose project's ``.env`` leaves Caddy
    proxying to the old one. With ``web.expose`` set to ``proxy`` — the default
    a 1.6 image ships — the application is not listening anywhere else either,
    so the device would answer on nothing but the loopback, the USB link and an
    SSH tunnel.

    ``up -d`` rather than ``restart``: a container's environment is fixed when
    it is created, so a restart would keep the old value and the change would
    appear to have been applied when it had not.

    A failure here is reported, not raised. The port is already saved by this
    point, and the caller needs to hear that the proxy is behind rather than
    receive a 500 that suggests nothing was written at all.

    Args:
        previous: The ``web`` section before the save.
        current: The ``web`` section after it.

    Returns:
        What happened, or None when the port did not move.
    """
    was = (previous or {}).get("port") if isinstance(previous, dict) else None
    now = (current or {}).get("port") if isinstance(current, dict) else None
    if not isinstance(now, int) or now == was:
        return None

    loop = asyncio.get_running_loop()
    if not await loop.run_in_executor(None, containers.set_project_env, "WEB_PORT", str(now)):
        return f"could not tell the proxy about port {now}"

    # Packaged Caddy has no compose file to refresh: its unit regenerates the
    # Caddyfile from .env on every start, so a restart is the whole change.
    if await loop.run_in_executor(None, containers.proxy_mode) == "native":
        outcome = await loop.run_in_executor(None, containers.restart_caddy)
        if not outcome.ok:
            detail = (outcome.stderr or outcome.stdout).strip()[-200:]
            return f"the proxy did not come back up on port {now}: {detail or 'unknown reason'}"
        return f"the proxy now forwards to port {now}"

    # Refresh the live compose file from the trusted template, because a device
    # updated from an earlier 1.6 still has the one that does not pass WEB_PORT
    # through — and without that, .env is read and then ignored, which looks
    # exactly like success. Whichever template is in use is re-copied, so a
    # cloud device is not quietly switched back to the local one.
    #
    # The application may not write that file itself — it is root-owned because
    # compose executes it. It names a verb and the privileged helper copies from
    # /usr/lib/boneio/trusted, which is why this is two calls, not a file write.
    # Which template, asked of the file and not of the configuration. A device
    # whose cloud registration never completed has cloud enabled in config and
    # the local template on disk, and switching it to the cloud one would hand
    # Caddy an init script whose certificates are not there.
    refresh = (
        containers.apply_cloud_template
        if await loop.run_in_executor(None, containers.cloud_template_is_live)
        else containers.remove_cloud_template
    )
    outcome = await loop.run_in_executor(None, refresh)
    if not outcome.ok:
        return (
            f"port {now} is saved, but the proxy still forwards to the old one: "
            f"{outcome.error or 'the compose template could not be refreshed'}"
        )

    outcome = await loop.run_in_executor(None, containers.start_caddy)
    if not outcome.ok:
        return f"the proxy did not come back up on port {now}: {outcome.error or 'unknown reason'}"
    return f"the proxy now forwards to port {now}"


async def _apply_cloud_toggle(app_state, previous: object, current: object) -> str | None:
    """Start or stop cloud registration to match what was just saved.

    Args:
        app_state: Application state, for the live ConfigHelper.
        previous: The ``web`` section before the save.
        current: The ``web`` section after it.

    Returns:
        What happened, or None when the toggle did not move.
    """
    was, now = _cloud_enabled(previous), _cloud_enabled(current)
    if was == now:
        return None

    helper = getattr(getattr(app_state, "manager", None), "config_helper", None)
    if helper is None:
        return None

    try:
        # Imported here, not at the top: cloud registration pulls in aiohttp
        # and the runner defers it for the same reason — a device with the
        # feature switched off should not pay for the import. This is the only
        # place in this module that needs it, and only when the toggle moves.
        from boneio.core.cloud import set_enabled

        return await set_enabled(helper, now)
    except Exception as err:  # noqa: BLE001
        # The setting is already written, so the next start will honour it.
        # Failing the save would suggest otherwise.
        _LOGGER.error("Could not apply the cloud registration change now: %s", err)
        return "unavailable"
    finally:
        # The native API's pairing answer depends on cloud registration. Not
        # imported here: with the API off it is not loaded and has nothing kept.
        native = sys.modules.get("boneio.webui.routes.native_api")
        if native is not None:
            native.forget_pairing()



# Every configuration section is a snake_case key. The route below writes
# whatever name it is given into config.yaml, so a path that is not one — an
# endpoint registered after it, like /config/quick-action — would otherwise be
# stored as a section of that name instead of reaching its own handler.
_SECTION_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


async def _stored_section(section: str) -> list | None:
    """The section as the files hold it now, or as last known when they do not load; None when it cannot say."""
    helper = None
    try:
        helper = _get_app_state().manager.config_helper
        loop = asyncio.get_running_loop()
        stored = await loop.run_in_executor(None, helper.get_section, section)
    except Exception as err:  # noqa: BLE001 - a missing baseline only skips a check
        _LOGGER.warning("Could not read stored %s: %s", section, err)
        known = getattr(helper, "last_known", None)
        if not isinstance(known, dict):
            return None
        stored = known.get(section)
    return stored if isinstance(stored, list) else []


async def _stored_boneio() -> dict | None:
    """The stored ``boneio`` section, which names the board; None if unknown."""
    try:
        stored = (await known_config())[0].get("boneio")
    except Exception as err:  # noqa: BLE001 - without it only the board mapping goes unchecked
        _LOGGER.warning("Could not read stored boneio section: %s", err)
        return None
    return stored if isinstance(stored, dict) else None


def _facade_trigger_errors(schedules: list) -> list[str]:
    """A schedule waiting for the Sun on a window needs a cover that knows its facade."""
    from boneio.core.utils.sun import FACADE_EVENTS

    covers = getattr(_get_app_state().manager, "covers", None)
    errors = []
    for index, entry in enumerate(schedules):
        trigger = entry.get("trigger") if isinstance(entry, dict) else None
        if not isinstance(trigger, dict) or trigger.get("event") not in FACADE_EVENTS or not trigger.get("cover"):
            continue
        cover = covers.get_cover(trigger["cover"]) if covers else None
        if cover is None:
            errors.append(f"schedule[{index}].trigger.cover: there is no cover '{trigger['cover']}'.")
        elif getattr(cover, "facade_azimuth", None) is None:
            errors.append(
                f"schedule[{index}].trigger.cover: cover '{trigger['cover']}' has no facade_azimuth, "
                "so the controller cannot tell when the Sun reaches its window."
            )
    return errors


async def _modbus_bus_errors(section: str, data: list) -> list[str]:
    """Devices must stay on the bus they name; skipped when the other section is unreadable."""
    # Raw panel JSON: the models report malformed entries, this only skips them.
    buses_of = lambda items: [b for b in items if isinstance(b, dict) and isinstance(b.get("id"), str)]  # noqa: E731
    devices_of = lambda items: [d for d in items if isinstance(d, dict)]  # noqa: E731
    if section == "modbus_devices":
        buses = await _stored_section("modbus")
        return [] if buses is None else bus_reference_errors(devices_of(data), buses_of(buses))
    old, devices = await _stored_section("modbus"), await _stored_section("modbus_devices")
    if old is None or devices is None:
        return []
    return bus_change_errors(buses_of(old), buses_of(data), devices_of(devices))


async def _area_errors(section: str, data: list) -> list[str]:
    """Entries that would name an area the ``areas`` section does not have after this save.

    Saving ``areas`` checks every section that uses areas; saving one of those
    checks its own entries. Skipped when the other sections are unreadable.
    """
    names = AREA_SECTIONS if section == "areas" else ("areas",)
    stored = {name: await _stored_section(name) for name in names}
    if any(value is None for value in stored.values()):
        return []
    return dangling_area_errors({**stored, section: data}, AREA_SECTIONS if section == "areas" else (section,))


def _controller_topics() -> list[str]:
    """The topics this controller publishes under: its own and HA discovery's."""
    helper = getattr(getattr(_get_app_state(), "manager", None), "config_helper", None)
    topics = (getattr(helper, "topic_prefix", None), getattr(helper, "ha_discovery_prefix", None))
    return [topic for topic in topics if isinstance(topic, str)]


def _controller_serials() -> list[str]:
    """This controller's serials: the one it goes by and, under an override, its real one."""
    helper = getattr(getattr(_get_app_state(), "manager", None), "config_helper", None)
    serials = (getattr(helper, "serial_number", None), getattr(helper, "real_serial", None))
    return [serial for serial in serials if isinstance(serial, str) and serial != "blk_unknown"]


async def _cover_group_id_errors(covers: list) -> list[str]:
    """A cover may not take the id of a stored cover group: both answer to the same topics.

    Covers and groups are keyed without accents, so ids are compared that way.
    """
    from boneio.core.utils import strip_accents

    groups = await _stored_section("cover_group")
    taken = {strip_accents(str(g["id"])) for g in groups or [] if isinstance(g, dict) and g.get("id")}
    return [
        f"cover[{index}].id: '{cover['id']}' is already the id of a cover group"
        for index, cover in enumerate(covers)
        if isinstance(cover, dict) and cover.get("id") and strip_accents(str(cover["id"])) in taken
    ]


async def _section_errors(section: str, data: dict | list) -> list[str]:
    """Why a save of this section would be refused; empty when it would not.

    Stale fields left in event and binary_sensor actions are cleaned in place,
    as the save has always done before writing.
    """
    errors: list[str] = []
    stored = None
    if section in ("event", "binary_sensor", "remote_inputs", "threshold") and isinstance(data, list):
        stored = await _stored_section(section)
    if section in ("event", "binary_sensor", "threshold") and isinstance(data, list):
        # A sun condition on a device with no coordinates fails open at
        # runtime, so the action keeps firing and nothing looks broken. Save
        # time is the only point where it is visible.
        has_location = bool((await known_config())[0].get("location"))
        errors += _validate_section_actions(section, data, has_location=has_location)
        if has_long_bounce_time(data):
            errors += validate_bounce_times(data, stored)
    if stored is not None:
        # Without the stored section every old dangling target would look
        # new, so the check is skipped rather than made stricter.
        errors += unknown_targets(section, data, stored, target_check(_get_app_state().manager))
        errors += hold_limit_errors(section, data, stored)

    def is_buzzer(output_id: str) -> bool | None:
        return buzzer_check(_get_app_state().manager)(output_id)

    if melody_errors(section, data, [], is_buzzer):
        # As with targets: one stored already passes, an unreadable stored section is no reason to be stricter.
        before = await _stored_section(section) if stored is None else stored
        errors += [] if before is None else melody_errors(section, data, before, is_buzzer)

    if section in ENTRY_ID_SECTIONS and isinstance(data, list):
        # As with targets: unreadable stored section, no check rather than a stricter one.
        current = await _stored_section(section) if stored is None else stored
        if current is not None:
            errors += duplicate_entry_errors(section, data, current)

    if section == "cover_group" and isinstance(data, list):
        # As with targets: unreadable stored section, no check rather than a stricter one.
        stored_groups = await _stored_section(section)
        if stored_groups is not None:
            errors += unknown_cover_group_members(data, stored_groups, _get_app_state().manager)

    if section == "cover" and isinstance(data, list):
        errors += await _cover_group_id_errors(data)

    if section == "schedule" and isinstance(data, list):
        errors += _facade_trigger_errors(data)

    if section == "remote_devices" and isinstance(data, list):
        errors += zigbee2mqtt_topic_errors(data, _controller_topics())
        errors += boneio_api_serial_errors(data, _controller_serials())

    if section in ("modbus", "modbus_devices") and isinstance(data, list):
        errors += await _modbus_bus_errors(section, data)

    if (section == "areas" or section in AREA_SECTIONS) and isinstance(data, list):
        errors += await _area_errors(section, data)

    if section == "lox_udp" and isinstance(data, dict) and data.get("enabled"):
        host = str(data.get("host", "")).strip()
        ipv4_re = r"^((25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\.){3}(25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)$"
        hostname_re = r"^([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)*[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$"
        if not host or (not re.match(ipv4_re, host) and not re.match(hostname_re, host)):
            errors.append(f"Invalid host: '{host}'. Use an IPv4 address or hostname.")
    return errors


async def alarm_output_errors(section: str, data: dict | list) -> list[str]:
    """Why a section that passed its checks is not a key's to save or propose: see :mod:`boneio.webui.alarm_outputs`."""
    config, _ = await known_config()
    return await asyncio.to_thread(alarm_outputs.errors, section, data, config, _get_app_state().manager)


async def files_stamp() -> str | None:
    """What the files hold now, for :func:`still_a_keys`; taken before the change is checked."""
    return await asyncio.to_thread(config_stamp, _get_app_state().yaml_config_file)


class ChangedMeanwhile(HTTPException):
    """The files changed after a key's change was checked, and as they are now it is not a key's to make."""


def still_a_keys(stamp: str | None, sections: dict[str, Callable[[Any], Any]], write: Callable[[], Any]) -> Any:
    """Write what a key changes, unless an alarm was given the outputs since it was checked; not on the event loop.

    No other writer comes between the question and the write.

    Args:
        stamp: :func:`files_stamp` from before the check; the same files are not asked again.
        sections: What each section will be, made from what it is now.
        write: Writes them.

    Raises:
        ChangedMeanwhile: 422 as the check itself; nothing is written.
    """
    with CONFIG_WRITE_LOCK:
        if stamp is None or config_stamp(_get_app_state().yaml_config_file) != stamp:
            config = api_shape(_read_config())
            for section, made in sections.items():
                if errors := alarm_outputs.errors(section, made(config.get(section)), config, _get_app_state().manager):
                    raise ChangedMeanwhile(422, refused_save(section, [
                        *errors, "The configuration was changed while this was being saved: read it again and decide on "
                                 "what it holds now."]).detail)
        return write()


def refused_save(section: str, errors: list[str]) -> HTTPException:
    """The refusal of a section with every reason."""
    return HTTPException(
        status_code=422, detail={"message": f"Invalid {section} configuration", "errors": errors})


@router.post("/config/{section}/validate")
async def validate_section_content(section: str, data: dict | list = Body(...), request: Request = None):  # type: ignore[assignment]
    """Whether a section would be saved, and every reason it would not.

    Runs the save's own checks and the schema the file is loaded with, on a
    copy; for an API key also what is closed to one. Nothing is written and
    nothing is reloaded.
    """
    if not _SECTION_NAME.match(section):
        raise HTTPException(status_code=404, detail=f"Not a configuration section: '{section}'")
    # Both build new containers: the checks below may not touch what was posted.
    data = _strip_empty_strings_deep(plain_time_periods(data))

    errors = await check_section(section, data)
    if not errors and getattr(getattr(request, "state", None), "api_key", None) is not None:
        errors = await alarm_output_errors(section, data)
    return {"valid": not errors, "errors": errors}


def _refuse_unless_permitted(key, section: str, stored: object, data: object) -> None:
    """403 unless the key's permissions let it make this save; nothing is written or backed up first.

    ``stored`` is shaped as the API serves it, so an entry without an ``id``
    in the file pairs with the one an agent sends back with its id filled in.
    Outputs are the exception: their served ids are taken off ``data`` before
    this (see :func:`_without_served_ids`), so they are compared as stored.
    """
    if stored is None:
        old = None
    elif section == "output":
        old = stored
    else:
        old = api_shape({section: stored}).get(section)
    refuse_changes(key, section, old, data)


def refuse_changes(key, section: str, old: object, new: object) -> None:
    """403 unless the key's permissions let it turn ``old`` into ``new``, both in the same shape."""
    gap = client_permissions.missing(key, client_permissions.changed_actions(section, old, new))
    if gap:
        raise HTTPException(status_code=403, detail=client_permissions.refusal_text(key, gap))


async def check_section(section: str, data: dict | list) -> list[str]:
    """Every reason a save of this section would be refused: the save's own checks, then the file's schema.

    Like :func:`_section_errors`, it cleans stale action fields in ``data``.
    """
    try:
        json.dumps(data, ensure_ascii=False, default=str).encode()
    except UnicodeEncodeError:
        return [f"{section}: a text holds half of a character (a lone surrogate)"]
    malformed = None
    try:
        errors = await _section_errors(section, data)
    except (AttributeError, KeyError, TypeError) as err:
        # A value of the wrong kind where these look for a list or a block: the schema says which.
        errors, malformed = [], err
    errors += await asyncio.to_thread(validate_section, section, data, await _stored_boneio())
    if malformed is not None and not errors:
        raise malformed
    return errors


async def back_up_for(key, section: str) -> None:
    """Make a way back before an API key saves ``section``: nobody looked at the change before it is written.

    Raises:
        HTTPException: 503 when the backup could not be made.
    """
    # Imported here: config_backups builds on this module.
    from boneio.webui.routes.config_backups import restore_point

    if not await restore_point(f"before API key '{key.name}' saves '{section}'"):
        raise HTTPException(
            status_code=503,
            detail="Could not back up the configuration first, so nothing was saved.",
        )


def running_section(section: str, known: dict) -> object:
    """The section as the application works on it, which a file edited by hand is not yet; else as in ``known``."""
    helper = _get_app_state().manager.config_helper
    return (helper.get_config() if helper.config_in_memory else known).get(section)


async def finish_save(
    section: str,
    data: dict | list,
    previous: object,
    request: Request | None,
    result: dict,
    needs_restart: bool | None = None,
) -> dict:
    """What every save of a section does once it is in the file; ``result`` with what the answer says of it.

    Args:
        section: The section saved.
        data: The section as it is now.
        previous: :func:`running_section` from before the save.
        request: The request that saved it.
        result: The answer so far.
        needs_restart: Whether the change waits for a restart; None when the
            section alone decides.
    """
    helper = _get_app_state().manager.config_helper
    if needs_restart is None:
        needs_restart = section in RESTART_REQUIRED_SECTIONS
    if needs_restart and helper.back_as_running(section, data) is True:
        pass  # put back as it was: what runs is what is stored
    elif needs_restart:
        helper.set_restart_required(section, running=previous)
        result["restart_required"] = True
        result["restart_required_sections"] = helper.restart_required_sections
    # Whether any section still waits for a restart, so the panel can take its notice down.
    result["restart_pending"] = helper.restart_required is True

    if section == "modbus_devices" and isinstance(data, list):
        try:
            _apply_entity_labels_to_coordinators(_get_app_state().manager, data)
        except Exception as e:
            _LOGGER.warning("Failed to hot-apply entity labels: %s", e)

    if section in RESTART_REQUIRED_SECTIONS:
        # Whoever saved it reloads nothing, so no reload tells of it.
        await tell_stored([section])
    key = getattr(getattr(request, "state", None), "api_key", None)
    if key is not None:
        security_events.emit(
            "config_saved_by_key",
            username=key.owner,
            client=getattr(getattr(request, "client", None), "host", None),
            where=f"'{section}' by '{key.name}'",
        )
    return result


@router.put("/config/{section}")
async def update_section_content(section: str, data: dict | list = Body(...), request: Request = None):  # type: ignore[assignment]
    """Update content of a configuration section."""
    return await save_section(section, data, request)


async def save_section(section: str, data: dict | list, request: Request | None = None, by_key: bool = False) -> dict:
    """Save a whole section; nothing is reloaded.

    Args:
        by_key: What is saved is a key's, whoever saves it: what an alarm
            turns on is closed to it. A key that saves is one.
    """
    if not _SECTION_NAME.match(section):
        raise HTTPException(status_code=404, detail=f"Not a configuration section: '{section}'")
    if section in ACCESS_SECTIONS:
        # Whoever holds a session for weeks must not widen who may reach the controller.
        require_fresh_password(request)
    # The client was shown a placeholder instead of each configured secret, and
    # posts the whole section back. Anything still carrying the placeholder is
    # resolved from what is stored, so saving an unrelated field cannot
    # overwrite a password with the mask that stood in for it.
    key = getattr(getattr(request, "state", None), "api_key", None)
    by_key = by_key or key is not None
    stamp = await files_stamp() if by_key else None
    current, unreadable = await known_config()
    try:
        data = restore_secrets(data, current.get(section))
    except Exception as err:  # noqa: BLE001 - a save must not fail over this
        _LOGGER.warning("Could not resolve masked secrets for %s: %s", section, err)
    # A duration posted as the dict a TimePeriod JSON-encodes to is written as
    # its string; the dict would stop config.yaml from loading.
    data = plain_time_periods(data)

    # Outputs are compared with the file: the served shape gives an output
    # with no id one the file never had.
    stored = current.get(section)
    if section == "output":
        if unreadable:
            raw = _get_app_state().manager.config_helper.last_known
        else:
            raw = await asyncio.to_thread(load_yaml_file, _get_app_state().yaml_config_file) or {}
        stored = raw.get(section)
        data = _without_served_ids(stored, data)

    if key is not None:
        _refuse_unless_permitted(key, section, stored, data)

    if section in config_models.SECTIONS:
        # The model is quick enough for every save.
        errors = await check_section(section, data)
    else:
        errors = await _section_errors(section, data)
    if by_key and not errors:
        errors = await alarm_output_errors(section, data)
    if errors:
        raise refused_save(section, errors)

    if key is not None:
        await back_up_for(key, section)

    if section in ("event", "binary_sensor") and isinstance(data, list):
        # gpio_mode left the schema in 1.6; drop it from older configs on save.
        for entry in data:
            entry.pop("gpio_mode", None)

    if section == "web":
        # It reads the compose .env: off the event loop.
        await asyncio.to_thread(_check_web_port_free, current.get(section), data)

    # Strip empty string values from data, which no coercion can read
    # (e.g. bounce_time: '' instead of being omitted).
    data = _strip_empty_strings_deep(data)

    # Captured before the write: the cloud toggle is acted on rather than
    # merely stored, and afterwards there is nothing left to compare against.
    previous_section = running_section(section, current)

    # Before the write, and outside the try below: that one turns every
    # exception into a 500, and this refusal has a reason worth reading.
    if section == "web":
        await _guard_expose_change(previous_section, data)

    try:
        t_route_start = time.perf_counter()
        app_state = _get_app_state()

        loop = asyncio.get_running_loop()
        write = functools.partial(update_config_section, app_state.yaml_config_file, section, data)
        if by_key:
            write = functools.partial(still_a_keys, stamp, {section: lambda _: data}, write)
        result = await loop.run_in_executor(None, write)
        t_after_executor = time.perf_counter()
        _LOGGER.info(
            "[ROUTE] run_in_executor took %.3fs for section='%s'",
            t_after_executor - t_route_start, section,
        )

        if result["status"] == "error":
            raise ConfigurationException(result["message"], reason=result.get("reason"))

        invalidate_config_cache(section=section, section_data=data)

        cloud_outcome = None
        mqtt_outcome = None
        if section == "mqtt":
            mqtt_outcome = await _apply_mqtt_credentials(
                app_state, previous_section, data
            )
            if mqtt_outcome:
                result["mqtt"] = mqtt_outcome
        if section == "web":
            cloud_outcome = await _apply_cloud_toggle(
                app_state, previous_section, data
            )
            if cloud_outcome:
                result["cloud"] = cloud_outcome
            proxy_outcome = await _apply_web_port_change(previous_section, data)
            if proxy_outcome:
                result["proxy"] = proxy_outcome

        # A restart is what the other settings in this section need; the cloud
        # toggle now takes effect where it is made. Asking for one anyway would
        # tell somebody their device is half-configured when it is not.
        needs_restart = section in RESTART_REQUIRED_SECTIONS and not (
            section == "web"
            and cloud_outcome in ("started", "stopped")
            and not _web_changed_apart_from_cloud(previous_section, data)
        )
        # Same shape for the broker credentials: they are adopted where the
        # change is made, so asking for a restart on top of that would tell
        # somebody their device is half-configured when it is not.
        if section == "mqtt" and mqtt_outcome == "reconnecting":
            needs_restart = _mqtt_changed_apart_from_credentials(
                previous_section, data
            )
        await finish_save(section, data, previous_section, request, result, needs_restart)
        _LOGGER.info(
            "[ROUTE] total PUT /config/%s took %.3fs",
            section, time.perf_counter() - t_route_start,
        )
        return result

    except HTTPException:
        raise
    except Exception as e:
        _LOGGER.error(f"Error saving section '{section}': {str(e)}")
        raise ReasonError("Error saving section", e) from e


#: Sections the panel adds entries to one at a time, from the remote devices.
APPENDABLE_SECTIONS = ("remote_outputs", "remote_inputs")


class _EntryClash(Exception):
    def __init__(self, entry_id: str) -> None:
        super().__init__(entry_id)
        self.entry_id = entry_id


class _EntriesRefused(Exception):
    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


@router.post("/config/{section}/append")
async def append_section_entries(
    section: str,
    entries: list[dict] = Body(...),
    request: Request = None,  # type: ignore[assignment]
):
    """Add entries at the end of remote_outputs or remote_inputs and apply them.

    The section is read from the file, not from the running config, and
    written back under the write lock: entries already there stay as they
    are, and a save from elsewhere in between is not lost. An entry already
    there as it is (same id, same entity) is skipped; one whose id or entity
    is taken by another entry, in the file or in this request, refuses the
    whole append. The reload failing is
    not an error: the file is written, ``reloaded`` says whether the
    controller runs it, and so do ``applied`` and ``not_applied`` (see
    :func:`outcome`).

    Raises:
        HTTPException: 404 for another section; 409 with code
            ``entry_clash`` and the entry's id for a clash; 422 when the
            section would not validate; 500 when it could not be written.
    """
    if section not in APPENDABLE_SECTIONS:
        raise HTTPException(status_code=404, detail=f"Entries are not appended to '{section}'")
    entries = _strip_empty_strings_deep(plain_time_periods(entries))
    key = "output_id" if section == "remote_outputs" else "input_id"
    boneio = await _stored_boneio()

    def target(entry: dict) -> tuple[str, str, str]:
        return str(entry.get("device_id")), str(entry.get(key)), entry_scope(section, entry)

    def claim(entry: dict) -> tuple[str, str]:
        return entry_scope(section, entry), entry_id(section, entry)

    def append(config: dict) -> tuple[str | None, None]:
        current = [e for e in config.get(section) or [] if isinstance(e, dict)]
        ids = {claim(c) for c in current if entry_id(section, c)}
        targets = {target(c) for c in current}
        fresh: list[dict] = []
        for entry in entries:
            if any(c.get("id") == entry.get("id") and target(c) == target(entry) for c in [*current, *fresh]):
                continue
            if claim(entry) in ids or target(entry) in targets:
                raise _EntryClash(entry_id(section, entry))
            fresh.append(entry)
            if entry_id(section, entry):
                ids.add(claim(entry))
            targets.add(target(entry))
        if not fresh:
            return None, None
        appended = [*(config.get(section) or []), *fresh]
        errors = (validate_section(section, appended, boneio) + hold_limit_errors(section, appended, current)
                  + melody_errors(section, appended, current, buzzer_check(_get_app_state().manager)))
        if errors:
            raise _EntriesRefused(errors)
        config[section] = appended
        return section, None

    try:
        written, _, _ = await asyncio.to_thread(edit_config_section, _get_app_state().yaml_config_file, append)
    except _EntryClash as clash:
        raise HTTPException(
            status_code=409,
            detail={"code": "entry_clash", "id": clash.entry_id,
                    "message": f"'{clash.entry_id}' or its entity is already in {section}"},
        ) from None
    except _EntriesRefused as refused:
        raise HTTPException(
            status_code=422, detail={"message": f"Invalid {section} configuration", "errors": refused.errors}
        ) from None
    except Exception as err:  # noqa: BLE001 - nothing was written; say why
        _LOGGER.error("Could not append to %s: %s", section, err)
        raise ReasonError("Error saving section", err) from err
    if written is None:
        return {"written": False, "reloaded": True, "applied": True}
    invalidate_config_cache()
    cleared: list[str] = []
    not_applied = await reload_after_save([section], request, cleared)
    return {"written": True, "reloaded": not not_applied, **outcome(not_applied, cleared)}


async def _announce_reload(sections: list[str], done: bool) -> None:
    """Tell every open panel that a reload of ``sections`` starts, or is done. Never raises."""
    from boneio.models.events import ConfigReloadEvent

    try:
        if _websocket_manager:
            await _websocket_manager.broadcast(ConfigReloadEvent(sections=sections, done=done).model_dump())
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Could not tell the panel that %s changed: %s", ", ".join(sections), err)


async def tell_stored(sections: list[str]) -> None:
    """Tell every open panel that these sections of the files are new, though nothing that runs changed. Never raises.

    For a change that no reload follows. The same message as at the start of
    a reload: a panel reads the sections again, so that it does not save what
    it has from before, and leaves what it shows of the devices alone.
    """
    await _announce_reload(sections, done=False)


async def _push_states(manager: Manager) -> None:
    """Send every open panel the state of every entity. Never raises."""
    if _broadcast_states is not None:
        try:
            await _broadcast_states(manager)
        except Exception as err:  # noqa: BLE001
            # The configuration is already changed. Failing the request
            # here would report a save that actually succeeded as broken.
            _LOGGER.warning("Could not push new states to the panel: %s", err)


async def tell_panels(sections: list[str]) -> None:
    """Tell every open panel that ``sections`` changed, then send it the states to show again. Never raises.

    Once a reload of them is done, or for a change that needed none: the
    panels read the lists of devices at once, and those are not all there
    while a reload replaces them.
    """
    await _announce_reload(sections, done=True)
    if _app_state is not None:
        await _push_states(_app_state.manager)


async def _reload(sections: list[str] | None) -> dict:
    """Reload ``sections`` with every open panel told; the manager's result."""
    try:
        # The configuration they read is new from here on: a save from
        # one that shows the old one would undo the change.
        await _announce_reload(sections or ["all"], done=False)
        return await _get_app_state().manager.reload_config(reload_sections=sections)
    finally:
        # A reload that failed, too: the files changed, and part of what
        # runs may have. Shielded: so may it when nobody waits any more.
        await asyncio.shield(tell_panels(sections or ["all"]))


def _for_readers(failed: list[dict]) -> list[dict]:
    """``failed_sections`` with each reason as a reader is told it (see :class:`Reason`)."""
    return [{**entry, "error": as_reason(entry["error"]).told()} for entry in failed]


@router.post("/config/reload")
async def reload_configuration(
    sections: list[str] | None = Body(None, description="Optional list of sections to reload"),
    request: Request = None,  # type: ignore[assignment]
):
    """Reload configuration from file.

    A section with one entry that cannot work is in ``failed_sections`` with
    the reason, though the rest of it is live. When nothing asked for was
    reloaded whole, that is a 500 with the same reasons.
    """
    try:
        result = await _reload(sections)
        failed = result.get("failed_sections") if result.get("status") in ("error", "partial") else None
        if failed:
            told = _for_readers(failed)
            if result["status"] == "partial":
                return result if _is_administrator(request) else {**result, "failed_sections": told}
            raise ReasonError("Reload", ConfigurationException(listed(told), reason=listed(failed)),
                              result.get("cleared_sections"))
        if result.get("status") == "error":
            # Fixed words, or the place in the files that does not load.
            message = result.get("message", "Failed to reload configuration")
            raise ReasonError("Reload", ConfigurationException(message, reason=result.get("reason")))
        return result

    except HTTPException:
        raise
    except Exception as e:
        _LOGGER.error(f"Error reloading config: {str(e)}", exc_info=True)
        why = reason_of(e)
        raise ReasonError("Error reloading config", ConfigurationException(why.for_readers, reason=why)) from e


async def reload_after_save(
    sections: list[str], request: Request | None = None, cleared: list[str] | None = None
) -> list[dict]:
    """Apply ``sections``, which are stored already; what is not applied, as ``[{"section", "error"}]``.

    Never raises for a reload that failed: the change is stored either way,
    and an error would say that it is not. The reasons are those a reader is
    told unless ``request`` is an administrator's. ``cleared`` gets the
    sections the reload put right beside them, for :func:`outcome`.
    """
    try:
        result = await _reload(sections)
        if cleared is not None:
            cleared += result.get("cleared_sections") or []
    except Exception as err:  # noqa: BLE001
        _LOGGER.error("Saved, not applied: %s: %s", ", ".join(sections), err, exc_info=True)
        failed = [{"section": section, "error": reason_of(err)} for section in sections]
    else:
        if result.get("status") not in ("error", "partial"):
            return []
        failed = result.get("failed_sections") or []
        if not failed:
            # The files do not load. For a reader ``message`` names the place.
            told = result.get("message") or HIDDEN
            why = Reason(result.get("reason") or told, told)
            failed = [{"section": section, "error": why} for section in sections]
    return failed if _is_administrator(request) else _for_readers(failed)


async def apply_saved(section: str, saved: dict, request: Request | None) -> dict:
    """Apply a section a save answered ``saved`` for; :func:`outcome` of it, or nothing when ``saved`` says it."""
    if "applied" in saved:
        return {}  # nothing was written
    if saved.get("restart_required"):
        return outcome([{"section": section, "error": NEEDS_RESTART}])
    if section in RESTART_REQUIRED_SECTIONS:
        return outcome([])  # what runs is what is stored: put back so, or adopted by the save
    cleared: list[str] = []
    return outcome(await reload_after_save([section], request, cleared), cleared)


async def standing(section: str) -> dict:
    """:func:`outcome` for a save that had nothing to write; nothing when a reload has to say it.

    That is when the last reload did not apply the section, or the application
    works on something else than the file holds.
    """
    manager = _get_app_state().manager
    helper = manager.config_helper
    if section in RESTART_REQUIRED_SECTIONS:
        waits = section in helper.restart_required_sections or not await asyncio.to_thread(_runs_as_stored, section)
        return outcome([{"section": section, "error": NEEDS_RESTART}] if waits else [])
    failed = manager.failed_reloads
    name = RELOADED_AS.get(section, section)
    if name in failed or section in failed or not await asyncio.to_thread(_runs_as_stored, section):
        return {}
    return outcome([])


def _runs_as_stored(section: str) -> bool:
    """Whether the application works on the section as the files hold it now."""
    helper = _get_app_state().manager.config_helper
    return same_section(section, helper.cached_section(section), helper.get_section(section))


def _is_administrator(request: Request | None) -> bool:
    """Whether the answer goes to somebody known to read the secrets."""
    return request is not None and not reads_only(request)


def listed(failed: list[dict]) -> str:
    """The sections and their reasons in one line."""
    return "; ".join(f"{entry['section']}: {entry['error']}" for entry in failed)


def outcome(not_applied: list[dict], cleared: list[str] | None = None) -> dict:
    """What an answer to a save says of :func:`reload_after_save`'s result."""
    said: dict[str, Any] = {"applied": False, "not_applied": not_applied} if not_applied else {"applied": True}
    return said | ({"cleared_sections": cleared} if cleared else {})


@router.get("/config/checksum")
async def get_config_checksum():
    """Return SHA256 checksum of all YAML configuration files."""
    return await asyncio.to_thread(_config_checksum)

"""System routes for BoneIO Web UI (logs, restart, version)."""

from __future__ import annotations

import asyncio
import glob
import logging
import os
from pathlib import Path

from boneio.core import system_ops
import re
import secrets
import subprocess
import time
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from boneio.webui.sudo_rate_limiter import (
    SUDO_AUTH_FAILED_RESPONSE,
    SUDO_RATE_LIMITED_RESPONSE,
    sudo_rate_limiter,
)

from boneio.core.config import ConfigHelper
from boneio.core.config.secret_masking import collect_secrets, scrub_text
from boneio.core.config.yaml_util import (
    load_config_from_file,
    update_yaml_field,
)
from boneio.core.config.write_lock import CONFIG_WRITE_LOCK
from boneio.core.state.manager import StateManager, state_file_path
from boneio.core.utils import overlay as overlay_util
from boneio.exceptions import ConfigurationException
from boneio.models.logs import LogEntry, LogsResponse
from boneio.version import __version__
from boneio.webui.routes.config_core import reads_only
from boneio.webui.routes.onboarding import get_configured_before, pending_board_revision
from boneio.webui.middleware.auth import (
    get_user_store,
    is_anonymous_allowed,
    is_auth_required,
)
from boneio.webui.services.logs import (
    get_standalone_logs,
    get_systemd_logs,
    is_running_as_service,
)

_LOGGER = logging.getLogger(__name__)

def _invalidate_sun(reason: str) -> None:
    """Drop cached sun times after the clock or the zone moved under them.

    Anchors are cached per (local date, timezone). Changing the zone without
    this leaves the provider answering with the old one until a restart —
    sunset an hour out, and every sun schedule with it.

    Never fatal: the timezone was already changed by the time this runs, and
    failing the request afterwards would report a success as an error.
    """
    try:
        from boneio.webui.app import get_manager as _app_manager

        manager = _app_manager()
        if manager is not None and getattr(manager, "sun", None) is not None:
            manager.sun.invalidate()
            _LOGGER.info("Sun times recomputed: %s", reason)
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Could not refresh sun times after %s: %s", reason, err)


router = APIRouter(prefix="/api", tags=["system"])

# These will be set by app initialization
_app_state = None
_config_helper_getter = None


def set_app_state(app_state):
    """Set app state reference for accessing web_server and yaml_config_file."""
    global _app_state
    _app_state = app_state


def states_of(config_file: str) -> StateManager:
    """The states of the configuration ``config_file``, to start over, back up or restore.

    The running manager's, which would otherwise save them again at the
    restart; without one, the file itself. Call on the event loop.

    Args:
        config_file: Path to config.yaml.
    """
    manager = getattr(_app_state, "manager", None)
    return manager.state_manager if manager is not None else StateManager(state_file_path(config_file))


def set_config_helper_getter(getter):
    """Set config helper getter function."""
    global _config_helper_getter
    _config_helper_getter = getter


def get_config_helper():
    """Get config helper instance."""
    if _config_helper_getter:
        return _config_helper_getter()
    raise NotImplementedError("Config helper not initialized")


@router.get("/logs")
async def get_logs(
    limit: int = 200,
    before: str | None = None,
    priority: str | None = None,
    since: str | None = None,
    until: str | None = None,
    grep: str | None = None,
) -> LogsResponse:
    """
    Get logs with cursor-based pagination and optional filtering.
    
    Args:
        limit: Maximum number of log entries to return.
        before: Timestamp cursor — return entries older than this.
        priority: Log level filter (systemd only, e.g. '3' for err, '0..4' for range).
        since: Start of date range filter (ISO or microsecond timestamp).
        until: End of date range filter (ISO or microsecond timestamp).
        grep: Text search filter (case-insensitive substring match).
        
    Returns:
        LogsResponse with list of log entries, has_more flag, and source.
    """
    try:
        if is_running_as_service():
            log_entries, has_more = await get_systemd_logs(
                limit, before, priority, since, until, grep
            )
            if log_entries:
                return LogsResponse(
                    logs=_scrub_log_entries(log_entries),
                    has_more=has_more,
                    source="systemd",
                )

        log_entries, has_more = get_standalone_logs(limit, before, since, until, grep)
        if log_entries:
            return LogsResponse(
                logs=_scrub_log_entries(log_entries),
                has_more=has_more,
                source="standalone",
            )

        return LogsResponse(
            logs=[
                LogEntry(
                    timestamp=datetime.now().isoformat(),
                    message="No logs available. Please check if logging is properly configured.",
                    level="4",
                )
            ]
        )

    except Exception as e:
        _LOGGER.warning("Error fetching logs: %s", e)
        raise HTTPException(status_code=500, detail=str(e)) from e



def _scrub_log_entries(entries: list) -> list:
    """Remove configured secrets from log messages.

    A password reaches the journal whenever something logs a connection string
    or a traceback that happens to carry one, and the log viewer is readable by
    any signed-in account. The values are known from the configuration, so they
    can be taken out on the way to the client.

    Never raises: an unreadable configuration must not cost the operator their
    logs, which are often what they came for. That tolerance hid a defect for
    a release — the helper was called by a name that does not exist here, so
    every call raised NameError, was swallowed, and the logs went out
    unscrubbed. The failure is logged at warning level now: silence is what
    let it pass.

    Args:
        entries: Log entries as returned by the log services.

    Returns:
        The same entries with secret values replaced.
    """
    try:
        config = get_config_helper().get_config()
        secrets = collect_secrets(config)
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Could not collect secrets for log scrubbing: %s", err)
        return entries

    if not secrets:
        return entries

    for entry in entries:
        message = getattr(entry, "message", None)
        if isinstance(message, str):
            entry.message = scrub_text(message, secrets)
        elif isinstance(entry, dict) and isinstance(entry.get("message"), str):
            entry["message"] = scrub_text(entry["message"], secrets)
    return entries


@router.post("/restart")
async def restart_service(background_tasks: BackgroundTasks):
    """Restart the BoneIO service.

    Waits for a config save in progress to finish before restarting, so no
    file is left half written.

    Returns:
        Status response indicating if restart was initiated.
    """
    if not is_running_as_service():
        return {"status": "not available"}

    async def shutdown_and_restart():
        if _app_state and _app_state.web_server:
            # The exit below writes nothing: without this line a restart
            # from the panel reads in the journal like a crash nobody saw.
            _LOGGER.info("Restarting on a request from the panel or the API")
            await asyncio.sleep(0.1)
            # Held, never released: every save takes it, so none is cut off
            # halfway and none starts after this point.
            await asyncio.to_thread(CONFIG_WRITE_LOCK.acquire)
            _app_state.manager.save_before_exit()
            os._exit(0)

    background_tasks.add_task(shutdown_and_restart)
    return {"status": "success"}


def _may_see_serial(request: Request) -> bool:
    """Whether this caller should be told the device's serial number.

    /api/version and /api/init answer without a token — the UI needs them to
    decide whether to show a login form at all — but the serial identifies the
    unit, feeds its cloud subdomain and its MQTT topics, so it does not belong
    in an unauthenticated reply.

    Authenticated callers see it. So do callers on a device running with
    anonymous access allowed, where the whole API is open and withholding this
    one field would protect nothing.

    Args:
        request: Incoming request; the middleware notes the caller on exempt
            routes without gating them.

    Returns:
        True if the serial may be included.
    """
    if getattr(request.state, "user", ""):
        return True
    return is_anonymous_allowed() and not is_auth_required()


@router.get("/version")
async def get_version(
    request: Request,
    config_helper: ConfigHelper = Depends(get_config_helper),
):
    """
    Get application version and, for authenticated callers, the serial number.

    Args:
        request: Incoming request, used to decide on the serial.
        config_helper: ConfigHelper instance.

    Returns:
        Dictionary with the version, plus serial_no and serial_override when
        the caller is entitled to them.
    """
    payload = {"version": __version__}
    if _may_see_serial(request):
        payload["serial_no"] = config_helper.real_serial
        payload["serial_override"] = config_helper.serial_override
    return payload


#: Another one for each start of the application: how a page tells a restart from a lost network.
BOOT_ID = secrets.token_hex(8)


@router.get("/init")
async def get_init(
    request: Request,
    config_helper: ConfigHelper = Depends(get_config_helper),
):
    """
    Combined initialization endpoint returning all data needed for initial page load.

    Merges version, auth, pwa_name, and cloud/status into a single response
    to reduce the number of HTTP round-trips on startup.

    Returns:
        Dictionary with version, auth, pwa, and cloud sections.
    """
    # Version info
    serial_suffix = config_helper.serial_number.replace("blk_", "").replace("blk", "")

    # Cloud status
    cloud_data: dict = {"enabled": False}
    ch: ConfigHelper | None = getattr(_app_state, "config_helper", None)
    # The caller may not be signed in: this endpoint answers before the login
    # form. Whether cloud is on is all the first-run wizard needs. The rest
    # stays with signed-in callers — the domain spells out the serial withheld
    # below, and last_error carries docker compose's stderr verbatim.
    full_view = _may_see_serial(request)
    if ch and not full_view:
        cloud_reg = getattr(ch, "_cloud_reg", None)
        cloud_data = {"enabled": cloud_reg.enabled if cloud_reg else ch.cloud_registration}
    elif ch:
        cloud_reg = getattr(ch, "_cloud_reg", None)
        if cloud_reg:
            cloud_data = {
                "enabled": cloud_reg.enabled,
                "domain": cloud_reg.domain,
                "cloud_config_active": cloud_reg.is_cloud_config_active(),
                "compose_writable": cloud_reg.is_compose_writable,
                "last_error": cloud_reg.last_error,
            }
        else:
            cloud_data = {
                "enabled": ch.cloud_registration,
                "domain": None,
                "cloud_config_active": False,
                "last_error": None,
            }

    # Auth required check
    try:
        auth_required = is_auth_required()
    except Exception:
        auth_required = True

    # Provisioning check — folded in here rather than given its own endpoint,
    # so the first-run wizard costs no extra round-trip on every page load.
    # A store that cannot be read reports "already provisioned": claiming
    # otherwise would show the wizard on a device that has an owner.
    try:
        store = get_user_store()
        needs_onboarding = store is not None and not store.is_provisioned()
    except Exception:
        needs_onboarding = False

    # Config metadata — lightweight flags to avoid a separate GET /api/config
    # on startup. All derived from config_helper which holds parsed config in memory.
    has_boneio = False
    board_version: str | None = None
    has_irrigation = False
    has_templates = False
    has_location = False
    try:
        try:
            config = config_helper.get_config()
        except Exception:  # noqa: BLE001 - the file does not load: the panel is what repairs it
            config = config_helper.last_known
        has_boneio = "boneio" in config
        boneio_section = config.get("boneio", {})
        if isinstance(boneio_section, dict) and boneio_section.get("version"):
            board_version = str(boneio_section["version"])

        # Check irrigation: direct section or template entries with platform=irrigation
        irrigation_direct = config.get("irrigation", [])
        templates = config.get("template", [])
        irrigation_from_templates = [
            t for t in templates
            if isinstance(t, dict) and t.get("platform") == "irrigation"
        ]
        has_irrigation = (
            (isinstance(irrigation_direct, list) and len(irrigation_direct) > 0)
            or len(irrigation_from_templates) > 0
        )
        # The Templates page shows thermostats, alarms, gates and irrigation.
        # With any of them it earns a slot of its own in the phone's bottom bar.
        has_templates = has_irrigation or any(isinstance(t, dict) for t in templates)

        # Everything sun-related is unusable without coordinates, and the panel
        # hides those options rather than letting someone configure a condition
        # that can never be evaluated. Both numbers, not just the section:
        # `location: {}` is a section that tells us nothing.
        location = config.get("location") or {}
        has_location = (
            isinstance(location, dict)
            and location.get("latitude") is not None
            and location.get("longitude") is not None
        )
    except Exception:
        pass

    serial_fields = (
        {
            "serial_no": config_helper.real_serial,
            "serial_override": config_helper.serial_override,
        }
        if _may_see_serial(request)
        else {}
    )

    return {
        "version": __version__,
        "boot_id": BOOT_ID,
        "name": config_helper.name,
        **serial_fields,
        "auth_required": auth_required,
        "needs_onboarding": needs_onboarding,
        # Effective state, not the setting. The opt-out only applies while the
        # device has no account, so reporting the raw flag made the UI warn
        # about unauthenticated access on a device that was in fact requiring
        # a password — and point at a config.yaml key that need not even exist,
        # since BONEIO_DEV opts in too.
        "allow_anonymous": is_anonymous_allowed() and not auth_required,
        # Both default to the serial's suffix, so both are withheld with it.
        "pwa_name": config_helper.pwa_name if full_view else None,
        "pwa_default": f"bIO {serial_suffix}" if full_view else None,
        "pwa_max_length": 12,
        "cloud": cloud_data,
        "has_boneio": has_boneio,
        "board_version": board_version,
        "has_irrigation": has_irrigation,
        "has_templates": has_templates,
        "has_location": has_location,
        # The wizard reads this to drop the import and device-binding steps on
        # a controller that already has a configuration. It lives here rather
        # than only on /api/onboarding/status because the wizard never asks
        # that endpoint — it renders from this payload, and for two releases
        # the field was computed, returned somewhere nobody read, and
        # defaulted to false at the only place that used it.
        "configured_before": get_configured_before(),
        # The card did not say which controller this is; the wizard asks.
        "board_type_required": pending_board_revision() is not None,
    }

@router.get("/name")
async def get_name(config_helper: ConfigHelper = Depends(get_config_helper)):
    """
    Get application name from configuration.
    
    Args:
        config_helper: ConfigHelper instance.
        
    Returns:
        Dictionary with name string.
    """
    return {"name": config_helper.name}


class PwaNameRequest(BaseModel):
    """Request model for PWA name change."""
    pwa_name: str


@router.get("/pwa_name")
async def get_pwa_name(config_helper: ConfigHelper = Depends(get_config_helper)):
    """Get PWA short name for Android home screen.

    Returns:
        Dictionary with pwa_name string and max_length.
    """
    serial_suffix = config_helper.serial_number.replace("blk_", "").replace("blk", "")
    return {
        "pwa_name": config_helper.pwa_name,
        "default": f"bIO {serial_suffix}",
        "max_length": 12,
    }


@router.post("/pwa_name")
async def set_pwa_name(
    request: PwaNameRequest,
    config_helper: ConfigHelper = Depends(get_config_helper),
):
    """Set PWA short name (max 12 chars). Saved to YAML config.

    Args:
        request: PwaNameRequest with new pwa_name.

    Returns:
        Status response with saved pwa_name.
    """
    pwa_name = request.pwa_name.strip()

    if not pwa_name:
        raise HTTPException(status_code=400, detail="PWA name cannot be empty")

    if len(pwa_name) > 12:
        raise HTTPException(status_code=400, detail="PWA name too long (max 12 characters)")

    # Update in-memory
    config_helper.pwa_name = pwa_name

    # Persist to YAML config
    try:
        if _app_state and _app_state.yaml_config_file:
            # A thread: it reads and rewrites the whole file, and waits for
            # any other config save to finish first.
            result = await asyncio.to_thread(
                update_yaml_field,
                _app_state.yaml_config_file,
                "web.cloud",
                "pwa_name",
                pwa_name,
            )
            if result.get("status") == "error":
                _LOGGER.error("Failed to save pwa_name to config: %s", result.get("message"))
    except Exception as e:
        _LOGGER.error("Error saving pwa_name to config: %s", e)

    _LOGGER.info("PWA name changed to: %s", pwa_name)
    return {"status": "success", "pwa_name": pwa_name}


@router.get("/cloud/status")
async def get_cloud_status():
    """
    Get cloud registration status including domain and last error.

    ``serving`` is what to wait for before sending anybody to ``url``: the
    template switches first and Caddy is recreated after it, and until then
    the registered name answers nothing.

    Returns:
        Dict with enabled, domain, cloud_config_active, serving, url and
        last_error fields.
    """
    config_helper: ConfigHelper | None = getattr(_app_state, "config_helper", None)
    if not config_helper:
        return {"enabled": False}

    cloud_reg = getattr(config_helper, "_cloud_reg", None)
    if not cloud_reg:
        return {
            "enabled": config_helper.cloud_registration,
            "domain": None,
            "cloud_config_active": False,
            "serving": False,
            "url": None,
            "last_error": None,
        }

    return {
        "enabled": cloud_reg.enabled,
        "domain": cloud_reg.domain,
        "cloud_config_active": cloud_reg.is_cloud_config_active(),
        "serving": cloud_reg.serving,
        "url": config_helper.configuration_url if cloud_reg.domain else None,
        "compose_writable": cloud_reg.is_compose_writable,
        "last_error": cloud_reg.last_error,
    }


def _get_compose_info() -> dict:
    """Get detailed info about docker-compose.yaml file.

    Returns:
        Dictionary with file path, existence, owner, permissions, etc.
    """
    import pwd
    import stat

    compose_path = os.path.expanduser("~/docker/nodered/docker-compose.yaml")
    current_user = os.environ.get("USER", "boneio")
    current_uid = os.getuid()

    info = {
        "compose_path": compose_path,
        "current_user": current_user,
        "current_uid": current_uid,
        "file_exists": os.path.exists(compose_path),
    }

    if info["file_exists"]:
        st = os.stat(compose_path)
        try:
            file_owner = pwd.getpwuid(st.st_uid).pw_name
        except KeyError:
            file_owner = str(st.st_uid)
        info.update({
            "file_owner": file_owner,
            "file_uid": st.st_uid,
            "file_gid": st.st_gid,
            "file_mode": stat.filemode(st.st_mode),
            "writable": os.access(compose_path, os.W_OK),
            "readable": os.access(compose_path, os.R_OK),
        })
    return info


@router.get("/cloud/test-permissions")
async def test_compose_permissions():
    """Diagnostic endpoint: check docker-compose.yaml file permissions.

    Returns:
        Detailed file info including path, owner, permissions, writability.
    """
    info = _get_compose_info()
    _LOGGER.info("Permission test: %s", info)
    return info


# There is deliberately no endpoint that chowns docker-compose.yaml back to the
# application (the old POST /cloud/fix-permissions). The file is root-owned
# because `docker compose up` executes it: whoever can write it can start a
# container as root with the host filesystem mounted. The read-only diagnostic
# above still reports the file's owner and mode.


@router.post("/cloud/disable")
async def disable_cloud():
    """
    Disable cloud mode by restoring original docker-compose.yaml from package data.

    Returns:
        Status response with success or error message.
    """
    config_helper: ConfigHelper | None = getattr(_app_state, "config_helper", None)
    if not config_helper:
        return {"status": "error", "message": "Config helper not available"}

    cloud_reg = getattr(config_helper, "_cloud_reg", None)
    if not cloud_reg:
        return {"status": "error", "message": "Cloud registration not initialized"}

    success = await cloud_reg._restore_local_config()
    if success:
        return {"status": "success", "message": "Cloud mode disabled, Caddy restored to local certificates"}
    else:
        return {
            "status": "error",
            "message": cloud_reg.last_error or "Failed to restore local config",
        }


@router.get("/check_configuration")
async def check_configuration(request: Request):
    """
    Check if the configuration file is valid.
    
    Returns:
        Status response with success or error message.
    """
    try:
        if _app_state:
            load_config_from_file(config_file=_app_state.yaml_config_file)
        return {"status": "success"}
    except ConfigurationException as e:
        # What stands in the file is for an administrator only.
        return {"status": "error", "message": str(e) if reads_only(request) else e.reason}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.get("/status/restart")
async def get_restart_status():
    """
    Get restart status.

    Returns:
        Dictionary with restart_required, true once a saved section needs
        an application restart to take effect.
    """
    try:
        return {"restart_required": bool(get_config_helper().restart_required)}
    except Exception:  # noqa: BLE001
        return {"restart_required": False}


@router.get("/hardware/errors")
async def get_hardware_errors():
    """
    Get hardware initialization errors.
    
    Returns list of hardware errors that occurred during startup,
    such as I2C communication failures with MCP23017/PCF8575/PCA9685.
    
    Returns:
        Dictionary with errors list.
    """
    errors = []
    
    if _app_state and hasattr(_app_state, 'manager'):
        manager = _app_state.manager
        hw_errors = getattr(manager, '_hardware_errors', [])
        errors.extend(hw_errors)
    
    return {"errors": errors}


#: The same rule ``boneio-system`` applies before it runs hostnamectl. Checked
#: here too so a name the helper would refuse comes back as a 400 that says
#: why, not as a 500 carrying the helper's stderr.
_HOSTNAME_RE = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")


class HostnameRequest(BaseModel):
    """Request model for hostname change."""
    hostname: str


@router.get("/hostname")
async def get_hostname():
    """
    Get current system hostname.
    
    Returns:
        Dictionary with hostname string.
    """
    try:
        result = await asyncio.to_thread(
            subprocess.run,
            ["hostname"],
            capture_output=True,
            text=True,
            check=True
        )
        hostname = result.stdout.strip()
        return {"hostname": hostname}
    except subprocess.CalledProcessError as e:
        _LOGGER.error("Failed to get hostname: %s", e)
        raise HTTPException(status_code=500, detail="Failed to get hostname") from e
    except Exception as e:
        _LOGGER.error("Error getting hostname: %s", e)
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post("/hostname")
async def set_hostname(request: HostnameRequest):
    """
    Set system hostname.
    
    Args:
        request: HostnameRequest with new hostname.
        
    Returns:
        Status response indicating if hostname was changed.
    """
    # Lower-cased rather than refused: hostnames are case-insensitive, and
    # "Kotlownia" typed into the panel means kotlownia, not a mistake.
    new_hostname = request.hostname.strip().lower()

    if not new_hostname:
        raise HTTPException(status_code=400, detail="Hostname cannot be empty")

    if len(new_hostname) > 63:
        raise HTTPException(status_code=400, detail="Hostname too long (max 63 characters)")

    if not _HOSTNAME_RE.match(new_hostname):
        raise HTTPException(
            status_code=400,
            detail="Hostname can only contain letters, digits and hyphens, "
            "and cannot start or end with a hyphen",
        )

    # Through the helper rather than `sudo hostnamectl set-hostname *`: that
    # rule's wildcard took whatever this endpoint passed. The helper checks
    # the name again on the root side, which is the check that matters; the
    # one above only makes a refusal readable.
    result = await asyncio.get_event_loop().run_in_executor(
        None, system_ops.hostname_set, new_hostname
    )
    if not result.ok:
        raise HTTPException(
            status_code=500,
            detail=result.stderr.strip() or "Failed to set hostname",
        )
    _LOGGER.info("Hostname changed to: %s", new_hostname)
    return {"status": "success", "hostname": new_hostname}


@router.post("/reboot")
async def reboot_device(background_tasks: BackgroundTasks):
    """
    Reboot the system device.
    
    This endpoint initiates a system reboot using sudo reboot command.
    The reboot is executed in the background to allow the API to respond first.
    
    Returns:
        Status response indicating if reboot was initiated.
    """
    async def execute_reboot():
        await asyncio.sleep(1)
        try:
            await asyncio.to_thread(
                subprocess.run,
                ["sudo", "reboot"],
                check=True,
                capture_output=True,
                text=True
            )
        except subprocess.CalledProcessError as e:
            _LOGGER.error(f"Failed to reboot device: {e.stderr}")
        except Exception as e:
            _LOGGER.error(f"Error rebooting device: {e}")
    
    background_tasks.add_task(execute_reboot)
    _LOGGER.info("System reboot initiated")
    return {"status": "success", "message": "Device is rebooting..."}


class LogLevelRequest(BaseModel):
    """Request model for temporary log level change."""
    level: str


# Store the original log level so we can restore it
_original_log_level: int | None = None


@router.get("/log-level")
async def get_log_level():
    """
    Get current root logger level and whether debug mode is temporarily active.

    Returns:
        Dictionary with current level name and debug_active flag.
    """
    root = logging.getLogger()
    current = root.level
    return {
        "level": logging.getLevelName(current),
        "debug_active": current <= logging.DEBUG and _original_log_level is not None,
    }


@router.post("/log-level")
async def set_log_level(request: LogLevelRequest):
    """
    Temporarily change root logger level at runtime (not persisted to YAML).

    Supports 'DEBUG', 'INFO', 'WARNING', 'ERROR'.
    Use 'RESTORE' to revert to the original level.

    Args:
        request: LogLevelRequest with desired level string.

    Returns:
        Status response with new level name.
    """
    global _original_log_level
    root = logging.getLogger()
    level_name = request.level.upper()

    if level_name == "RESTORE":
        if _original_log_level is not None:
            root.setLevel(_original_log_level)
            restored = logging.getLevelName(_original_log_level)
            _original_log_level = None
            _LOGGER.info("Log level restored to %s", restored)
            return {"status": "success", "level": restored}
        return {"status": "success", "level": logging.getLevelName(root.level)}

    level_map = {
        "DEBUG": logging.DEBUG,
        "INFO": logging.INFO,
        "WARNING": logging.WARNING,
        "ERROR": logging.ERROR,
    }

    if level_name not in level_map:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid level: {request.level}. Use DEBUG, INFO, WARNING, ERROR, or RESTORE.",
        )

    # Save original level before first temporary change
    if _original_log_level is None:
        _original_log_level = root.level

    root.setLevel(level_map[level_name])
    _LOGGER.info("Log level temporarily changed to %s", level_name)
    return {"status": "success", "level": level_name}


@router.post("/shutdown")
async def shutdown_device(background_tasks: BackgroundTasks):
    """
    Shutdown the system device.
    
    This endpoint initiates a system shutdown using sudo shutdown command.
    The shutdown is executed in the background to allow the API to respond first.
    
    Returns:
        Status response indicating if shutdown was initiated.
    """
    async def execute_shutdown():
        await asyncio.sleep(1)
        try:
            await asyncio.to_thread(
                subprocess.run,
                ["sudo", "shutdown", "-h", "now"],
                check=True,
                capture_output=True,
                text=True
            )
        except subprocess.CalledProcessError as e:
            _LOGGER.error(f"Failed to shutdown device: {e.stderr}")
        except Exception as e:
            _LOGGER.error(f"Error shutting down device: {e}")
    
    background_tasks.add_task(execute_shutdown)
    _LOGGER.info("System shutdown initiated")
    return {"status": "success", "message": "Device is shutting down..."}


# ── Timezone & NTP ──────────────────────────────────────────────────────


class TimezoneRequest(BaseModel):
    """Request model for timezone change."""
    timezone: str


class NtpRequest(BaseModel):
    """Request model for NTP synchronisation.

    Both fields are optional so the UI can change one without restating the
    other: a request with only ``servers`` changes where the time comes from and
    leaves the on/off state alone.

    Attributes:
        enabled: Turn synchronisation on or off. None leaves it as it is.
        servers: NTP servers to use. An empty list restores the distribution
            defaults; None leaves the current choice alone.
    """

    enabled: bool | None = None
    servers: list[str] | None = None


def _parse_timedatectl() -> dict:
    """Parse timedatectl output into a dictionary.

    Returns:
        Dictionary with keys like 'Time zone', 'NTP service', etc.
    """
    try:
        result = subprocess.run(
            ["timedatectl", "show"],
            capture_output=True,
            text=True,
            check=True,
        )
        info: dict[str, str] = {}
        for line in result.stdout.strip().splitlines():
            if "=" in line:
                key, _, value = line.partition("=")
                info[key.strip()] = value.strip()
        return info
    except (subprocess.CalledProcessError, FileNotFoundError):
        # Fallback: parse human-readable output
        try:
            result = subprocess.run(
                ["timedatectl"],
                capture_output=True,
                text=True,
                check=True,
            )
            info = {}
            for line in result.stdout.strip().splitlines():
                if ":" in line:
                    key, _, value = line.partition(":")
                    info[key.strip()] = value.strip()
            return info
        except Exception as exc:
            _LOGGER.error("Failed to parse timedatectl output: %s", exc)
            return {}


@router.get("/timezone")
async def get_timezone():
    """
    Get current system timezone and NTP status.

    Returns:
        Dictionary with timezone, NTP status, and current time.
    """
    info = await asyncio.to_thread(_parse_timedatectl)

    # timedatectl show uses key=value pairs
    timezone = info.get("Timezone", "")
    ntp_active = info.get("NTPSynchronized", "").lower() == "yes"
    ntp_enabled = info.get("NTP", "").lower() in ("yes", "active")

    # Fallback: read human-readable keys
    if not timezone:
        tz_val = info.get("Time zone", "")
        # e.g. "Europe/Warsaw (CEST, +0200)"
        timezone = tz_val.split("(")[0].strip() if tz_val else ""

    if not timezone:
        # Last resort: read /etc/timezone
        try:
            with open("/etc/timezone") as f:
                timezone = f.read().strip()
        except FileNotFoundError:
            timezone = "UTC"

    # Get current system time
    try:
        local_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        local_time = ""

    return {
        "timezone": timezone,
        "ntp_synchronized": ntp_active,
        "ntp_enabled": ntp_enabled,
        "local_time": local_time,
    }


_ZONEINFO_ROOT = Path("/usr/share/zoneinfo")


def _is_known_timezone(tz: str) -> bool:
    """Whether *tz* is a timezone this system actually has.

    Args:
        tz: Candidate IANA name, e.g. ``"Europe/Warsaw"``.

    Returns:
        True when tzdata knows it.
    """
    try:
        import zoneinfo

        return tz in zoneinfo.available_timezones()
    except Exception:
        # No tzdata module or no database: fall back to the filesystem, but
        # require the resolved path to stay inside the zoneinfo tree.
        candidate = (_ZONEINFO_ROOT / tz).resolve()
        return (
            candidate.is_file()
            and candidate.is_relative_to(_ZONEINFO_ROOT.resolve())
        )


@router.post("/timezone")
async def set_timezone(request: TimezoneRequest):
    """
    Set system timezone via timedatectl.

    Args:
        request: TimezoneRequest with timezone string (e.g. 'Europe/Warsaw').

    Returns:
        Status response.
    """
    tz = request.timezone.strip()
    if not tz:
        raise HTTPException(status_code=400, detail="Timezone cannot be empty")

    # Validate against tzdata. The previous check was
    # os.path.isfile(f"/usr/share/zoneinfo/{tz}"), which passes for
    # "../../etc/passwd" — that resolves to a file that exists. timedatectl
    # rejects such a name itself, so it was not an escalation, but a check that
    # can be walked out of its own directory is not a check.
    if not _is_known_timezone(tz):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid timezone: {tz}. Must be a valid IANA timezone.",
        )

    try:
        await asyncio.to_thread(
            subprocess.run,
            ["sudo", "timedatectl", "set-timezone", tz],
            check=True,
            capture_output=True,
            text=True,
        )
        # The process reads /etc/localtime once at start; without this, local
        # times (schedules at HH:MM, log timestamps) keep the old zone until a
        # restart. Only works with TZ unset, which is how boneio.service runs.
        time.tzset()
        _LOGGER.info("Timezone changed to: %s", tz)
        _invalidate_sun(f"timezone changed to {tz}")
        return {"status": "success", "timezone": tz}
    except subprocess.CalledProcessError as e:
        _LOGGER.error("Failed to set timezone: %s", e.stderr)
        raise HTTPException(
            status_code=500, detail=f"Failed to set timezone: {e.stderr}"
        ) from e
    except Exception as e:
        _LOGGER.error("Error setting timezone: %s", e)
        raise HTTPException(status_code=500, detail=str(e)) from e


#: How many servers the UI offers. Mirrors NTP_MAX_SERVERS in boneio-system;
#: the helper enforces it, this only produces a better error message.
_NTP_MAX_SERVERS = 5


def _timesync_status() -> dict:
    """Read which server the clock is actually following.

    ``timedatectl show-timesync`` needs no privileges, so this does not go
    through the helper. It answers the question the UI exists to answer: the
    operator typed an address, did the device accept it?

    Returns:
        Dict with the server name and address, empty when unavailable.
    """
    try:
        result = subprocess.run(
            ["timedatectl", "show-timesync", "--all"],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
    except (subprocess.SubprocessError, FileNotFoundError, OSError):
        return {}

    info: dict[str, str] = {}
    for line in result.stdout.splitlines():
        if "=" in line:
            key, _, value = line.partition("=")
            info[key.strip()] = value.strip()

    return {
        "server_name": info.get("ServerName", ""),
        "server_address": info.get("ServerAddress", ""),
        "poll_interval_usec": info.get("PollIntervalUSec", ""),
    }


def _configured_ntp_servers() -> tuple[list[str], str]:
    """Return the configured servers and where they came from.

    Returns:
        ``(servers, source)`` where source is ``"boneio"`` when boneIO wrote a
        drop-in, ``"system"`` when the distribution's own configuration is in
        force, and ``"unknown"`` when the helper is not installed yet.
    """
    result = system_ops.ntp_get()
    if not result.ok:
        return [], "unknown"
    payload = result.json() or {}
    servers = [str(entry) for entry in payload.get("servers", [])]
    return servers, "boneio" if payload.get("dropin") else "system"


@router.get("/ntp")
async def get_ntp():
    """Report NTP state: on/off, synchronised, configured and active servers.

    Returns:
        Dict describing the current time synchronisation setup.
    """
    info = await asyncio.to_thread(_parse_timedatectl)
    servers, source = _configured_ntp_servers()
    return {
        "enabled": info.get("NTP", "").lower() in ("yes", "active"),
        "synchronized": info.get("NTPSynchronized", "").lower() == "yes",
        "servers": servers,
        "source": source,
        "max_servers": _NTP_MAX_SERVERS,
        **(await asyncio.to_thread(_timesync_status)),
    }


@router.post("/ntp")
async def set_ntp(request: NtpRequest):
    """
    Enable or disable NTP time synchronization via timedatectl.

    Args:
        request: NtpRequest with enabled boolean.

    Returns:
        Status response.
    """
    if request.enabled is None and request.servers is None:
        raise HTTPException(
            status_code=400, detail="Nothing to change: give 'enabled', 'servers', or both."
        )

    # Servers first: switching synchronisation on should already point at the
    # right source, not spend a poll interval on the public pool before the
    # second request lands.
    if request.servers is not None:
        servers = [entry.strip() for entry in request.servers if entry and entry.strip()]
        if len(servers) > _NTP_MAX_SERVERS:
            raise HTTPException(
                status_code=400,
                detail=f"At most {_NTP_MAX_SERVERS} NTP servers can be configured.",
            )
        if len(set(servers)) != len(servers):
            raise HTTPException(status_code=400, detail="Duplicate NTP server in the list.")

        result = system_ops.ntp_set(servers)
        if not result.ok:
            # The helper refuses invalid names; that is a bad request, not a
            # server fault, and its message names the offending entry.
            detail = (result.stderr or result.stdout).strip() or "Failed to set NTP servers"
            status = 400 if "REFUSED" in detail or "not a usable" in detail else 500
            _LOGGER.error("Failed to set NTP servers: %s", detail)
            raise HTTPException(status_code=status, detail=detail)
        _LOGGER.info(
            "NTP servers set to: %s", ", ".join(servers) if servers else "system defaults"
        )

    if request.enabled is not None:
        action = "true" if request.enabled else "false"
        try:
            await asyncio.to_thread(
                subprocess.run,
                ["sudo", "timedatectl", "set-ntp", action],
                check=True,
                capture_output=True,
                text=True,
            )
            _LOGGER.info("NTP %s", "enabled" if request.enabled else "disabled")
        except subprocess.CalledProcessError as e:
            _LOGGER.error("Failed to set NTP: %s", e.stderr)
            raise HTTPException(
                status_code=500, detail=f"Failed to set NTP: {e.stderr}"
            ) from e
        except Exception as e:
            _LOGGER.error("Error setting NTP: %s", e)
            raise HTTPException(status_code=500, detail=str(e)) from e

    servers_now, source = await asyncio.to_thread(_configured_ntp_servers)
    info = await asyncio.to_thread(_parse_timedatectl)
    return {
        "status": "success",
        "ntp_enabled": info.get("NTP", "").lower() in ("yes", "active"),
        "servers": servers_now,
        "source": source,
    }


#: The zones timedatectl lists. They come from the installed tzdata, which does
#: not change under a running process, and each call starts a process.
_timezones: list[str] | None = None


@router.get("/timezones")
async def list_timezones():
    """
    List available timezones from timedatectl.

    Returns:
        List of timezone strings.
    """
    global _timezones
    if _timezones is not None:
        return {"timezones": list(_timezones)}
    try:
        result = await asyncio.to_thread(
            subprocess.run,
            ["timedatectl", "list-timezones"],
            capture_output=True,
            text=True,
            check=True,
        )
        timezones = [tz.strip() for tz in result.stdout.strip().splitlines() if tz.strip()]
        if timezones:
            _timezones = timezones
        return {"timezones": list(timezones)}
    except subprocess.CalledProcessError as e:
        _LOGGER.error("Failed to list timezones: %s", e.stderr)
        raise HTTPException(status_code=500, detail="Failed to list timezones") from e
    except Exception as e:
        _LOGGER.error("Error listing timezones: %s", e)
        raise HTTPException(status_code=500, detail=str(e)) from e


# ── Timezone Sudoers ─────────────────────────────────────────────────────


@router.get("/timezone/sudoers/check")
async def check_timezone_sudoers():
    """Check if sudoers NOPASSWD is configured for timedatectl commands.

    Returns:
        Dict with needs_password, sudoers_file_exists, and error fields.
    """
    from boneio.webui.routes.timezone_sudoers import (
        check_sudo_nopasswd_for_timedatectl,
    )

    return await check_sudo_nopasswd_for_timedatectl()


# POST /timezone/sudoers/fix is gone. It accepted the operator's sudo password
# over HTTP to write /etc/sudoers.d/boneio-timedatectl; the pentest report lists
# that as a path to intercepting the password, which on these controllers is
# shared across devices. The file is installed by migration 1.6.7 instead, over
# a channel that needs no password. The read-only check above stays.


# ── Device Tree Overlay management ──────────────────────────────────

# Mapping: board version → overlay filename (without path)
_VERSION_TO_OVERLAY: dict[str, str] = {
    "0.2": "BONEIO-BLACK-PINS-v0.2-v0.3.dtbo",
    "0.3": "BONEIO-BLACK-PINS-v0.2-v0.3.dtbo",
    "0.4": "BONEIO-BLACK-PINS-v0.4-v0.8.dtbo",
    "0.5": "BONEIO-BLACK-PINS-v0.4-v0.8.dtbo",
    "0.6": "BONEIO-BLACK-PINS-v0.4-v0.8.dtbo",
    "0.7": "BONEIO-BLACK-PINS-v0.4-v0.8.dtbo",
    "0.8": "BONEIO-BLACK-PINS-v0.4-v0.8.dtbo",
    "1.0": "BONEIO-BLACK-PINS-v1.0.dtbo",
    # 1.1 uses the same overlay as 1.0 — the pinout did not change.
    "1.1": "BONEIO-BLACK-PINS-v1.0.dtbo",
}

# All valid overlay basenames (for security — reject unknown filenames)
_VALID_OVERLAYS = set(_VERSION_TO_OVERLAY.values()) | {"BONEIO-BLACK-PINS.dtbo"}

_UENV_PATHS = ["/boot/firmware/uEnv.txt", "/boot/uEnv.txt"]


def _find_uenv() -> str | None:
    """Find the active uEnv.txt file.

    Returns:
        Path to the first existing uEnv.txt, or None.
    """
    for path in _UENV_PATHS:
        if os.path.isfile(path):
            return path
    return None


def _read_current_overlay(uenv_path: str) -> str | None:
    """Read the current overlay name from uEnv.txt.

    Parses uncommented lines matching ``uboot_overlay_addr[0-9]=...BONEIO-BLACK-PINS...``
    and returns the overlay basename.

    Args:
        uenv_path: Absolute path to uEnv.txt.

    Returns:
        Overlay basename (e.g. ``BONEIO-BLACK-PINS-v0.4-v0.8.dtbo``) or None.
    """
    # Fix #5: tolerate trailing whitespace and inline comments after overlay name
    # Fix #6: optional path prefix — uEnv.txt may use bare filename or full path
    pattern = re.compile(
        r"^uboot_overlay_addr\d+=(?:.*/)?(BONEIO-BLACK-PINS\S*\.dtbo)\s*(?:#.*)?$"
    )
    try:
        with open(uenv_path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line.startswith("#"):
                    continue
                match = pattern.match(line)
                if match:
                    return match.group(1)
    except OSError as exc:
        _LOGGER.warning("Cannot read %s: %s", uenv_path, exc)
    return None


def _overlay_for_version(version: str) -> str | None:
    """Get the expected overlay for a board version.

    Args:
        version: Board version string (e.g. ``"0.4"``).

    Returns:
        Overlay basename or None if version is unknown.
    """
    return _VERSION_TO_OVERLAY.get(version)


# Paths where overlay .dtbo files may be installed
_OVERLAY_SEARCH_DIRS = [
    "/lib/firmware",
    "/boot/firmware/overlays",
]


def _overlay_file_exists(overlay_name: str) -> bool:
    """Check if the overlay .dtbo file exists on disk.

    Prefers the **current** kernel's DTB directory, then falls back to
    common overlay directories and other kernel versions.

    Note that U-Boot resolves bare overlay filenames from
    ``/boot/dtbs/$uname_r/`` — *not* its ``overlays/`` subdirectory — so both
    are checked. Checking only ``overlays/`` reported the overlay as installed
    while U-Boot could not find it and silently booted the stock pinmux.

    Args:
        overlay_name: Overlay basename (e.g. ``BONEIO-BLACK-PINS-v0.4-v0.8.dtbo``).

    Returns:
        True if the file is found in at least one location.
    """
    # Prefer current kernel's DTB directories (this is what U-Boot actually loads)
    kernel_version = overlay_util.kernel_release()
    if kernel_version:
        for directory in overlay_util.overlay_dirs_for_kernel(kernel_version):
            if os.path.isfile(os.path.join(str(directory), overlay_name)):
                return True

    for search_dir in _OVERLAY_SEARCH_DIRS:
        if os.path.isfile(os.path.join(search_dir, overlay_name)):
            return True

    # Fallback: check any kernel dir (overlay installed but maybe in old kernel)
    for pattern in (
        f"/boot/dtbs/*/{overlay_name}",
        f"/boot/dtbs/*/overlays/{overlay_name}",
    ):
        for path in glob.glob(pattern):
            if os.path.isfile(path):
                return True

    return False


class OverlayChangeRequest(BaseModel):
    """Request body for overlay change."""

    overlay: str
    """Overlay basename to set (e.g. ``BONEIO-BLACK-PINS-v0.4-v0.8.dtbo``)."""


@router.get("/system/overlay")
async def get_overlay_status():
    """Get the current device tree overlay and expected overlay for the configured version.

    Returns:
        Dict with current overlay, expected overlay, uEnv path, match status,
        and backup availability.
    """
    uenv = _find_uenv()
    if not uenv:
        return {
            "current_overlay": None,
            "expected_overlay": None,
            "uenv_path": None,
            "match": True,
            "has_backup": False,
            "error": "uEnv.txt not found",
        }

    current = _read_current_overlay(uenv)

    # Read configured board version from running config
    expected: str | None = None
    try:
        config_helper = get_config_helper()
        config = config_helper.get_config()
        boneio_section = config.get("boneio", {})
        hw_version = str(boneio_section.get("version", ""))
        expected = _overlay_for_version(hw_version)
    except Exception as exc:
        _LOGGER.debug("Cannot determine expected overlay: %s", exc)

    # Check if backup exists
    backup_path = uenv + ".boneio.bak"
    has_backup = os.path.isfile(backup_path)

    return {
        "current_overlay": current,
        "expected_overlay": expected,
        "uenv_path": uenv,
        "match": (current == expected) if (current is not None and expected is not None) else False,
        "has_backup": has_backup,
        "overlay_available": _overlay_file_exists(expected) if expected else False,
        # Effective state from the kernel, not the filesystem. uEnv.txt and the
        # .dtbo files can both look correct while U-Boot merged nothing —
        # /proc/device-tree/chosen/overlays/ is the only authoritative source.
        "overlay_applied": overlay_util.is_boneio_overlay_applied(),
        "applied_overlays": overlay_util.applied_overlay_names(),
    }


@router.post("/system/overlay")
async def change_overlay(body: OverlayChangeRequest):
    """Change the device tree overlay in uEnv.txt.

    A wrong overlay leaves GPIO pins non-functional and the change needs a
    restart to take effect, so this is still a deliberate, verified operation.
    What it no longer does is ask for the operator's system password and hand
    root a ``sed -i`` expression composed here. boneio-system takes an overlay
    name from the four this board ships, edits the file against a compiled
    pattern, and keeps the same backup it always did.

    Args:
        body: Request with the overlay basename.

    Returns:
        Status response with previous and new overlay values.
    """
    overlay = body.overlay.strip()
    if overlay not in _VALID_OVERLAYS:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": f"Unknown overlay: {overlay}"},
        )

    uenv = _find_uenv()
    if not uenv:
        return JSONResponse(
            status_code=404,
            content={"status": "error", "message": "uEnv.txt not found"},
        )

    previous = _read_current_overlay(uenv)
    if previous == overlay:
        return {
            "status": "unchanged",
            "overlay": overlay,
            "message": "Overlay already set to requested value",
        }

    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(None, system_ops.overlay_set, overlay)
    if not result.ok:
        return JSONResponse(
            status_code=500,
            content={
                "status": "error",
                "message": result.stderr.strip() or "overlay change failed",
            },
        )

    # Flush before reporting restart_required. /boot/firmware is vfat, so a
    # reboot before the flush can leave uEnv.txt truncated or empty.
    await loop.run_in_executor(None, os.sync)
    _LOGGER.info("Filesystem sync completed after overlay change")

    new_overlay = _read_current_overlay(uenv)
    if new_overlay != overlay:
        _LOGGER.error(
            "Overlay verification failed: expected '%s', got '%s'", overlay, new_overlay
        )
        return JSONResponse(
            status_code=500,
            content={
                "status": "error",
                "message": (
                    f"Overlay change not verified. Expected '{overlay}', "
                    f"found '{new_overlay}'."
                ),
            },
        )

    _LOGGER.warning(
        "Device tree overlay changed: '%s' -> '%s' in %s (restart required)",
        previous, overlay, uenv,
    )
    return {
        "status": "changed",
        "previous_overlay": previous,
        "overlay": overlay,
        "restart_required": True,
        "message": "Overlay changed. System restart required for changes to take effect.",
    }

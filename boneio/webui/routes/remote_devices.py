"""Remote devices routes for BoneIO Web UI."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Depends, HTTPException, Request

from boneio.components.output.remote import RemoteOutputBase
from boneio.core.auth.models import Role
from boneio.core.config.secret_masking import MASK
from boneio.core.net.discovery_guard import (
    ESPHOME_PORTS,
    WLED_PORTS,
    DiscoveryTargetError,
    assert_target_allowed,
)
from pydantic import BaseModel, Field

from boneio.core.manager import Manager
from boneio.core.remote.base import RemoteDevice, RemoteDeviceProtocol

if TYPE_CHECKING:
    pass

_LOGGER = logging.getLogger(__name__)


#: The discovery backends are imported on first use, not at module import.
#: ``aioesphomeapi`` alone costs ~5s of module-level work on a BeagleBone, and
#: ``wled`` pulls ``aiohttp`` behind it - paid at every boot by every
#: controller, including the ones that have no remote device at all, because
#: importing this module is what builds the web UI's routes. Nothing here is
#: needed until somebody asks the UI to go and find a device.
def _esphome():
    """The ESPHome discovery backend, imported on demand."""
    from boneio.core.remote import esphome

    return esphome


def _wled():
    """The WLED discovery backend, imported on demand."""
    from boneio.core.remote import wled

    return wled


router = APIRouter(prefix="/api/remote-devices", tags=["remote_devices"])


def get_manager():
    """Get manager instance - will be overridden by app initialization."""
    raise NotImplementedError("Manager not initialized")


class RemoteOutputAction(BaseModel):
    """Model for remote output action request."""
    
    action: str  # ON, OFF, TOGGLE


class ZigbeeSet(BaseModel):
    """Properties to set on one device of a Zigbee2MQTT bridge."""

    ieee: str
    payload: dict[str, Any]


class RemoteCoverAction(BaseModel):
    """Model for remote cover action request."""
    
    action: str  # OPEN, CLOSE, STOP, TOGGLE, SET_POSITION, TILT
    position: int | None = Field(None, ge=0, le=100)
    tilt_position: int | None = Field(None, ge=0, le=100)


@router.get("")
async def get_remote_devices(manager: Manager = Depends(get_manager)):
    """
    Get all configured remote devices.
    
    Returns:
        List of remote device configurations.
    """
    if not manager.remote_devices:
        return {"devices": []}
    
    return {"devices": list(manager.remote_devices.to_dict().values())}


@router.get("/autodiscovered")
async def get_autodiscovered_devices(manager: Manager = Depends(get_manager)):
    """
    Get all autodiscovered remote devices.
    
    These are BoneIO devices discovered via MQTT autodiscovery (boneio/+/discovery/#).
    Autodiscovered devices can be used for actions without manual configuration.
    
    Returns:
        List of autodiscovered device configurations with their outputs and covers.
    """
    if not manager.remote_devices:
        _LOGGER.debug("No remote_devices manager")
        return {"devices": [], "zigbee2mqtt": []}
    
    devices = manager.remote_devices.autodiscovered_to_dict()
    _LOGGER.debug("Autodiscovered devices: %s", list(devices.keys()))
    return {
        "devices": list(devices.values()),
        # Kept apart: these are bridges to add, not devices to drive.
        "zigbee2mqtt": manager.remote_devices.zigbee2mqtt_proposals(),
    }


@router.delete("/autodiscovered/{device_id}")
async def remove_autodiscovered_device(device_id: str, manager: Manager = Depends(get_manager)):
    """
    Remove an autodiscovered device and clear its MQTT retained messages.
    
    This sends empty payloads to all discovery topics for the device,
    which clears retained messages from MQTT broker and removes the device
    from the autodiscovered list.
    
    Args:
        device_id: ID of the autodiscovered device to remove (e.g., "blk_abc123")
        
    Returns:
        Status response.
        
    Raises:
        HTTPException: 404 if device not found in autodiscovered list.
    """
    if not manager.remote_devices:
        raise HTTPException(status_code=404, detail="Remote devices manager not initialized")
    
    # Check if device exists in autodiscovered list
    device = manager.remote_devices.get_autodiscovered_device(device_id)
    if not device:
        raise HTTPException(status_code=404, detail=f"Autodiscovered device '{device_id}' not found")
    
    # Remove device and clear MQTT retained messages
    manager.remote_devices.remove_autodiscovered_device_from_mqtt(device_id)
    
    _LOGGER.info("Removed autodiscovered device '%s' via API", device_id)
    
    return {"status": "success", "message": f"Device '{device_id}' removed and MQTT messages cleared"}


@router.get("/managed-by")
async def get_managed_by_devices(manager: Manager = Depends(get_manager)):
    """
    Get devices that manage this boneIO.
    
    These are other BoneIO devices that have configured this device as a remote device.
    They publish to boneio/{this_device}/discovery/managed_by/{their_serial}.
    
    Returns:
        List of devices that manage this boneIO.
    """
    if not manager.remote_devices:
        return {"devices": []}
    
    return {"devices": list(manager.remote_devices.get_managed_by_devices().values())}


@router.get("/all")
async def get_all_available_devices(manager: Manager = Depends(get_manager)):
    """
    Get all available remote devices (configured + autodiscovered).
    
    Configured devices take precedence over autodiscovered ones with the same ID.
    
    Returns:
        List of all available device configurations.
    """
    if not manager.remote_devices:
        return {"devices": []}
    
    all_devices = manager.remote_devices.get_all_available_devices()
    config = manager.config_helper.get_config() or {}
    return {
        "devices": [
            zigbee2mqtt_view(device.to_dict(), config)
            if device.protocol == RemoteDeviceProtocol.ZIGBEE2MQTT
            else device.to_dict()
            for device in all_devices.values()
        ]
    }


def _entry_ids(entries: Any, device_id: str, key: str) -> dict[str, str]:
    """``<ieee>/...`` address -> the id the manager gives the entry, first entry wins."""
    found: dict[str, str] = {}
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict) or entry.get("remote_source") != "zigbee2mqtt":
            continue
        if entry.get("device_id") != device_id or not entry.get(key):
            continue
        address = str(entry[key])
        if key == "output_id":
            entry_id = str(entry.get("id") or "").strip() or f"{device_id}_{address}".replace("-", "_")
        else:
            entry_id = str(entry.get("id") or f"{device_id}_{address}")
        found.setdefault(address, entry_id)
    return found


def zigbee2mqtt_view(element: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    """A bridge's ``to_dict()`` with the configured entries pointing at each entity.

    Every entity gets ``entry``: the id of the ``remote_outputs`` entry on it,
    else of the ``remote_inputs`` one, else None (always None for an action).
    An action entity also gets ``entries``: action value -> remote input id.
    The bridge gets ``overlapping_mqtt_inputs``: mqtt remote inputs whose
    topic lies under its base topic, which the broker hands to both.
    """
    device_id = element["id"]
    outputs = _entry_ids(config.get("remote_outputs"), device_id, "output_id")
    inputs = _entry_ids(config.get("remote_inputs"), device_id, "input_id")
    for device in element.get("devices", []):
        for entity in device["entities"]:
            key = entity["key"]
            if entity["kind"] == "action":
                entity["entry"] = None
                prefix = f"{key}/"
                entity["entries"] = {a[len(prefix):]: i for a, i in inputs.items() if a.startswith(prefix)}
            else:
                entity["entry"] = outputs.get(key) or inputs.get(key)
    prefix = f"{element.get('base_topic', 'zigbee2mqtt')}/"
    element["overlapping_mqtt_inputs"] = [
        str(entry.get("id") or f"{entry.get('device_id')}_{entry.get('input_id')}")
        for entry in config.get("remote_inputs") or []
        if isinstance(entry, dict)
        and entry.get("remote_source") == "mqtt"
        and str(entry.get("topic") or f"{entry.get('device_id')}/input/{entry.get('input_id')}").startswith(prefix)
    ]
    return element


class ESPHomeDiscoverRequest(BaseModel):
    """Model for ESPHome discovery request."""
    
    host: str
    port: int = 6053
    password: str = ""
    encryption_key: str = ""


def unmask_esphome_credentials(
    request: ESPHomeDiscoverRequest, config: dict[str, Any] | None
) -> ESPHomeDiscoverRequest:
    """Swap the masked password and key for the ones stored for this host.

    The panel fills the form from ``GET /api/config``, where both are masked, so
    re-discovering a configured device sends the mask back. The stored value is
    used only for the device configured at exactly this host and port, so a
    secret never goes to an address other than its own.

    Args:
        request: Discovery request as sent by the panel.
        config: Configuration as saved on disk.

    Returns:
        The request with masked fields resolved; a mask with no match becomes "".
    """
    fields = ("password", "encryption_key")
    if all(getattr(request, field) != MASK for field in fields):
        return request
    stored: dict[str, Any] = {}
    for device in (config or {}).get("remote_devices") or []:
        api = (device or {}).get("esphome_api") or {}
        if str(api.get("host", "")).strip() == request.host.strip() and int(
            api.get("port") or 6053
        ) == request.port:
            stored = api
            break
    return request.model_copy(
        update={
            field: str(stored.get(field) or "")
            for field in fields
            if getattr(request, field) == MASK
        }
    )


@router.post("/discover-esphome")
async def discover_esphome(request: ESPHomeDiscoverRequest):
    """
    Discover entities on an ESPHome device.
    
    Connects to the ESPHome device via native API and retrieves
    available switches, lights, covers, and binary sensors with their capabilities.
    
    Args:
        request: ESPHome connection parameters (host, port, password, encryption_key)
        
    Returns:
        Dictionary with 'switches', 'lights', 'covers', 'binary_sensors' lists.
        Each entity includes id, name, key, and capability flags.
        
    Raises:
        HTTPException: 400 if aioesphomeapi not installed, 500 if discovery fails.
    """
    esphome = _esphome()
    if not esphome.ESPHOME_API_AVAILABLE:
        raise HTTPException(
            status_code=400, 
            detail="aioesphomeapi not installed - ESPHome API support disabled"
        )
    
    try:
        assert_target_allowed(request.host, request.port, ESPHOME_PORTS)
    except DiscoveryTargetError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err

    if MASK in (request.password, request.encryption_key):
        from boneio.core.config.yaml_util import load_config_from_file
        from boneio.webui.routes.config_core import _get_app_state

        request = unmask_esphome_credentials(
            request, load_config_from_file(_get_app_state().yaml_config_file, left_out=[])
        )

    _LOGGER.info("Discovering ESPHome entities at %s:%d", request.host, request.port)

    result = await esphome.discover_esphome_entities(
        host=request.host,
        port=request.port,
        password=request.password,
        encryption_key=request.encryption_key,
    )

    if "error" in result:
        # Logged, never returned: the native-API handshake error carries the
        # first byte of whatever answered, so "Invalid preamble 0x53" would
        # spell out the S of an SSH banner.
        _LOGGER.warning(
            "ESPHome discovery failed for %s:%d: %s",
            request.host,
            request.port,
            result["error"],
        )
        raise HTTPException(
            status_code=502,
            detail="No ESPHome device answered at that address.",
        )
    
    _LOGGER.info(
        "Discovered %d switches, %d lights, %d covers, %d binary_sensors at %s",
        len(result.get("switches", [])),
        len(result.get("lights", [])),
        len(result.get("covers", [])),
        len(result.get("binary_sensors", [])),
        request.host
    )
    
    return result


@router.get("/scan-esphome")
async def scan_esphome_network(timeout: float = 3.0):
    """
    Scan the local network for ESPHome devices using mDNS.
    
    Args:
        timeout: How long to scan in seconds (default 3.0, max 10.0)
        
    Returns:
        Dictionary with 'devices' list containing found devices.
        Each device has 'name', 'host', 'ip', 'port' fields.
        
    Raises:
        HTTPException: 400 if zeroconf not installed, 500 if scan fails.
    """
    if not _esphome().ZEROCONF_AVAILABLE:
        raise HTTPException(
            status_code=400, 
            detail="zeroconf not installed - mDNS discovery disabled"
        )
    
    # Limit timeout to reasonable range
    timeout = min(max(timeout, 1.0), 10.0)
    
    _LOGGER.info("Scanning network for ESPHome devices (timeout: %.1fs)", timeout)
    
    result = await _esphome().scan_esphome_devices(timeout=timeout)
    
    if "error" in result:
        raise HTTPException(status_code=500, detail=result["error"])
    
    _LOGGER.info("Found %d ESPHome device(s)", len(result.get("devices", [])))
    
    return result


class WLEDDiscoverRequest(BaseModel):
    """Model for WLED discovery request."""
    
    host: str
    port: int = 80


@router.post("/discover-wled")
async def discover_wled(request: WLEDDiscoverRequest):
    """
    Discover segments on a WLED device.
    
    Connects to the WLED device via HTTP JSON API and retrieves
    available segments with their configuration.
    
    Args:
        request: WLED connection parameters (host, port)
        
    Returns:
        Dictionary with device info and 'segments' list.
        
    Raises:
        HTTPException: 500 if discovery fails.
    """
    try:
        assert_target_allowed(request.host, request.port, WLED_PORTS)
    except DiscoveryTargetError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err

    _LOGGER.info("Discovering WLED segments at %s:%d", request.host, request.port)

    result = await _wled().discover_wled_info(
        host=request.host,
        port=request.port,
    )

    if "error" in result:
        # The upstream error is logged, never returned. Handing it back would
        # make an HTTP probe a banner grabber: when SSH answers, "Bad status
        # line" carries its version string.
        _LOGGER.warning(
            "WLED discovery failed for %s:%d: %s",
            request.host,
            request.port,
            result["error"],
        )
        raise HTTPException(
            status_code=502,
            detail="No WLED device answered at that address.",
        )
    
    _LOGGER.info(
        "Discovered WLED '%s' with %d segments at %s",
        result.get("name", "unknown"),
        len(result.get("segments", [])),
        request.host
    )
    
    return result


@router.get("/scan-wled")
async def scan_wled_network(timeout: float = 3.0):
    """
    Scan the local network for WLED devices using mDNS.
    
    Args:
        timeout: How long to scan in seconds (default 3.0, max 10.0)
        
    Returns:
        Dictionary with 'devices' list containing found devices.
        Each device has 'name', 'host', 'ip', 'port' fields.
        
    Raises:
        HTTPException: 400 if zeroconf not installed, 500 if scan fails.
    """
    if not _wled().ZEROCONF_AVAILABLE:
        raise HTTPException(
            status_code=400, 
            detail="zeroconf not installed - mDNS discovery disabled"
        )
    
    # Limit timeout to reasonable range
    timeout = min(max(timeout, 1.0), 10.0)
    
    _LOGGER.info("Scanning network for WLED devices (timeout: %.1fs)", timeout)
    
    result = await _wled().scan_wled_devices(timeout=timeout)
    
    if "error" in result:
        raise HTTPException(status_code=500, detail=result["error"])
    
    _LOGGER.info("Found %d WLED device(s)", len(result.get("devices", [])))
    
    return result


# Must stay above "/{device_id}": Starlette matches in registration order,
# so the catch-all would otherwise bind device_id="wled_info" and 404.
@router.get("/wled_info")
async def get_all_wled_info() -> dict[str, dict[str, Any]]:
    """Get cached WLED metadata for all devices.

    Returns:
        Dict mapping device_id to {effects, palettes, segments}.
    """
    from boneio.core.remote.wled_cache import get_all_metadata

    return get_all_metadata()


@router.get("/{device_id}")
async def get_remote_device(device_id: str, manager: Manager = Depends(get_manager)):
    """
    Get a specific remote device by ID.
    
    Args:
        device_id: ID of the remote device.
        
    Returns:
        Remote device configuration.
        
    Raises:
        HTTPException: 404 if device not found.
    """
    if not manager.remote_devices:
        raise HTTPException(status_code=404, detail="Remote devices not configured")
    
    device = manager.remote_devices.get_device(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Remote device not found")
    
    return device.to_dict()


def _link(device: RemoteDevice) -> dict[str, str]:
    """``link`` of a controller over its native API: not ``connected``, its lists are those last stored."""
    return {"link": cast(Any, device).link.value} if device.protocol is RemoteDeviceProtocol.BONEIO_API else {}


@router.get("/{device_id}/outputs")
async def get_remote_device_outputs(device_id: str, manager: Manager = Depends(get_manager)):
    """
    Get available outputs for a remote device.
    
    Args:
        device_id: ID of the remote device.
        
    Returns:
        List of available outputs.
        
    Raises:
        HTTPException: 404 if device not found.
    """
    if not manager.remote_devices:
        raise HTTPException(status_code=404, detail="Remote devices not configured")
    
    device = manager.remote_devices.get_device(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Remote device not found")
    
    return {"outputs": device.outputs, **_link(device)}


@router.get("/{device_id}/covers")
async def get_remote_device_covers(device_id: str, manager: Manager = Depends(get_manager)):
    """
    Get available covers for a remote device.
    
    Args:
        device_id: ID of the remote device.
        
    Returns:
        List of available covers.
        
    Raises:
        HTTPException: 404 if device not found.
    """
    if not manager.remote_devices:
        raise HTTPException(status_code=404, detail="Remote devices not configured")
    
    device = manager.remote_devices.get_device(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Remote device not found")
    
    return {"covers": device.covers, **_link(device)}


def _refuse_blocked_turn_on(
    manager: Manager, device_id: str, output_id: str, command: str, brightness: int | None = None
) -> None:
    """Refuse a command sent to a device's output past the entry that drives it.

    A ``remote_outputs`` entry on the same output is what holds its interlock:
    a command that would turn the output on goes through the entry's check.

    Raises:
        HTTPException: 409 when the entry's interlock or removal blocks it.
    """
    outputs = getattr(manager, "outputs", None)
    for output in (outputs.get_all_outputs().values() if outputs is not None else ()):
        if (
            isinstance(output, RemoteOutputBase)
            and output.device_id == device_id
            and output.output_id_on_device == output_id
            and output.may_turn_on(command, brightness)
            and not output.check_interlock()
        ):
            raise HTTPException(
                status_code=409,
                detail=f"'{output.name}' cannot be turned on: its interlock group has another output on.",
            )


def _zigbee_command(setting: Any, value: Any) -> tuple[str, int | None] | None:
    """The output command a property set amounts to, for the entity's interlock; None when it turns nothing on."""
    entity = setting.entity
    if entity.kind not in ("switch", "light", "climate"):
        return None
    if setting.feature == "brightness":
        return "SET_BRIGHTNESS", value
    if setting.feature is not None:
        return None
    if entity.kind == "climate":
        return ("OFF" if value == "off" else "ON"), None
    if value == "TOGGLE":
        return "TOGGLE", None
    return ("ON" if value == (entity.value_on if entity.value_on is not None else "ON") else "OFF"), None


@router.post("/{device_id}/output/{output_id}/action")
async def control_remote_output(
    device_id: str,
    output_id: str,
    action_data: RemoteOutputAction,
    manager: Manager = Depends(get_manager),
):
    """
    Control an output on a remote device.
    
    Args:
        device_id: ID of the remote device.
        output_id: ID of the output to control.
        action_data: Action to perform (ON, OFF, TOGGLE).
        
    Returns:
        Status response.
        
    Raises:
        HTTPException: 404 if device not found, 400 if invalid action, 409
            when an entry on the output is blocked by its interlock.
    """
    if not manager.remote_devices:
        raise HTTPException(status_code=404, detail="Remote devices not configured")
    
    action = action_data.action.upper()
    if action not in ["ON", "OFF", "TOGGLE"]:
        raise HTTPException(status_code=400, detail="Invalid action. Must be ON, OFF, or TOGGLE")
    
    _refuse_blocked_turn_on(manager, device_id, output_id, action)
    success = await manager.remote_devices.control_output(
        device_id=device_id,
        output_id=output_id,
        action=action,
    )
    
    if not success:
        raise HTTPException(status_code=500, detail="Failed to send command to remote device")
    
    return {"status": "success"}


@router.post("/{device_id}/zigbee/set")
async def set_zigbee_properties(
    device_id: str,
    body: ZigbeeSet,
    request: Request,
    manager: Manager = Depends(get_manager),
):
    """Set properties of one device on a Zigbee2MQTT bridge, with no entry for it.

    Only properties the device marks settable (with a light's or cover's
    brightness, colour, position and tilt) pass, each with a value the
    device's exposes allow. Only an administrator changes the device's own
    settings; anyone else operates it: state, features, mode and setpoint.
    With authentication switched off there is no role and everyone is an
    administrator, as on every other route. ``ok`` is False when the device
    is out of reach and nothing was sent.

    Raises:
        HTTPException: 404 for no such bridge or device; 422 for an empty
            payload, a property that cannot be set or a value it does not
            take; 403 for a non-administrator changing a setting; 409 when
            it would turn on an entity whose ``remote_outputs`` entry is
            blocked by its interlock.
    """
    device = manager.remote_devices.get_device(device_id) if manager.remote_devices else None
    if device is None or device.protocol != RemoteDeviceProtocol.ZIGBEE2MQTT:
        raise HTTPException(status_code=404, detail="No Zigbee2MQTT bridge with that id is configured.")
    settings = cast(Any, device).settings(body.ieee)
    if settings is None:
        raise HTTPException(status_code=404, detail="The bridge lists no device with that IEEE address.")
    if not body.payload:
        raise HTTPException(status_code=422, detail="Nothing to set.")
    refused = sorted(set(body.payload) - settings.keys())
    if refused:
        raise HTTPException(status_code=422, detail=f"Not settable on this device: {', '.join(refused)}")
    if getattr(request.state, "role", Role.ADMIN) is not Role.ADMIN:
        settings_only = sorted(k for k in body.payload if not settings[k].control)
        if settings_only:
            raise HTTPException(
                status_code=403,
                detail=f"Only an administrator changes a device's settings: {', '.join(settings_only)}",
            )
    wrong = sorted(k for k, v in body.payload.items() if not settings[k].accepts(v))
    if wrong:
        raise HTTPException(status_code=422, detail=f"A value this device does not take: {', '.join(wrong)}")
    for key, value in body.payload.items():
        command = _zigbee_command(settings[key], value)
        if command is not None:
            _refuse_blocked_turn_on(manager, device_id, settings[key].entity.key, *command)
    return {"ok": await cast(Any, device).set_property(body.ieee, body.payload)}


@router.post("/{device_id}/cover/{cover_id}/action")
async def control_remote_cover(
    device_id: str,
    cover_id: str,
    action_data: RemoteCoverAction,
    manager: Manager = Depends(get_manager),
):
    """
    Control a cover on a remote device.
    
    Args:
        device_id: ID of the remote device.
        cover_id: ID of the cover to control.
        action_data: Action to perform (OPEN, CLOSE, STOP, TOGGLE, SET_POSITION, TILT) and its value.
        
    Returns:
        Status response.
        
    Raises:
        HTTPException: 404 if device not found, 400 if invalid action.
    """
    if not manager.remote_devices:
        raise HTTPException(status_code=404, detail="Remote devices not configured")
    
    action = action_data.action.upper()
    valid_actions = ["OPEN", "CLOSE", "STOP", "TOGGLE", "TOGGLE_OPEN", "TOGGLE_CLOSE", "SET_POSITION", "TILT"]
    if action not in valid_actions:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid action. Must be one of: {', '.join(valid_actions)}"
        )
    
    # Only with its own action: the devices read a value ahead of the action,
    # and a STOP must not become a movement.
    kwargs: dict[str, Any] = {
        "SET_POSITION": {"position": action_data.position}, "TILT": {"tilt_position": action_data.tilt_position},
    }.get(action, {})
    if None in kwargs.values():
        raise HTTPException(status_code=400, detail=f"{action} needs a value")

    manager.cancel_tilt_restore(device_id, cover_id)
    success = await manager.remote_devices.control_cover(
        device_id=device_id,
        cover_id=cover_id,
        action=action,
        **kwargs,
    )
    
    if not success:
        raise HTTPException(status_code=500, detail="Failed to send command to remote device")
    
    return {"status": "success"}


@router.get("/{device_id}/wled_info")
async def get_wled_device_info(device_id: str) -> dict[str, Any]:
    """Get cached WLED metadata (effects, palettes, segments) for a device.

    This data is auto-populated from the WLED API on device connect
    and stored in ``.wled_cache.json`` instead of config.yaml for performance.

    Args:
        device_id: WLED device identifier.

    Returns:
        Dict with 'effects', 'palettes', 'segments' lists.
    """
    from boneio.core.remote.wled_cache import get_device_metadata

    metadata = get_device_metadata(device_id)
    if not metadata:
        raise HTTPException(
            status_code=404,
            detail=f"No cached WLED metadata for device '{device_id}'",
        )
    return metadata


@router.post("/{device_id}/refresh_wled_cache")
async def refresh_wled_cache(
    device_id: str,
    manager: Manager = Depends(get_manager),
) -> dict[str, Any]:
    """Re-fetch effects, palettes, and segments from a WLED device and update cache.

    Connects to the WLED device (via loaded device manager or config),
    queries the WLED ``/json`` API, and persists the result to
    ``.wled_cache.json`` under the correct ``device_id``.

    Args:
        device_id: WLED device identifier.

    Returns:
        Updated metadata dict with 'effects', 'palettes', 'segments'.

    Raises:
        HTTPException: 404 if device not found, 500 if fetch fails.
    """
    from boneio.core.remote.wled import WLEDRemoteDevice
    from boneio.core.remote.wled_cache import update_device_metadata

    # Try to use loaded device first
    device = manager.remote_devices.get_device(device_id)
    if device is not None and isinstance(device, WLEDRemoteDevice):
        _LOGGER.info("Refreshing WLED cache for '%s' via loaded device", device_id)
        try:
            result = await device.discover_info()
            if "error" in result:
                raise HTTPException(status_code=500, detail=result["error"])
            # discover_info() already updates cache via self._id
            return {
                "effects": result.get("effects", []),
                "palettes": result.get("palettes", []),
                "segments": result.get("segments", []),
            }
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    # Fallback: read host/port from config and create temporary device
    config = manager._config_helper.get_config()
    device_configs = config.get("remote_devices", [])
    dev_cfg = None
    for cfg in device_configs:
        if cfg.get("id") == device_id:
            dev_cfg = cfg
            break

    if dev_cfg is None or dev_cfg.get("protocol") != "wled":
        raise HTTPException(
            status_code=404,
            detail=f"WLED device '{device_id}' not found in config",
        )

    wled_cfg = dev_cfg.get("wled", {})
    host = wled_cfg.get("host", "")
    port = wled_cfg.get("port", 80)

    if not host:
        raise HTTPException(
            status_code=400,
            detail=f"WLED device '{device_id}' has no host configured",
        )

    _LOGGER.info("Refreshing WLED cache for '%s' via config (host=%s)", device_id, host)
    temp = WLEDRemoteDevice(id=device_id, name=device_id, host=host, port=port)
    try:
        result = await temp.discover_info()
        if "error" in result:
            raise HTTPException(status_code=500, detail=result["error"])

        # discover_info() saves cache under temp._id which is device_id — correct!
        return {
            "effects": result.get("effects", []),
            "palettes": result.get("palettes", []),
            "segments": result.get("segments", []),
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await temp.close()

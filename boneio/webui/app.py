"""BoneIO Web UI - Main Application."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
from pathlib import Path
from typing import TYPE_CHECKING

# Import FastAPI
from fastapi import Depends, FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.types import Receive, Scope, Send
from starlette.websockets import WebSocketState

from boneio.components.input import RemoteInputBase
from boneio.const import COVER, NONE, VIRTUAL_SWITCH
from boneio.core.auth.api_keys import ApiKeyStore
from boneio.core.auth.migration import migrate_legacy_auth
from boneio.core.auth.store import UserStore, UserStoreError
from boneio.core.config import ConfigHelper
from boneio.core.config.provenance import was_configured_before
from boneio.core.events import GracefulExit
from boneio.core.manager import Manager
from boneio.webui.static_assets import HashedAssets
from boneio.models import (
    CoverState,
    GroupState,
    InputState,
    OutputState,
    SensorState,
)
from boneio.models.events import (
    CoverEvent,
    Event,
    GroupEvent,
    InputEvent,
    ModbusDeviceEvent,
    ModbusStatusEvent,
    OutputEvent,
    SensorEvent,
)
from boneio.models.state import ModbusDeviceState
from boneio.version import __version__
from boneio.webui.middleware.body_limit import ExemptBodyLimitMiddleware
from boneio.webui.middleware.csrf import CSRFMiddleware
from boneio.webui.middleware.proxy import TrustedProxyMiddleware
from boneio.webui import security_events
from boneio.webui.security_headers import apply_security_headers
from boneio.webui.middleware.auth import (
    REAUTH_BODY,
    AuthMiddleware,
    ReauthRequired,
    is_auth_required,
    set_allow_anonymous,
    set_auth_config,
    set_jwt_secret,
    set_key_store,
    set_user_store,
)

# Import routes
from boneio.webui.routes import (
    accounts_router,
    api_keys_router,
    proposals_router,
    learn_router,
    mcp_router,
    remote_add_router,
    usage_router,
    auth_router,
    can_router,
    config_router,
    covers_router,
    dashboard_router,
    entities_router,
    dev_fake_device_router,
    irrigation_router,
    migrations_router,
    modbus_router,
    nodered_router,
    onboarding_router,
    os_update_router,
    proxy_router,
    mqtt_reference_router,
    mqtt_tls_router,
    outputs_router,
    remote_devices_router,
    diagnostics_router,
    schedule_router,
    security_router,
    sensors_router,
    sun_router,
    system_router,
    templates_router,
    tools_router,
    update_router,
)
from boneio.webui.routes import config as config_module
from boneio.webui.routes import onboarding as onboarding_module
from boneio.webui.routes import diagnostics as diagnostics_module
from boneio.webui.routes import mqtt_tls as mqtt_tls_module
from boneio.webui.routes import learn as learn_module
from boneio.webui.routes import security as security_module
from boneio.webui.routes import system as system_module

# Import WebSocket manager
from boneio.webui.websocket_manager import SESSION_RECHECK_SECONDS, WebSocketManager

if TYPE_CHECKING:
    from boneio.webui.web_server import WebServer

_LOGGER = logging.getLogger(__name__)


class BoneIOApp(FastAPI):
    """Custom FastAPI application with lifecycle management."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._loop = None

    async def shutdown_handler(self):
        """Handle application shutdown."""
        _LOGGER.debug("Shutting down All WebSocket connections...")
        if hasattr(self.state, "websocket_manager"):
            await self.state.websocket_manager.close_all()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Handle ASGI calls with proper lifespan support."""
        message = None
        if scope["type"] == "lifespan":
            try:
                while True:
                    message = await receive()
                    if message["type"] == "lifespan.startup":
                        try:
                            await send({"type": "lifespan.startup.complete"})
                        except Exception as e:
                            await send({"type": "lifespan.startup.failed", "message": str(e)})
                    elif message["type"] == "lifespan.shutdown":
                        try:
                            _LOGGER.debug("Starting lifespan shutdown...")
                            await self.shutdown_handler()
                            _LOGGER.debug("WebSocket connections closed, sending shutdown complete...")
                            await send({"type": "lifespan.shutdown.complete"})
                            _LOGGER.debug("Lifespan shutdown complete sent.")
                        except Exception as e:
                            _LOGGER.error("Error during lifespan shutdown: %s", e)
                            await send({"type": "lifespan.shutdown.failed", "message": str(e)})
                        return
            except (asyncio.CancelledError, GracefulExit):
                _LOGGER.debug("GracefulExit during lifespan, cleaning up...")
                await self.shutdown_handler()
                _LOGGER.debug("Lifespan cleanup complete.")
                return
        with contextlib.suppress(Exception):
            await super().__call__(scope, receive, send)


# Create FastAPI application
#
# The interactive docs are off. AuthMiddleware only gates paths under /api, so
# /docs, /redoc and /openapi.json sat outside it entirely and answered without
# a token on a device that otherwise requires one — handing anyone on the
# network a 150KB map of every route, parameter and schema. Nothing in the
# product needs them at runtime; a developer can set BONEIO_DEV to get them
# back.
_DEV_MODE = bool(os.environ.get("BONEIO_DEV"))

app = BoneIOApp(
    title="BoneIO API",
    description="BoneIO API for managing inputs, outputs, and sensors",
    version=__version__,
    docs_url="/docs" if _DEV_MODE else None,
    redoc_url="/redoc" if _DEV_MODE else None,
    openapi_url="/openapi.json" if _DEV_MODE else None,
)


@app.exception_handler(ReauthRequired)
async def _reauth_required(request, exc):
    return JSONResponse(status_code=403, content=REAUTH_BODY)


# Dependency to get manager instance
def get_manager():
    """Get manager instance."""
    return app.state.manager


def get_config_helper():
    """Get config helper instance."""
    return app.state.config_helper


# Include routers
app.include_router(auth_router)
app.include_router(accounts_router)
app.include_router(api_keys_router)
app.include_router(proposals_router)
app.include_router(mcp_router)
app.include_router(learn_router)
app.include_router(remote_add_router)
app.include_router(usage_router)
app.include_router(entities_router)
app.include_router(outputs_router)
app.include_router(covers_router)
app.include_router(dashboard_router)
app.include_router(irrigation_router)
app.include_router(system_router)
app.include_router(config_router)
app.include_router(update_router)
app.include_router(modbus_router)
app.include_router(sensors_router)
app.include_router(security_router)
app.include_router(diagnostics_router)
app.include_router(nodered_router)
app.include_router(onboarding_router)
app.include_router(os_update_router)
app.include_router(proxy_router)
app.include_router(can_router)
app.include_router(remote_devices_router)
app.include_router(templates_router)
app.include_router(tools_router)
app.include_router(migrations_router)
app.include_router(mqtt_reference_router)
app.include_router(mqtt_tls_router)
app.include_router(sun_router)
app.include_router(schedule_router)

if os.environ.get("BONEIO_DEV"):
    app.include_router(dev_fake_device_router)


# Override get_manager dependency in routers using FastAPI dependency_overrides
from boneio.webui.routes import can as can_module
from boneio.webui.routes import covers as covers_module
from boneio.webui.routes import dashboard as dashboard_module
from boneio.webui.routes import irrigation as irrigation_module
from boneio.webui.routes import migrations as migrations_module
from boneio.webui.routes import modbus as modbus_module
from boneio.webui.routes import mqtt_reference as mqtt_reference_module
from boneio.webui.routes import outputs as outputs_module
from boneio.webui.routes import remote_devices as remote_devices_module
from boneio.webui.routes import schedule as schedule_module
from boneio.webui.routes import sensors as sensors_module
from boneio.webui.routes import sun as sun_module
from boneio.webui.routes import templates as templates_module
from boneio.webui.routes import tools as tools_module
from boneio.webui.routes import update as update_module

# Use dependency_overrides to replace the placeholder get_manager functions
app.dependency_overrides[outputs_module.get_manager] = get_manager
app.dependency_overrides[can_module.get_manager] = get_manager
app.dependency_overrides[covers_module.get_manager] = get_manager
app.dependency_overrides[dashboard_module.get_manager] = get_manager
app.dependency_overrides[irrigation_module.get_manager] = get_manager
app.dependency_overrides[modbus_module.get_manager] = get_manager
app.dependency_overrides[sensors_module.get_manager] = get_manager
app.dependency_overrides[remote_devices_module.get_manager] = get_manager
app.dependency_overrides[update_module.get_manager] = get_manager
app.dependency_overrides[migrations_module._get_manager] = get_manager
app.dependency_overrides[templates_module.get_manager] = get_manager
app.dependency_overrides[tools_module.get_manager] = get_manager
app.dependency_overrides[mqtt_reference_module.get_manager] = get_manager
app.dependency_overrides[sun_module.get_manager] = get_manager
app.dependency_overrides[schedule_module.get_manager] = get_manager

if os.environ.get("BONEIO_DEV"):
    from boneio.webui.routes import dev_fake_device as dev_fake_device_module
    app.dependency_overrides[dev_fake_device_module.get_manager] = get_manager

system_module.set_config_helper_getter(get_config_helper)


# ============================================================================
# WebSocket State Callback and Listeners
# ============================================================================


async def boneio_state_changed_callback(event: Event):
    """Callback when BoneIO state changes."""
    websocket_manager: WebSocketManager = app.state.websocket_manager
    await websocket_manager.broadcast_state(event)


def add_all_websocket_listeners(boneio_manager: Manager):
    """Add global WebSocket listeners for all entity types.

    Uses global listeners (entity_id="") to receive events from all entities,
    including dynamically added ones after reload. This is the preferred approach
    as it doesn't require re-registering listeners when entities are added/removed.
    """
    # Output events (relays, switches, lights, etc.)
    boneio_manager.event_bus.add_event_listener(
        event_type="output",
        entity_id="",
        listener_id="ws_output_global",
        target=boneio_state_changed_callback,
    )

    # Output group events
    boneio_manager.event_bus.add_event_listener(
        event_type="group",
        entity_id="",
        listener_id="ws_group_global",
        target=boneio_state_changed_callback,
    )

    # Cover events
    boneio_manager.event_bus.add_event_listener(
        event_type="cover",
        entity_id="",
        listener_id="ws_cover_global",
        target=boneio_state_changed_callback,
    )

    # Input events (buttons, binary sensors)
    boneio_manager.event_bus.add_event_listener(
        event_type="input",
        entity_id="",
        listener_id="ws_input_global",
        target=boneio_state_changed_callback,
    )

    # Schedule events (ran, re-planned, switched on or off)
    boneio_manager.event_bus.add_event_listener(
        event_type="schedule",
        entity_id="",
        listener_id="ws_schedule_global",
        target=boneio_state_changed_callback,
    )

    # Modbus device events
    boneio_manager.event_bus.add_event_listener(
        event_type="modbus_device",
        entity_id="",
        listener_id="ws_modbus_global",
        target=boneio_state_changed_callback,
    )

    # Modbus device status (a device starts or stops failing)
    boneio_manager.event_bus.add_event_listener(
        event_type="modbus_status",
        entity_id="",
        listener_id="ws_modbus_status_global",
        target=boneio_state_changed_callback,
    )

    # Sensor events (temperature, power, etc.)
    boneio_manager.event_bus.add_event_listener(
        event_type="sensor",
        entity_id="",
        listener_id="ws_sensor_global",
        target=boneio_state_changed_callback,
    )


def remove_all_websocket_listeners(boneio_manager: Manager):
    """Remove all global WebSocket listeners."""
    boneio_manager.event_bus.remove_event_listener(event_type="output", listener_id="ws_output_global")
    boneio_manager.event_bus.remove_event_listener(event_type="group", listener_id="ws_group_global")
    boneio_manager.event_bus.remove_event_listener(event_type="cover", listener_id="ws_cover_global")
    boneio_manager.event_bus.remove_event_listener(event_type="input", listener_id="ws_input_global")
    boneio_manager.event_bus.remove_event_listener(event_type="modbus_device", listener_id="ws_modbus_global")
    boneio_manager.event_bus.remove_event_listener(event_type="modbus_status", listener_id="ws_modbus_status_global")
    boneio_manager.event_bus.remove_event_listener(event_type="sensor", listener_id="ws_sensor_global")
    boneio_manager.event_bus.remove_event_listener(event_type="schedule", listener_id="ws_schedule_global")


async def broadcast_initial_states(boneio_manager: Manager) -> None:
    """Push the current state of every entity to every connected panel.

    The same payloads a client receives when its socket opens, sent to the
    clients that are already connected. Used after a configuration reload,
    where the panels have just been told to clear the sections being reloaded
    and have nothing to refill them with.

    Never raises: a panel that has gone away must not turn a successful reload
    into a failed request.

    Args:
        boneio_manager: Manager holding the entities to describe.
    """
    manager = getattr(app.state, "websocket_manager", None)
    if manager is None:
        return

    for websocket in list(manager.active_connections):
        try:
            await send_initial_states(websocket, boneio_manager)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Could not send states to a panel: %s", err)


# ============================================================================
# WebSocket Endpoint
# ============================================================================


async def send_initial_states(
    websocket: WebSocket,
    boneio_manager: Manager,
) -> bool:
    """
    Send initial states of all entities to WebSocket client.

    This function is called on initial connection and can be triggered
    again by sending 'request_state' message to resync after reconnection.

    Args:
        websocket: WebSocket connection
        boneio_manager: BoneIO manager instance

    Returns:
        True if all states sent successfully, False if connection lost
    """

    loop = asyncio.get_running_loop()
    yield_at = loop.time() + 0.02

    async def send_state_update(update: Event) -> bool:
        """Send state update and return True if successful."""
        nonlocal yield_at
        # A writable WebSocket can send the whole snapshot without suspending.
        # Let timers and input callbacks run between short bursts.
        if loop.time() >= yield_at:
            await asyncio.sleep(0)
            yield_at = loop.time() + 0.02
        try:
            if websocket.application_state == WebSocketState.CONNECTED:
                await websocket.send_json(update.model_dump())
                return True
        except (BrokenPipeError, ConnectionResetError):
            _LOGGER.debug("Client disconnected during state update")
        except Exception as e:
            _LOGGER.error(f"Error sending state update: {type(e).__name__} - {e}")
        return False

    try:
        # Send startup status if startup is still in progress
        if not boneio_manager._startup_complete:
            try:
                if websocket.application_state == WebSocketState.CONNECTED:
                    await websocket.send_json(
                        {
                            "event_type": "startup_status",
                            "status": boneio_manager._startup_status,
                            "message": boneio_manager._startup_status,
                            "complete": False,
                        }
                    )
            except Exception as e:
                _LOGGER.debug(f"Error sending startup status: {e}")

        # Send inputs
        for input_ in boneio_manager.inputs.get_inputs_list():
            try:
                input_state = InputState(
                    name=input_.name,
                    state=input_.last_state,
                    type=input_.input_type,
                    pin=input_.pin,
                    timestamp=input_.last_press_timestamp,
                    boneio_input=input_.boneio_input,
                    area=input_.area,
                    remote=isinstance(input_, RemoteInputBase),
                )
                update = InputEvent(
                    entity_id=input_.id,
                    state=input_state,
                    click_type=None,
                    duration=None,
                )
                if not await send_state_update(update):
                    return False
            except Exception as e:
                _LOGGER.error(f"Error preparing input state: {type(e).__name__} - {e}")

        # Send outputs
        for output in boneio_manager.outputs.get_all_outputs().values():
            try:
                _adj_enabled = bool(getattr(output, "adjustable_duration_enabled", False))
                output_state = OutputState(
                    id=output.id,
                    name=output.name,
                    state=output.state,
                    type=output.output_type,
                    pin=getattr(output, "pin_id", None),
                    expander_id=output.expander_id,
                    timestamp=output.last_timestamp,
                    area=getattr(output, "area", None),
                    interlock_groups=getattr(output, "_interlock_groups", []),
                    adjustable_duration=_adj_enabled,
                    adjustable_duration_value=getattr(output, "adjustable_duration", None) if _adj_enabled else None,
                    duration_min=getattr(output, "duration_min", None) if _adj_enabled else None,
                    duration_max=getattr(output, "duration_max", None) if _adj_enabled else None,
                    duration_unit=getattr(output, "duration_unit", None) if _adj_enabled else None,
                    remote=getattr(output, "is_remote", False),
                    remote_target=getattr(output, "remote_target", None),
                    brightness=getattr(output, "_brightness", None),
                )
                update = OutputEvent(entity_id=output.id, state=output_state)
                if not await send_state_update(update):
                    return False
            except Exception as e:
                _LOGGER.error(f"Error preparing output state: {type(e).__name__} - {e}")

        # Send virtual switches. They travel the output channel because to a
        # viewer they are the same shape of thing — a name that is on or off —
        # and `type` tells the panel to group them separately.
        for switch in boneio_manager.virtual_switches.all():
            try:
                update = OutputEvent(
                    entity_id=switch.id,
                    state=OutputState(
                        id=switch.id,
                        name=switch.name,
                        state=switch.state,
                        type=VIRTUAL_SWITCH,
                        expander_id=None,
                        pin=None,
                        timestamp=switch.last_timestamp,
                        area=switch.area,
                    ),
                )
                if not await send_state_update(update):
                    return False
            except Exception as e:
                _LOGGER.error(f"Error preparing virtual switch state: {type(e).__name__} - {e}")

        # Send output groups
        for group in boneio_manager.outputs.get_all_output_groups().values():
            try:
                group_state = GroupState(
                    id=group.id,
                    name=group.name,
                    state=group.state,
                    type=group.output_type,
                    timestamp=getattr(group, "last_timestamp", None),
                    area=getattr(group, "area", None),
                )
                update = GroupEvent(entity_id=group.id, state=group_state)
                if not await send_state_update(update):
                    return False
            except Exception as e:
                _LOGGER.error(f"Error preparing group state: {type(e).__name__} - {e}")

        # Send covers
        for cover in boneio_manager.covers.get_all_covers().values():
            try:
                cover_state = CoverState(
                    id=cover.id,
                    name=cover.name,
                    state=cover.state,
                    position=cover.position,
                    kind=cover.kind,
                    timestamp=cover.last_timestamp,
                    current_operation=cover.current_operation,
                    area=getattr(cover, "area", None),
                    remote_target=getattr(cover, "remote_target", None),
                    available=getattr(cover, "available", None),
                )
                if getattr(cover, "kind", None) == "venetian":
                    cover_state.tilt = getattr(cover, "tilt", 0)
                update = CoverEvent(entity_id=cover.id, state=cover_state)
                if not await send_state_update(update):
                    return False
            except Exception as e:
                _LOGGER.error(f"Error preparing cover state: {type(e).__name__} - {e}")

        # Send cover groups: they are not in get_all_covers, and a group nobody
        # moves would have no tile until a member does. An unavailable one shows
        # greyed out.
        for group in boneio_manager.covers.get_all_cover_groups().values():
            try:
                update = CoverEvent(
                    entity_id=group.id,
                    state=CoverState.model_validate(group.cover_state(), from_attributes=True),
                )
                if not await send_state_update(update):
                    return False
            except Exception as e:
                _LOGGER.error(f"Error preparing cover group state: {type(e).__name__} - {e}")

        # Send modbus sensor states
        for modbus_coordinator in boneio_manager.modbus.get_all_coordinators().values():
            if not modbus_coordinator:
                continue
            if not await send_state_update(
                ModbusStatusEvent(entity_id=modbus_coordinator._id, failing=modbus_coordinator.failing)
            ):
                return False
            for entities in modbus_coordinator.get_all_entities():
                for entity in entities.values():
                    if not modbus_coordinator.visible(entity, "panel"):
                        continue
                    try:
                        sensor_state = ModbusDeviceState(
                            id=entity.id,
                            name=entity.name,
                            state=entity.state,
                            entity_type=entity.entity_type,
                            unit=entity.unit_of_measurement,
                            timestamp=entity.last_timestamp,
                            device_group=modbus_coordinator.name,
                            coordinator_id=modbus_coordinator._id,
                            area=modbus_coordinator._area,
                            step=getattr(entity, "step", None),
                            min=getattr(entity, "min_value", None),
                            max=getattr(entity, "max_value", None),
                            confirm=modbus_coordinator.confirm_required(entity),
                        )
                        update = ModbusDeviceEvent(entity_id=entity.id, state=sensor_state)
                        if not await send_state_update(update):
                            return False
                    except Exception as e:
                        _LOGGER.error(f"Error preparing modbus sensor state: {type(e).__name__} - {e}")

            for additional_entities in modbus_coordinator.get_all_additional_entities():
                for entity in additional_entities.values():
                    if not modbus_coordinator.visible(entity, "panel"):
                        continue
                    try:
                        value_mapping = getattr(entity, "_value_mapping", None)
                        payload_on = getattr(entity, "_payload_on", None)
                        payload_off = getattr(entity, "_payload_off", None)

                        sensor_state = ModbusDeviceState(
                            id=entity.id,
                            name=entity.name,
                            state=entity.state,
                            unit=None,
                            timestamp=entity.last_timestamp if hasattr(entity, "last_timestamp") else None,
                            device_group=modbus_coordinator.name,
                            coordinator_id=modbus_coordinator._id,
                            area=modbus_coordinator._area,
                            entity_type=entity.entity_type,
                            x_mapping=value_mapping,
                            payload_on=payload_on,
                            payload_off=payload_off,
                            step=getattr(entity, "step", None),
                            confirm=modbus_coordinator.confirm_required(entity),
                        )
                        update = ModbusDeviceEvent(entity_id=entity.id, state=sensor_state)
                        if not await send_state_update(update):
                            return False
                    except Exception as e:
                        _LOGGER.error(f"Error preparing modbus additional entity state: {type(e).__name__} - {e}")

        # Send INA219 sensor states
        for single_ina_device in boneio_manager.sensors.get_ina219_sensors():
            for ina_sensor in single_ina_device.sensors.values():
                try:
                    sensor_state = SensorState(
                        id=ina_sensor.id,
                        name=ina_sensor.name,
                        state=ina_sensor.state,
                        unit=ina_sensor.unit_of_measurement,
                        timestamp=ina_sensor.last_timestamp,
                    )
                    update = SensorEvent(entity_id=ina_sensor.id, state=sensor_state)
                    if not await send_state_update(update):
                        return False
                except Exception as e:
                    _LOGGER.error(f"Error preparing INA219 sensor state: {type(e).__name__} - {e}")

        # Send INA226 sensor states (v1.0 boards)
        for single_ina_device in boneio_manager.sensors.get_ina226_sensors():
            for ina_sensor in single_ina_device.sensors.values():
                try:
                    sensor_state = SensorState(
                        id=ina_sensor.id,
                        name=ina_sensor.name,
                        state=ina_sensor.state,
                        unit=ina_sensor.unit_of_measurement,
                        timestamp=ina_sensor.last_timestamp,
                    )
                    update = SensorEvent(entity_id=ina_sensor.id, state=sensor_state)
                    if not await send_state_update(update):
                        return False
                except Exception as e:
                    _LOGGER.error(f"Error preparing INA226 sensor state: {type(e).__name__} - {e}")

        # Send temperature sensor states
        for sensor in boneio_manager.sensors.get_all_temp_sensors():
            try:
                sensor_state = SensorState(
                    id=sensor.id,
                    name=sensor.name,
                    state=sensor.state,
                    unit=sensor.unit_of_measurement,
                    timestamp=sensor.last_timestamp,
                )
                update = SensorEvent(entity_id=sensor.id, state=sensor_state)
                if not await send_state_update(update):
                    return False
            except Exception as e:
                _LOGGER.error(f"Error preparing temperature sensor state: {type(e).__name__} - {e}")

        # Send ADC sensor states
        for sensor in boneio_manager.sensors.get_adc_sensors():
            try:
                sensor_state = SensorState(
                    id=sensor.id,
                    name=sensor.name,
                    state=sensor.state,
                    unit="V",
                    timestamp=getattr(sensor, "_timestamp", None),
                )
                update = SensorEvent(entity_id=sensor.id, state=sensor_state)
                if not await send_state_update(update):
                    return False
            except Exception as e:
                _LOGGER.error(f"Error preparing ADC sensor state: {type(e).__name__} - {e}")

        # Send system sensor states (CPU, disk, memory)
        for sensor in boneio_manager.sensors.get_system_sensors():
            try:
                sensor_state = SensorState(
                    id=sensor.id,
                    name=sensor.name,
                    state=sensor.state,
                    unit=sensor.unit_of_measurement,
                    timestamp=sensor.last_timestamp,
                    attributes=sensor._attributes if hasattr(sensor, "_attributes") and sensor._attributes else None,
                )
                update = SensorEvent(entity_id=sensor.id, state=sensor_state)
                if not await send_state_update(update):
                    return False
            except Exception as e:
                _LOGGER.error(f"Error preparing system sensor state: {type(e).__name__} - {e}")

        # Send virtual energy sensor states
        for ve_sensor in boneio_manager.sensors.get_virtual_energy_sensors():
            try:
                import time

                # For power sensors: send current power and total energy
                if ve_sensor.sensor_type == "power":
                    # Current power (W)
                    power_state = SensorState(
                        id=f"{ve_sensor.id}_power",
                        name=f"{ve_sensor.name} Power",
                        state=ve_sensor.get_current_power(),
                        unit="W",
                        timestamp=int(time.time()),
                    )
                    update = SensorEvent(entity_id=f"{ve_sensor.id}_power", state=power_state)
                    if not await send_state_update(update):
                        return False
                    # Total energy (Wh)
                    energy_state = SensorState(
                        id=f"{ve_sensor.id}_energy",
                        name=f"{ve_sensor.name} Energy",
                        state=ve_sensor.get_total_energy(),
                        unit="Wh",
                        timestamp=int(time.time()),
                    )
                    update = SensorEvent(entity_id=f"{ve_sensor.id}_energy", state=energy_state)
                    if not await send_state_update(update):
                        return False
                # For water sensors: send current flow rate and total water
                elif ve_sensor.sensor_type == "water":
                    # Current flow rate (L/h)
                    flow_state = SensorState(
                        id=f"{ve_sensor.id}_flow",
                        name=f"{ve_sensor.name} Flow Rate",
                        state=ve_sensor.get_current_flow_rate(),
                        unit="L/h",
                        timestamp=int(time.time()),
                    )
                    update = SensorEvent(entity_id=f"{ve_sensor.id}_flow", state=flow_state)
                    if not await send_state_update(update):
                        return False
                    # Total water (L)
                    water_state = SensorState(
                        id=f"{ve_sensor.id}_water",
                        name=f"{ve_sensor.name} Water",
                        state=ve_sensor.get_total_water(),
                        unit="L",
                        timestamp=int(time.time()),
                    )
                    update = SensorEvent(entity_id=f"{ve_sensor.id}_water", state=water_state)
                    if not await send_state_update(update):
                        return False
            except Exception as e:
                _LOGGER.error(f"Error preparing virtual energy sensor state: {type(e).__name__} - {e}")

        # After a reload the panel keeps what it shows until here, then drops
        # what was not sent again.
        if websocket.application_state != WebSocketState.CONNECTED:
            return False
        await websocket.send_json({"event_type": "states_sent"})
        return True

    except WebSocketDisconnect:
        _LOGGER.info("WebSocket disconnected while sending initial states")
        return False
    except Exception as e:
        _LOGGER.error(f"Error sending initial states: {type(e).__name__} - {e}")
        return False


@app.websocket("/ws/state")
async def websocket_endpoint(websocket: WebSocket, boneio_manager: Manager = Depends(get_manager)):
    """WebSocket endpoint for all state updates."""
    websocket_manager: WebSocketManager = app.state.websocket_manager
    try:
        if await websocket_manager.connect(websocket):
            _LOGGER.debug("New WebSocket connection established")

            # Send initial states
            if not await send_initial_states(websocket, boneio_manager):
                return

            if websocket.application_state == WebSocketState.CONNECTED:
                _LOGGER.debug("Initial states sent, setting up event listeners")
                add_all_websocket_listeners(boneio_manager=boneio_manager)

                # Keep connection alive and handle messages
                loop = asyncio.get_running_loop()
                checked = loop.time()
                while True:
                    # By the clock, not only when quiet: a chatty client never times out.
                    if loop.time() - checked >= SESSION_RECHECK_SECONDS:
                        checked = loop.time()
                        if not websocket_manager.session_still_valid(websocket):
                            with contextlib.suppress(Exception):
                                await websocket.close(code=4001, reason="Session ended")
                            await websocket_manager.disconnect(websocket)
                            break
                    try:
                        data = await asyncio.wait_for(websocket.receive_text(), timeout=1.0)
                        if data == "ping":
                            await websocket.send_text("pong")
                        elif data == "request_state":
                            # Client requested full state resync (e.g., after reconnection)
                            _LOGGER.debug("Client requested state resync")
                            if not await send_initial_states(websocket, boneio_manager):
                                break
                    except TimeoutError:
                        if websocket.application_state != WebSocketState.CONNECTED:
                            _LOGGER.debug("WebSocket no longer connected, exiting loop")
                            break
                        continue
    except asyncio.CancelledError:
        _LOGGER.debug("WebSocket connection cancelled during setup")
        await websocket_manager.disconnect(websocket)
        raise
    except WebSocketDisconnect as err:
        _LOGGER.debug("WebSocket connection exiting gracefully %s", err)
        await websocket_manager.disconnect(websocket)
    except KeyboardInterrupt:
        _LOGGER.info("WebSocket connection interrupted by user.")
    except Exception as e:
        _LOGGER.error(f"Unexpected error in WebSocket handler: {type(e).__name__} - {e}")
    finally:
        _LOGGER.debug("Cleaning up WebSocket connection")
        await websocket_manager.disconnect(websocket)
        if not websocket_manager.active_connections:
            remove_all_websocket_listeners(boneio_manager=boneio_manager)


# ============================================================================
# Application Initialization
# ============================================================================


def init_app(
    manager: Manager,
    yaml_config_file: str,
    config_helper: ConfigHelper,
    auth_config: dict | None = None,
    jwt_secret: str | None = None,
    web_server: WebServer | None = None,
    initial_config: dict | None = None,
    web_security: dict | None = None,
) -> BoneIOApp:
    """
    Initialize the FastAPI application with manager.

    Args:
        manager: BoneIO manager instance.
        yaml_config_file: Path to YAML config file.
        config_helper: ConfigHelper instance.
        auth_config: Authentication configuration.
        web_security: The ``web.security`` section, carrying the optional CSP
            frame-ancestors policy.
        jwt_secret: JWT secret for token signing.
        web_server: WebServer instance.
        initial_config: Pre-parsed config to populate cache.

    Returns:
        Configured BoneIOApp instance.
    """
    # Set JWT secret
    if auth_config is None:
        auth_config = {}
    if not jwt_secret:
        jwt_secret = secrets.token_hex(32)

    # Set JWT secret in auth middleware so it uses the same secret as WebSocket
    set_jwt_secret(jwt_secret)

    # Accounts live in users.json next to config.yaml. Build the store before
    # anything reads the auth state, then move a pre-1.6 web.auth block across
    # so upgrading never costs the owner their login.
    user_store = UserStore.for_config_file(yaml_config_file)
    migration_info: dict | None = None
    try:
        user_store.load()
        migration = migrate_legacy_auth(user_store, auth_config)
        if migration:
            migration_info = {
                "username": migration.username,
                "used_secret_file": migration.used_secret_file,
            }
        # Whether the first-run wizard may offer the steps that assume a blank
        # device — the import, and the one that replaces the whole event
        # section.
        #
        # This used to be read off the web.auth block alone, which was wrong in
        # the direction that costs the owner their configuration: most 1.5.x
        # controllers never had web authentication, so an upgraded device with
        # a full config.yaml looked exactly like a fresh one. Freshness is now
        # something that has to be shown, not assumed — see
        # boneio.core.config.provenance.
        onboarding_module.set_configured_before(
            was_configured_before(
                yaml_config_file,
                had_legacy_auth=bool(migration)
                or migration.reason == "incomplete_legacy_auth",
            )
        )
    except UserStoreError as err:
        # Refusing to start would brick the UI over a file the user can fix,
        # but the store must not be silently treated as empty either — that
        # would reopen first-admin creation on a device that has an owner.
        # is_auth_required() fails closed on a store it cannot read.
        _LOGGER.error("Account store is unusable: %s", err)

    set_user_store(user_store)
    set_key_store(ApiKeyStore.beside(user_store))
    onboarding_module.set_user_store(user_store)
    onboarding_module.set_config_dir(os.path.dirname(os.path.abspath(yaml_config_file)))
    onboarding_module.set_legacy_migration(migration_info)

    # Explicit opt-out of authentication. Never exposed in the UI: see the note
    # on _allow_anonymous in the auth middleware.
    #
    # BONEIO_DEV opts in too, so a developer running the Vite dev server against
    # a freshly flashed controller is not blocked by the wizard. It reuses this
    # one mechanism rather than adding a second bypass path, which means it
    # inherits the same limit: the moment an account exists, authentication is
    # required again. A dev box therefore still exercises the real login and the
    # real role checks — the part of the UI that depends on them stays testable.
    dev_mode = bool(os.environ.get("BONEIO_DEV"))
    allow_anonymous = bool(auth_config.get("allow_anonymous")) or dev_mode
    set_allow_anonymous(allow_anonymous)

    auth_required = is_auth_required()

    # Set app state
    app.state.manager = manager
    # Password guessing and the sessions signed out for it go to Home
    # Assistant through the manager's MQTT link.
    security_alert = getattr(manager, "security_alert", None)
    security_events.set_publisher(
        security_alert.publish_event if security_alert is not None else None
    )
    app.state.auth_config = auth_config
    app.state.yaml_config_file = yaml_config_file
    app.state.web_server = web_server
    app.state.config_helper = config_helper
    app.state.user_store = user_store
    # The function, not its value: this runs before anybody has an account on
    # a fresh device, and the answer changes the moment the first-run wizard
    # creates one. Passing the boolean left the socket refusing to negotiate
    # the token subprotocol for the rest of the process's life.
    app.state.websocket_manager = WebSocketManager(
        jwt_secret=jwt_secret, auth_required=is_auth_required
    )

    # Configure route modules with app state
    config_module.set_app_state(app.state)
    config_module.set_websocket_manager(app.state.websocket_manager)
    config_module.set_state_broadcaster(broadcast_initial_states)
    system_module.set_app_state(app.state)
    security_module.set_app_state(app.state)
    security_module.warm_system_state()
    diagnostics_module.set_app_state(app.state)
    mqtt_tls_module.set_app_state(app.state)
    # From the start, so a press made just before an agent first asks still counts.
    if manager is not None:
        learn_module.install()

    # The native API's socket, only when the configuration turns it on: off,
    # nothing of it is imported. It serves the bus the runner put in the
    # composite; with none (a CAN slave without its own network) it is not there.
    if getattr(config_helper, "native_api_enabled", False) is True:
        from boneio.core.native_api.bus import NativeApiBus
        from boneio.webui.routes import native_api as native_api_module

        # The application is module-level and init_app may run more than once.
        if not any(getattr(r, "original_router", None) is native_api_module.router for r in app.router.routes):
            app.include_router(native_api_module.router)
            # First, not after the panel's catch-all GET, which would answer
            # its HTTP routes with index.html.
            app.router.routes.insert(0, app.router.routes.pop())
        native_api_module.set_native_bus(next(
            (bus for bus in getattr(getattr(manager, "message_bus", None), "buses", ()) if isinstance(bus, NativeApiBus)), None
        ))
        native_api_module.set_websocket_manager(app.state.websocket_manager)

    # Pre-populate config cache if initial_config provided
    if initial_config is not None:
        # NOTE: no local `import os` here. The module already imports it, and a
        # function-local import makes `os` local to this whole function, so any
        # earlier use in init_app raises UnboundLocalError.
        from boneio.webui.routes.config_core import _config_cache, _get_config_mtime, api_shape

        _config_cache["data"] = api_shape(initial_config)
        _config_cache["mtime"] = _get_config_mtime(yaml_config_file)
        _LOGGER.info("Config cache pre-populated from initial_config")

    # Initialize WLED metadata cache (effects/palettes/segments)
    from boneio.core.remote.wled_cache import init_cache as init_wled_cache

    config_dir = os.path.dirname(os.path.abspath(yaml_config_file))
    init_wled_cache(config_dir)

    # Keep the legacy pair reachable for a device whose web.auth could not be
    # migrated (an unrepresentable username, say), so it can still log in.
    # Only the login pair counts: the schema's defaults (allow_anonymous) make
    # web.auth non-empty on every device, which made this an error on each
    # fresh controller.
    if auth_config.get("username") or auth_config.get("password"):
        if auth_config.get("username") and auth_config.get("password"):
            set_auth_config(auth_config)
        else:
            _LOGGER.error("Missing username or password in web.auth!")

    if dev_mode:
        # BONEIO_DEV also mounts the fake-device router and widens CORS to the
        # Vite dev server, and it lives in a systemd unit file — one copy into
        # an image and a shipped device carries developer surface. Say so on
        # every start so that never goes unnoticed.
        _LOGGER.warning(
            "SECURITY: BONEIO_DEV is set. Development routes are mounted and "
            "CORS accepts localhost dev servers. Unset it on any device that "
            "is not a development board."
        )

    # Always installed, never conditional on config.yaml. A device provisioned
    # through the first-run wizard has an admin in users.json and an empty
    # web.auth, and adding the middleware only when web.auth exists would leave
    # that device unauthenticated until the next restart. The middleware itself
    # decides per request whether credentials exist.
    app.add_middleware(AuthMiddleware)

    if not auth_required:
        if allow_anonymous:
            _LOGGER.warning(
                "SECURITY: unauthenticated access is enabled (%s). Anyone who "
                "can reach this device on the network can read its "
                "configuration, switch its outputs and reboot it, with no "
                "password. It closes by itself as soon as an account exists — "
                "run the first-run wizard, or create one with 'boneio accounts "
                "add'.",
                "BONEIO_DEV is set" if dev_mode else "web.auth.allow_anonymous",
            )
        else:
            _LOGGER.warning(
                "This device has no administrator account. The API is refusing "
                "requests until setup is finished — open the web UI to run the "
                "first-run wizard."
            )

    # Add CORS middleware — restrict to same-origin by default,
    # allow localhost dev servers when BONEIO_DEV is set.
    cors_origins: list[str] = []
    if os.environ.get("BONEIO_DEV"):
        cors_origins = [
            "http://localhost:5173",
            "http://localhost:3000",
            "http://127.0.0.1:5173",
            "http://127.0.0.1:3000",
        ]
        _LOGGER.info("CORS: dev mode — allowing origins: %s", cors_origins)

    # Refuses cross-site state changes, trusting exactly the origins CORS
    # trusts. Added before CORS so CORS ends up outermost and its headers are
    # still attached to the refusal, which is what lets the browser show it.
    app.add_middleware(CSRFMiddleware, allowed_origins=cors_origins)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=bool(cors_origins),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Security headers middleware.
    # NOTE: still no X-Frame-Options — boneIO must be embeddable in an HA
    # ingress iframe, and that header cannot name an allowed origin. Framing is
    # expressed through CSP frame-ancestors instead. Unset means the secure
    # default, which the HA add-on satisfies because it proxies; see
    # security_headers for why.
    # Passed through as configured — a list or, from an older config, a
    # string. build_csp reads both; joining here would only lose the shape.
    frame_ancestors = (web_security or {}).get("frame_ancestors")
    # Off unless the operator asked for it: the map picker is the only thing
    # that needs a third-party host in img-src, and most devices never open it.
    map_tiles = bool((web_security or {}).get("map_tiles"))
    cloud_url = config_helper.cloud_url

    @app.middleware("http")
    async def security_headers_middleware(request, call_next):
        """Add security headers to all responses."""
        response = await call_next(request)
        apply_security_headers(request, response, frame_ancestors, map_tiles, cloud_url)
        return response

    # Level 6 rather than the default 9: on a controller the last few percent
    # of size cost three times the CPU, on the event loop, for every response.
    app.add_middleware(GZipMiddleware, minimum_size=500, compresslevel=6)

    # Outside everything that could read a body: a route that takes no login
    # gets at most a small one.
    app.add_middleware(ExemptBodyLimitMiddleware)

    # Last added runs first: the real client address has to be in place before
    # anything reads it — the login throttle, the logs, the auth middleware.
    app.add_middleware(TrustedProxyMiddleware)

    return app


# ============================================================================
# Static Files Setup
# ============================================================================

APP_DIR = Path(__file__).parent
FRONTEND_DIR = APP_DIR / "frontend-dist"

if FRONTEND_DIR.exists() and (FRONTEND_DIR / "index.html").exists():
    _LOGGER.info(f"Frontend found at {FRONTEND_DIR}, mounting static files")
    app.mount("/assets", HashedAssets(directory=f"{FRONTEND_DIR}/assets"), name="assets")
    app.mount("/schema", StaticFiles(directory=f"{APP_DIR}/schema"), name="schema")

    @app.get("/manifest.webmanifest")
    async def serve_manifest():
        """Serve PWA manifest with dynamic device name.

        Uses config name (e.g. 'boneIO Black 32x10A') as the app name.
        Falls back to default 'boneIO Black'.
        """
        device_name = "boneIO Black"
        pwa_short = "boneIO"
        try:
            config_helper = app.state.config_helper
            if config_helper:
                if config_helper.name and config_helper.name != "boneio":
                    device_name = config_helper.name
                pwa_short = config_helper.pwa_name
        except Exception:
            pass
        manifest = {
            "name": device_name,
            "short_name": pwa_short,
            "description": f"{device_name} - Smart Home Controller",
            "start_url": "/",
            "display": "standalone",
            "background_color": "#1d232a",
            "theme_color": "#570df8",
            "orientation": "portrait-primary",
            "icons": [
                {
                    "src": "/boneio-192.png",
                    "sizes": "192x192",
                    "type": "image/png",
                },
                {
                    "src": "/boneio-512.png",
                    "sizes": "512x512",
                    "type": "image/png",
                },
                {
                    "src": "/boneio-512.png",
                    "sizes": "512x512",
                    "type": "image/png",
                    "purpose": "maskable",
                },
            ],
            "categories": ["utilities", "lifestyle"],
            "lang": "en",
            "dir": "ltr",
        }
        return JSONResponse(
            content=manifest,
            media_type="application/manifest+json",
            headers={"Cache-Control": "public, max-age=300"},
        )

    @app.get("/sw.js")
    async def serve_sw():
        """Serve PWA service worker."""
        return FileResponse(
            f"{FRONTEND_DIR}/sw.js",
            media_type="application/javascript",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    #: FastAPI's own schema and docs routes. In dev mode they are registered
    #: ahead of this catch-all and answer first; otherwise nothing should.
    _API_DOC_PATHS = frozenset(
        {"docs", "docs/oauth2-redirect", "redoc", "openapi.json", "openapi.yaml"}
    )

    @app.get("/{filename:path}")
    async def serve_react_app(filename: str):
        """Serve static files from frontend-dist, fallback to index.html for SPA routing.

        Hashed assets never get here: the /assets mount (HashedAssets) serves
        them. index.html (SPA fallback) is never cached to prevent stale
        versions being served through Cloudflare Tunnel or other caching proxies.
        """
        # Matched loosely — a trailing slash or capitals reach the same
        # fallback, and a scanner tries both.
        if filename.strip("/").lower() in _API_DOC_PATHS:
            # The schema is off outside dev mode, and these names answering
            # with the panel's index.html read to a scanner as an exposed API
            # schema. Saying "not here" is the truth.
            return Response(status_code=404)
        file_path = (FRONTEND_DIR / filename).resolve()
        if filename and file_path.is_relative_to(FRONTEND_DIR.resolve()) and file_path.exists() and file_path.is_file():
            return FileResponse(str(file_path))
        if filename.lower().split("/", 1)[0] in (".well-known", "api"):
            # Well-known URIs and API paths are read by programs (an MCP client
            # looking for OAuth metadata, a client of the API asking for a route
            # this controller does not serve) that parse the answer; the panel
            # is not one.
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        # SPA fallback — never cache index.html
        return FileResponse(
            f"{FRONTEND_DIR}/index.html",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )
else:
    _LOGGER.warning(
        f"Frontend not found at {FRONTEND_DIR}. "
        "Frontend will not be served. "
        "Please build frontend with 'npm run build' in the frontend directory, "
        "or ensure frontend-dist exists at the expected location."
    )
    if (APP_DIR / "schema").exists():
        app.mount("/schema", StaticFiles(directory=f"{APP_DIR}/schema"), name="schema")

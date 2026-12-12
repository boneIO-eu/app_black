"""Routes package for BoneIO Web UI."""

from boneio.webui.routes.accounts import router as accounts_router
from boneio.webui.routes.api_keys import router as api_keys_router
from boneio.webui.routes.auth import router as auth_router
from boneio.webui.routes.can import router as can_router
from boneio.webui.routes.config import router as config_router
from boneio.webui.routes.covers import router as covers_router
from boneio.webui.routes.dashboard import router as dashboard_router
from boneio.webui.routes.entities import router as entities_router
from boneio.webui.routes.irrigation import router as irrigation_router
from boneio.webui.routes.learn import router as learn_router
from boneio.webui.routes.mcp import router as mcp_router
from boneio.webui.routes.migrations import router as migrations_router
from boneio.webui.routes.modbus import router as modbus_router
from boneio.webui.routes.nodered import router as nodered_router
from boneio.webui.routes.os_update import router as os_update_router
from boneio.webui.routes.proposals import router as proposals_router
from boneio.webui.routes.proxy import router as proxy_router
from boneio.webui.routes.onboarding import router as onboarding_router
from boneio.webui.routes.mqtt_reference import router as mqtt_reference_router
from boneio.webui.routes.mqtt_tls import router as mqtt_tls_router
from boneio.webui.routes.outputs import router as outputs_router
from boneio.webui.routes.remote_add import router as remote_add_router
from boneio.webui.routes.remote_devices import router as remote_devices_router
from boneio.webui.routes.diagnostics import router as diagnostics_router
from boneio.webui.routes.schedule import router as schedule_router
from boneio.webui.routes.security import router as security_router
from boneio.webui.routes.sensors import router as sensors_router
from boneio.webui.routes.sun import router as sun_router
from boneio.webui.routes.system import router as system_router
from boneio.webui.routes.templates import router as templates_router
from boneio.webui.routes.tools import router as tools_router
from boneio.webui.routes.update import router as update_router
from boneio.webui.routes.usage import router as usage_router

from boneio.webui.routes.dev_fake_device import router as dev_fake_device_router

__all__ = [
    "accounts_router",
    "api_keys_router",
    "learn_router",
    "mcp_router",
    "usage_router",
    "remote_add_router",
    "proposals_router",
    "auth_router",
    "can_router",
    "config_router",
    "covers_router",
    "dashboard_router",
    "entities_router",
    "dev_fake_device_router",
    "irrigation_router",
    "migrations_router",
    "modbus_router",
    "nodered_router",
    "onboarding_router",
    "os_update_router",
    "proxy_router",
    "mqtt_reference_router",
    "mqtt_tls_router",
    "outputs_router",
    "remote_devices_router",
    "diagnostics_router",
    "schedule_router",
    "security_router",
    "sensors_router",
    "sun_router",
    "system_router",
    "tools_router",
    "templates_router",
    "update_router",
]

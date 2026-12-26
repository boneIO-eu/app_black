"""Routes package for BoneIO Web UI."""

from importlib import import_module

__all__ = [
    "accounts_router",
    "agent_diagnostics_router",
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


def __getattr__(name: str):
    """Keep router aliases without importing every endpoint with the package."""
    if name not in __all__:
        raise AttributeError(name)
    router = import_module(f".{name.removesuffix('_router')}", __name__).router
    globals()[name] = router
    return router

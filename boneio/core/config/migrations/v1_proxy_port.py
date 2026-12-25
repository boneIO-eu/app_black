"""Migration v1: Rename deprecated config fields.

- web.nginx_proxy_port -> web.proxy_port
- modbus_sensors -> modbus_devices (warning only, no rename)
"""

from __future__ import annotations

import logging

import yaml

from boneio.core.config.migrations import edit_scalars, in_place_of, register_migration

_LOGGER = logging.getLogger(__name__)


def _persist_proxy_port(config_file: str) -> bool:
    """Rename nginx_proxy_port in the file; False when that cannot be done in place."""

    def change(_section: str, web: yaml.Node) -> list[tuple[int, int, str]]:
        pairs = web.value if isinstance(web, yaml.MappingNode) else []
        return [in_place_of(key, "proxy_port") for key, _ in pairs if key.value == "nginx_proxy_port"]

    return edit_scalars(config_file, ("web",), change, migrate)


@register_migration(
    version=1,
    name="nginx_proxy_port -> proxy_port, modbus_sensors deprecation",
    migrate_file=_persist_proxy_port,
)
def migrate(doc: dict) -> dict:
    """Migrate web.nginx_proxy_port to web.proxy_port and warn about modbus_sensors.

    Args:
        doc: Raw config dict.

    Returns:
        Migrated config dict.
    """
    # web.nginx_proxy_port -> web.proxy_port
    if "web" in doc and isinstance(doc["web"], dict) and "nginx_proxy_port" in doc["web"]:
        _LOGGER.info("Migrating 'web.nginx_proxy_port' to 'web.proxy_port'")
        doc["web"]["proxy_port"] = doc["web"].pop("nginx_proxy_port")

    # modbus_sensors -> modbus_devices (warning only)
    if "modbus_sensors" in doc:
        _LOGGER.warning(
            "Modbus sensors are renamed to modbus_devices. "
            "Please update your config."
        )

    return doc

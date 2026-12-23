"""System monitoring and statistics."""

from typing import TYPE_CHECKING, Any

from boneio.core.system.monitor import (
    display_time,
    get_cpu_info,
    get_disk_info,
    get_memory_info,
    get_network_info,
    get_serial_from_mac,
    get_swap_info,
    get_uptime,
)

if TYPE_CHECKING:
    from boneio.core.system.host_data import HostData, HostSensor


def __getattr__(name: str) -> Any:
    # ConfigHelper imports get_serial_from_mac before opening the config.
    # HostData also needs the live event models, only used by the display.
    if name in ("HostData", "HostSensor"):
        from boneio.core.system import host_data

        return getattr(host_data, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    # System monitoring functions
    "display_time",
    "get_cpu_info",
    "get_disk_info",
    "get_memory_info",
    "get_network_info",
    "get_serial_from_mac",
    "get_swap_info",
    "get_uptime",
    # Host data classes
    "HostData",
    "HostSensor",
]

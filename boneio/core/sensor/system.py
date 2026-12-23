"""System sensors for BoneIO.

This module provides sensors for monitoring system resources:
- Disk usage (eMMC, SD card, or any mounted partition)
- Memory usage  
- CPU usage
- System uptime

These sensors are automatically created and send data to Home Assistant
via MQTT discovery.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import psutil

from boneio.core.sensor import BaseSensor
from boneio.core.system import cpu_report
from boneio.core.utils import TimePeriod

if TYPE_CHECKING:
    from boneio.core.manager import Manager
    from boneio.core.messaging import MessageBus

_LOGGER = logging.getLogger(__name__)


def detect_disk_sensors() -> list[dict]:
    """Detect available disk partitions and return sensor configurations.

    On BeagleBone Black:
    - eMMC is typically /dev/mmcblk1 mounted on /
    - SD card is typically /dev/mmcblk0 mounted on /media/sd or similar

    When a device has multiple partitions (e.g. mmcblk0p1 boot + mmcblk0p3 rootfs),
    we pick the best partition: prefer the one mounted on '/', then the largest.

    Returns:
        List of dicts with keys: id, name, mount_point, icon, device
    """
    sensors: list[dict] = []
    seen_mounts: set[str] = set()

    try:
        partitions = psutil.disk_partitions(all=False)
    except Exception as e:
        _LOGGER.error("Failed to detect disk partitions: %s", e)
        return [{"id": "disk_usage", "name": "System Disk Usage", "mount_point": "/", "icon": "mdi:harddisk", "device": ""}]

    # Group partitions by device prefix (mmcblk0, mmcblk1, etc.)
    # Each group may have multiple partitions (boot, root, data).
    mmcblk_groups: dict[str, list[psutil._common.sdiskpart]] = {}
    other_root: psutil._common.sdiskpart | None = None

    for part in partitions:
        mount = part.mountpoint
        device = part.device

        # Skip pseudo-filesystems and duplicates
        if mount in seen_mounts:
            continue
        if part.fstype in ("tmpfs", "devtmpfs", "squashfs", "overlay", ""):
            continue

        seen_mounts.add(mount)

        # Classify disk type by device name
        if "mmcblk0" in device:
            mmcblk_groups.setdefault("mmcblk0", []).append(part)
        elif "mmcblk1" in device:
            mmcblk_groups.setdefault("mmcblk1", []).append(part)
        elif mount == "/":
            other_root = part

    def _pick_best_partition(parts: list[psutil._common.sdiskpart]) -> psutil._common.sdiskpart:
        """Pick the best partition: prefer '/' mount, then largest by total size."""
        # Prefer root mount
        for p in parts:
            if p.mountpoint == "/":
                return p
        # Otherwise pick largest
        best = parts[0]
        best_size = 0
        for p in parts:
            try:
                size = psutil.disk_usage(p.mountpoint).total
                if size > best_size:
                    best_size = size
                    best = p
            except Exception:
                continue
        return best

    # SD card (mmcblk0)
    if "mmcblk0" in mmcblk_groups:
        best = _pick_best_partition(mmcblk_groups["mmcblk0"])
        sensors.append({
            "id": "sd_card_usage",
            "name": "SD Card Usage",
            "mount_point": best.mountpoint,
            "icon": "mdi:micro-sd",
            "device": best.device,
        })

    # eMMC (mmcblk1)
    if "mmcblk1" in mmcblk_groups:
        best = _pick_best_partition(mmcblk_groups["mmcblk1"])
        sensors.append({
            "id": "emmc_usage",
            "name": "eMMC Usage",
            "mount_point": best.mountpoint,
            "icon": "mdi:harddisk",
            "device": best.device,
        })

    # Root partition on non-BeagleBone (dev machine, VM, etc.)
    if other_root is not None:
        sensors.append({
            "id": "disk_usage",
            "name": "System Disk Usage",
            "mount_point": other_root.mountpoint,
            "icon": "mdi:harddisk",
            "device": other_root.device,
        })

    # Fallback: if no sensors detected, monitor root
    if not sensors:
        sensors.append({
            "id": "disk_usage",
            "name": "System Disk Usage",
            "mount_point": "/",
            "icon": "mdi:harddisk",
            "device": "",
        })

    _LOGGER.info(
        "Detected %d disk sensor(s): %s",
        len(sensors),
        [(s["id"], s["mount_point"], s["device"]) for s in sensors],
    )
    return sensors


class DiskUsageSensor(BaseSensor):
    """Sensor for monitoring disk usage on a specific mount point.
    
    Reports disk usage percentage for the given partition.
    Sends data to Home Assistant as a sensor with device_class 'data_size'.
    
    Args:
        manager: Manager instance
        message_bus: MessageBus for MQTT
        topic_prefix: MQTT topic prefix
        update_interval: How often to update (default: 60s)
        mount_point: Disk mount point to monitor (default: '/')
        sensor_id: Unique sensor identifier (default: 'disk_usage')
        name: Human-readable sensor name (default: 'System Disk Usage')
    """
    
    def __init__(
        self,
        manager: Manager,
        message_bus: MessageBus,
        topic_prefix: str,
        update_interval: TimePeriod | None = None,
        mount_point: str = "/",
        sensor_id: str = "disk_usage",
        name: str = "System Disk Usage",
        **kwargs,
    ) -> None:
        """Initialize disk usage sensor."""
        if update_interval is None:
            update_interval = TimePeriod(seconds=60)
        
        self._mount_point = mount_point
        
        super().__init__(
            id=sensor_id,
            name=name,
            manager=manager,
            message_bus=message_bus,
            topic_prefix=topic_prefix,
            update_interval=update_interval,
            unit_of_measurement="%",
            **kwargs,
        )
        
        _LOGGER.info(
            "Initialized DiskUsageSensor '%s' for mount point %s",
            sensor_id,
            mount_point,
        )

    @property
    def device_class(self) -> str:
        """Get Home Assistant device class.
        
        Returns:
            Device class string
        """
        return "data_size"

    @property
    def state_class(self) -> str:
        """Get Home Assistant state class.
        
        Returns:
            State class string
        """
        return "measurement"

    async def async_update(self, timestamp: float) -> None:
        """Fetch disk usage and publish to MQTT.

        Publishes percentage as main state plus extra attributes
        (disk_total_gib, disk_used_gib, disk_free_gib) for HA.

        Args:
            timestamp: Current timestamp
        """
        try:
            disk = psutil.disk_usage(self._mount_point)
            usage_percent = round(disk.percent, 1)

            _LOGGER.debug(
                "Disk usage for %s: %.1f%% (used: %d bytes, total: %d bytes)",
                self._mount_point,
                usage_percent,
                disk.used,
                disk.total
            )

            self._state = usage_percent
            self._attributes = {
                "disk_total_gib": round(disk.total / (1024 ** 3), 2),
                "disk_used_gib": round(disk.used / (1024 ** 3), 2),
                "disk_free_gib": round(disk.free / (1024 ** 3), 2),
            }
            self._publish_state(timestamp=timestamp)

        except Exception as err:
            _LOGGER.error("Error reading disk usage for %s: %s", self._mount_point, err)


class MemoryUsageSensor(BaseSensor):
    """Sensor for monitoring memory (RAM) usage.
    
    Reports memory usage percentage.
    
    Args:
        manager: Manager instance
        message_bus: MessageBus for MQTT
        topic_prefix: MQTT topic prefix
        update_interval: How often to update (default: 30s)
    """
    
    def __init__(
        self,
        manager: Manager,
        message_bus: MessageBus,
        topic_prefix: str,
        update_interval: TimePeriod | None = None,
        **kwargs,
    ) -> None:
        """Initialize memory usage sensor."""
        if update_interval is None:
            update_interval = TimePeriod(seconds=30)
        
        super().__init__(
            id="memory_usage",
            name="Memory Usage",
            manager=manager,
            message_bus=message_bus,
            topic_prefix=topic_prefix,
            update_interval=update_interval,
            unit_of_measurement="%",
            **kwargs,
        )
        
        _LOGGER.info("Initialized MemoryUsageSensor")

    @property
    def device_class(self) -> str:
        """Get Home Assistant device class."""
        return "data_size"

    @property
    def state_class(self) -> str:
        """Get Home Assistant state class."""
        return "measurement"

    async def async_update(self, timestamp: float) -> None:
        """Fetch memory usage and publish to MQTT.

        Publishes percentage as main state plus extra attributes
        (memory_total_gib, memory_used_gib, memory_available_gib) for HA.

        Args:
            timestamp: Current timestamp
        """
        try:
            memory = psutil.virtual_memory()
            usage_percent = round(memory.percent, 1)

            _LOGGER.debug(
                "Memory usage: %.1f%% (used: %d bytes, total: %d bytes)",
                usage_percent,
                memory.used,
                memory.total
            )

            self._state = usage_percent
            self._attributes = {
                "memory_total_gib": round(memory.total / (1024 ** 3), 2),
                "memory_used_gib": round(memory.used / (1024 ** 3), 2),
                "memory_available_gib": round(memory.available / (1024 ** 3), 2),
            }
            self._publish_state(timestamp=timestamp)

        except Exception as err:
            _LOGGER.error("Error reading memory usage: %s", err)


#: Above this the CPU sensor also says what uses the processor.
CPU_BUSY_PERCENT = 80

#: Seconds between process scans while busy. A scan costs ~300 ms of CPU on a
#: BeagleBone, so it never runs while the CPU is idle and at most once a minute
#: while it is not.
CPU_SCAN_INTERVAL = 60

# Scanning /proc twice during a CPU-bound start mostly diagnoses the start
# itself. Keep reporting load, then identify processes if it stays high.
CPU_SCAN_GRACE_SECONDS = 30


class CpuUsageSensor(BaseSensor):
    """Sensor for monitoring CPU usage.
    
    Reports CPU usage percentage.
    
    Args:
        manager: Manager instance
        message_bus: MessageBus for MQTT
        topic_prefix: MQTT topic prefix
        update_interval: How often to update (default: 10s)
    """
    
    def __init__(
        self,
        manager: Manager,
        message_bus: MessageBus,
        topic_prefix: str,
        update_interval: TimePeriod | None = None,
        **kwargs,
    ) -> None:
        """Initialize CPU usage sensor."""
        if update_interval is None:
            update_interval = TimePeriod(seconds=10)
        
        super().__init__(
            id="cpu_usage",
            name="CPU Usage",
            manager=manager,
            message_bus=message_bus,
            topic_prefix=topic_prefix,
            update_interval=update_interval,
            unit_of_measurement="%",
            **kwargs,
        )
        
        self._next_scan = time.monotonic() + CPU_SCAN_GRACE_SECONDS
        _LOGGER.info("Initialized CpuUsageSensor")

    async def _scan(self) -> None:
        """Set the top-three attributes; never stops the CPU being published."""
        try:
            # A baseline older than two scans would average a runaway process
            # over the idle hours before it.
            snapshot = await asyncio.to_thread(
                cpu_report.SAMPLER.sample, max_age=2 * CPU_SCAN_INTERVAL
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Could not see what uses the CPU: %s", err)
            self._attributes = {}
            return
        # A first scan is only a baseline; the next reading rescans rather than
        # leaving HA without an answer for a minute.
        if snapshot is not None:
            self._next_scan = time.monotonic() + CPU_SCAN_INTERVAL
            self._attributes = _top_attributes(snapshot)

    @property
    def device_class(self) -> str:
        """Get Home Assistant device class."""
        return "power_factor"  # No specific device_class for CPU, use generic

    @property
    def state_class(self) -> str:
        """Get Home Assistant state class."""
        return "measurement"

    async def async_update(self, timestamp: float) -> None:
        """Fetch CPU usage and publish to MQTT.
        
        Args:
            timestamp: Current timestamp
        """
        try:
            cpu_percent = psutil.cpu_percent(interval=None)
            usage_percent = round(cpu_percent, 1)
            
            _LOGGER.debug("CPU usage: %.1f%%", usage_percent)
            
            self._state = usage_percent
            if usage_percent < CPU_BUSY_PERCENT:
                self._attributes = {}
            elif time.monotonic() >= self._next_scan:
                await self._scan()
            self._publish_state(timestamp=timestamp)
            
        except Exception as err:
            _LOGGER.error("Error reading CPU usage: %s", err)


def _top_attributes(snapshot: cpu_report.CpuSnapshot) -> dict[str, str | float]:
    """The busiest services as flat attributes; HA and the event bus need flat."""
    attributes: dict[str, str | float] = {}
    for rank, (label, percent) in enumerate(cpu_report.top_labels(snapshot, 3), start=1):
        attributes[f"top{rank}_name"] = label
        attributes[f"top{rank}_percent"] = percent
    attributes["measured_at"] = datetime.fromtimestamp(snapshot.measured_at, UTC).isoformat()
    return attributes

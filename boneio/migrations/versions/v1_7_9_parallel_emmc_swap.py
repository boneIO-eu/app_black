"""Allow system startup to overlap the last eMMC coldplug events.

The image's fstab still pulls in dev-mmcblk1p2.swap. A drop-in does not
create a swap unit on controllers that have no such swap partition.
Keep the existing zram ordering and the Caddy startup priorities.
"""

from boneio.migrations.actions import InstallFile, MigrationAction, SystemctlDaemonReload

VERSION = "1.7.9"
DESCRIPTION = "Start eMMC swap in parallel and prioritise log2ram during boot"
REQUIRES_ROOT = True


def plan() -> list[MigrationAction]:
    """Apply at next boot without cycling active swap or restarting logging."""
    return [
        InstallFile(
            src="systemd/dropins/emmc-swap-parallel.conf",
            dst="/etc/systemd/system/dev-mmcblk1p2.swap.d/50-boneio-parallel.conf",
        ),
        InstallFile(
            src="systemd/dropins/log2ram-boot-priority.conf",
            dst="/etc/systemd/system/log2ram.service.d/50-boneio-boot-priority.conf",
        ),
        SystemctlDaemonReload(),
    ]

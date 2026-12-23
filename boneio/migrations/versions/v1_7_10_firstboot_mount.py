"""Wait for the optional FAT partition only when fitting a new board.

The image enables this unit when it installs the first-boot script. Leave
that choice to the image and never remove the board's completion marker.
"""

from boneio.migrations.actions import InstallFile, MigrationAction, SystemctlDaemonReload

VERSION = "1.7.10"
DESCRIPTION = "Wait for the firmware mount only on first board setup"
REQUIRES_ROOT = True


def plan() -> list[MigrationAction]:
    """Update the unit definition without running provisioning on upgrade."""
    return [
        InstallFile(
            src="systemd/boneio-board-setup.service",
            dst="/etc/systemd/system/boneio-board-setup.service",
        ),
        SystemctlDaemonReload(),
    ]

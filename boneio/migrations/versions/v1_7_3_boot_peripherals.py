"""Make the CAN driver and optional buzzer ready for earlier input startup.

The stock modules-load and tmpfiles services read these files at next boot.
Leave driver binding, link state and buzzer output on running boards alone.
"""

from boneio.migrations.actions import InstallFile, MigrationAction

VERSION = "1.7.3"
DESCRIPTION = "Load the AM335x CAN driver early and prepare the onboard buzzer"
REQUIRES_ROOT = True


def plan() -> list[MigrationAction]:
    """Install boot configuration without restarting any service."""
    return [
        InstallFile(
            src="systemd/boneio-can.conf",
            dst="/etc/modules-load.d/boneio-can.conf",
        ),
        InstallFile(
            src="systemd/boneio-buzzer.conf",
            dst="/etc/tmpfiles.d/boneio-buzzer.conf",
        ),
    ]

"""Prioritise early enumeration and the native proxy on the single-core BBB."""

from boneio.migrations.actions import InstallFile, MigrationAction, SystemctlDaemonReload

VERSION = "1.7.4"
DESCRIPTION = "Prioritise device enumeration and the Caddy startup page during boot"
REQUIRES_ROOT = True


def plan() -> list[MigrationAction]:
    """Keep local overrides and existing unit dependencies. Do not enable Caddy."""
    return [
        InstallFile(
            src="systemd/dropins/caddy-boot-priority.conf",
            dst="/etc/systemd/system/caddy.service.d/50-boneio-boot-priority.conf",
        ),
        InstallFile(
            src="systemd/dropins/udev-trigger-boot-priority.conf",
            dst="/etc/systemd/system/systemd-udev-trigger.service.d/50-boneio-boot-priority.conf",
        ),
        SystemctlDaemonReload(),
    ]

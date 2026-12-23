"""Prioritise the controller's prerequisite over container startup.

Keep the check before boneIO, including restoration and the helper selftest.
These systemd weights only affect startup and shutdown. A daemon reload is
enough, without restarting services or changing whether they are enabled.
"""

from boneio.migrations.actions import InstallFile, MigrationAction, SystemctlDaemonReload

VERSION = "1.7.1"
DESCRIPTION = "Prioritise helper checks and reduce containerd contention during boot"
REQUIRES_ROOT = True


def plan() -> list[MigrationAction]:
    """Use separate drop-ins so local unit changes remain intact."""
    return [
        InstallFile(
            src="systemd/dropins/helpers-heal-priority.conf",
            dst="/etc/systemd/system/boneio-helpers-heal.service.d/50-boneio-boot-priority.conf",
            mode=0o644,
        ),
        InstallFile(
            src="systemd/dropins/containerd-boot-priority.conf",
            dst="/etc/systemd/system/containerd.service.d/50-boneio-boot-priority.conf",
            mode=0o644,
        ),
        SystemctlDaemonReload(),
    ]

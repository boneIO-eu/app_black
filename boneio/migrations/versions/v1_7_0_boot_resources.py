"""Keep log2ram fast on boot and defer Docker on native-Caddy controllers.

log2ram sources its config with the operation in $1. Keep the 1.6.43 cp
path when populating RAM. For daily and shutdown writes use the package's
rsync --delete-after path so rotated journals do not accumulate on disk.
Only mirror mounted copies of the standard log tree. A missing rsync falls
back to cp in log2ram. Do not restart either service during an update.
"""

from boneio.migrations.actions import (
    AppendLineIfMissing,
    InstallFile,
    MigrationAction,
    SystemctlDaemonReload,
)

VERSION = "1.7.0"
DESCRIPTION = "Mirror rotated logs on write and defer Docker during controller startup"
REQUIRES_ROOT = True

LOG_SYNC = (
    'case "${1:-}" in write|stop) '
    'if [ "${PATH_DISK:-/var/log}" = /var/log ] && mountpoint -q /var/log '
    '&& mountpoint -q /var/hdd.log; then USE_RSYNC=true; fi ;; esac'
)


def plan() -> list[MigrationAction]:
    """Apply at the next log sync and Docker start."""
    return [
        AppendLineIfMissing(path="/etc/log2ram.conf", line=LOG_SYNC),
        InstallFile(
            src="systemd/docker-boot-delay",
            dst="/usr/lib/boneio/docker-boot-delay",
            mode=0o755,
        ),
        InstallFile(
            src="systemd/dropins/docker-defer.conf",
            dst="/etc/systemd/system/docker.service.d/50-boneio-defer.conf",
        ),
        SystemctlDaemonReload(),
    ]

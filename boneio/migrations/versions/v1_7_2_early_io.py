"""Prepare the BBB device nodes alongside Python, independently of Mosquitto.

Only reload the unit definitions. Do not interrupt a running controller or
start a broker on installations that use an external one.
"""

from boneio.migrations.actions import InstallFile, MigrationAction, SystemctlDaemonReload

VERSION = "1.7.2"
DESCRIPTION = "Prepare GPIO and I2C earlier and start independently of the local MQTT broker"
REQUIRES_ROOT = True


def plan() -> list[MigrationAction]:
    """Install the optional device setup before the unit that requests it."""
    return [
        InstallFile(
            src="systemd/boneio-io.conf",
            dst="/etc/boneio/boneio-io.conf",
        ),
        InstallFile(
            src="systemd/boneio-io.service",
            dst="/etc/systemd/system/boneio-io.service",
        ),
        InstallFile(
            src="systemd/boneio-1.7.service",
            dst="/etc/systemd/system/boneio.service",
            template_vars={"BONEIO_USER": "boneio", "BONEIO_HOME": "/home/boneio"},
        ),
        SystemctlDaemonReload(),
    ]

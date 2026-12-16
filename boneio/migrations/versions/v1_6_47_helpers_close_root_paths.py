"""Three ways from the ``boneio`` account to root, closed in the helpers.

``boneio-containers`` checked who owned ``docker-compose.yaml`` and then let
``docker compose`` open the path again. The file is in a directory ``boneio``
owns, so another one could be put under the name in between. Compose now reads
a copy of the text that was checked, in ``/run/boneio-containers``.

On a controller whose Caddy is a container, that container ran
``init-certs.sh`` from the same directory as root, with two directories of the
host mounted writable; the cloud variant of the script was written by the
application itself. The scripts and the error page are now mounted from
``/usr/lib/boneio/trusted/caddy``, which this migration fills, and the helper
mounts them from there whatever an older compose file says. The compose files
on disk are left alone.

``boneio-migrate-v2`` validated Python files with ``python3 -m py_compile`` in
the caller's working directory, where a ``py_compile.py`` could be waiting.

Nothing here is validated with ``validate="python"``. The helper that applies
this plan is the one being replaced, and that validator is the third of the
three. The helpers are loaded by the test suite instead, which is what a
syntax check would have caught.

The files a helper needs go in before the helper: ``boneio-containers``
refuses to start Caddy's container without its root-owned script, so the
script must never be the part that is missing. Each pristine copy goes in
before its live one, so ``boneio-helpers-heal.service`` does not put an old
helper back.

A Caddy container that is already running keeps the mounts it was created
with. The application has it created again once this is applied
(``RECREATE_CADDY_AFTER`` in the runner); until then it still runs the script
from the project directory.

Also in these helpers: the compose file and its backup are written by
descriptor, ``ntp-set`` refuses an IPv6 zone that is not an interface name,
and pip is run with the account's own groups.

``boneio.service`` restarts after one second instead of three, with no start
limit: with that delay the default limit, five starts in ten seconds, is
within reach of a boneIO that dies at once, and a unit that reached it stays
down. The unit is only reloaded; the running boneIO is left alone and the new
delay applies from its next restart.

To retry on a device, delete ``/var/lib/boneio/migrations.d/1.6.47.applied``
and restart boneIO.
"""

from __future__ import annotations

from boneio.migrations.actions import InstallFile, MigrationAction, SystemctlDaemonReload

VERSION = "1.6.47"
DESCRIPTION = "Helpers: compose from a checked copy, root-owned Caddy scripts, isolated validator"
REQUIRES_ROOT = True

_TRUSTED_DIR = "/usr/lib/boneio/trusted"
_BONEIO_USER = "boneio"
_BONEIO_HOME = f"/home/{_BONEIO_USER}"


def _root_file(src: str, dst: str, mode: int) -> InstallFile:
    return InstallFile(src=src, dst=dst, mode=mode, owner="root", group="root")


def plan() -> list[MigrationAction]:
    """Return the ordered list of migration actions for version 1.6.47.

    Returns:
        List of :class:`MigrationAction` to apply in order.
    """
    actions: list[MigrationAction] = [
        _root_file(
            f"docker/nodered/caddy/{name}", f"{_TRUSTED_DIR}/caddy/{name}", mode
        )
        for name, mode in (
            ("init-certs.sh", 0o755),
            ("init-certs-cloud.sh", 0o755),
            ("502.html", 0o644),
        )
    ]
    actions += [
        _root_file(f"docker/nodered/{name}", f"{_TRUSTED_DIR}/{name}", 0o644)
        for name in ("docker-compose.yaml", "docker-compose-cloud.yaml")
    ]
    for helper in ("boneio-migrate-v2", "boneio-containers", "boneio-system"):
        for dst in (f"{_TRUSTED_DIR}/{helper}", f"/usr/sbin/{helper}"):
            actions.append(_root_file(f"helpers/{helper}", dst, 0o755))
    actions.append(
        InstallFile(
            src="systemd/boneio.service",
            dst="/etc/systemd/system/boneio.service",
            mode=0o644,
            template_vars={"BONEIO_USER": _BONEIO_USER, "BONEIO_HOME": _BONEIO_HOME},
            on_change=SystemctlDaemonReload(),
        )
    )
    return actions

"""MigrationRunner — discovers, tracks and applies OS-level migrations.

Flow:
1.  At boneio startup ``MigrationRunner.startup_check()`` is called.
2.  It discovers all migration modules in ``boneio.migrations.versions``.
3.  It reads ``/var/lib/boneio/migrations.d/`` to find already-applied
    migration flags.
4.  If ``/usr/sbin/boneio-migrate`` exists it sends pending migration plans
    via stdin (JSON) and records the result flags.
5.  If the helper is **missing** it sets ``bootstrap_required = True``.
    The WebUI and MQTT discovery layer then prompts the user to authenticate
    once and install the helper.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import logging
import os
import pkgutil
import subprocess
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum, StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from boneio.core import system_ops
from boneio.core.utils import overlay as overlay_util
from boneio.migrations.actions import InstallFile, MigrationAction, render_template, sha256_of_content

if TYPE_CHECKING:
    pass

_LOGGER = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

HELPER_PATH = "/usr/sbin/boneio-migrate"
#: The protocol 2 helper, deliberately at its own path. Overwriting the only
#: working helper during the pivot would be the one step with no way back: a
#: syntax check cannot catch a bad openssl invocation or a missing trust anchor,
#: and a device whose migration channel dies silently is worse than one that is
#: merely not hardened yet.
HELPER_V2_PATH = "/usr/sbin/boneio-migrate-v2"
SUDOERS_HELPERS_PATH = "/etc/sudoers.d/boneio-helpers"
HELPER_PROTOCOL = 2
#: The installed package root, which is what the v2 helper is pointed at. It is
#: only a hint: everything read from there is verified against the anchors
#: pinned in /etc/boneio, because this directory is writable by the account the
#: helper is protecting the system from.
PACKAGE_ROOT = Path(__file__).resolve().parent.parent
#: The migration that installs v2, and the one that retires the legacy helper.
#: Applied before everything else pending, in this order. Two reasons:
#:
#:  * In plain version order a device still on 1.5.x would work through its
#:    whole backlog on the legacy helper before reaching the pivot, leaving the
#:    escalation path open for the entire run.
#:  * 1.6.4 hardens sshd and validates with ``sshd -t``, so it is the one
#:    migration that can legitimately fail — and a failure stops everything
#:    behind it. Ordered normally it would sit in front of these two and be
#:    able to block the fix for F-04 over an unrelated sshd problem.
#:
#: Hoisting is safe: neither depends on an earlier migration.
HARDENING_FIRST = ("1.6.5", "1.6.6")
#: The one migration that may be applied by the legacy helper *after* v2 works,
#: because it is what installs v2 and so cannot go through it.
PIVOT_VERSIONS = frozenset({"1.6.5"})

#: Migrations that use an action the legacy helper does not have, and that
#: therefore have to wait for v2 rather than be attempted through protocol 1.
#: Sending one to the old helper would simply be refused, and a refusal stops
#: the whole queue — so a device whose pivot failed would never apply anything
#: again. These are deferred instead: skipped, left pending, retried on the
#: next start. Nothing ordered after one of these may depend on it.
V2_ONLY_VERSIONS = frozenset({"1.6.11", "1.6.24"})
#: Migrations after which the Caddy container has to be created again. A
#: container keeps the mounts it was created with, so one from before these
#: would go on running the init script in the application's own directory,
#: as root, however the helper mounts it from then on.
RECREATE_CADDY_AFTER = frozenset({"1.6.47"})
APPLIED_DIR = Path("/var/lib/boneio/migrations.d")
ASSETS_DIR = Path(__file__).parent / "assets"
MANIFEST_PATH = ASSETS_DIR / "MANIFEST.sha256"
VERSIONS_PKG = "boneio.migrations.versions"
SUDOERS_MIGRATE_PATH = "/etc/sudoers.d/boneio-migrate"
BOOTSTRAP_HELPER_SRC = Path(__file__).parent / "bootstrap" / "boneio-migrate"
BOOTSTRAP_SUDOERS_SRC = Path(__file__).parent / "bootstrap" / "sudoers-migrate"
BOOTSTRAP_INSTALL_SCRIPT = Path(__file__).parent / "bootstrap" / "install-helper.sh"


# ---------------------------------------------------------------------------
# Status enum
# ---------------------------------------------------------------------------


class MigrationStatus(StrEnum):
    """High-level migration subsystem status."""

    OK = "ok"
    BOOTSTRAP_REQUIRED = "bootstrap_required"
    PENDING = "pending"
    ERROR = "error"


# ---------------------------------------------------------------------------
# Migration descriptor
# ---------------------------------------------------------------------------


@dataclass
class MigrationInfo:
    """Metadata about a single versioned migration module.

    Attributes:
        version: Semver-like string, e.g. ``"1.3.0"``.
        module_name: Full dotted module path.
        description: Human-readable description.
        requires_root: Whether ``boneio-migrate`` helper is needed.
        superseded_by: A later migration that redoes everything this one does,
            so a device applying both from scratch can skip this one.
    """

    version: str
    module_name: str
    description: str
    requires_root: bool = True
    superseded_by: str | None = None

    def version_tuple(self) -> tuple[int, ...]:
        """Return version as comparable integer tuple."""
        try:
            return tuple(int(x) for x in self.version.split("."))
        except ValueError:
            return (0,)


# ---------------------------------------------------------------------------
# MigrationRunner
# ---------------------------------------------------------------------------


class MigrationRunner:
    """Discovers, tracks and applies boneio system migrations.

    Attributes:
        status: Current :class:`MigrationStatus`.
        bootstrap_required: True when the helper is not installed yet.
        pending_count: Number of migrations not yet applied.
        last_error: Last error message if status is ERROR.
    """

    def __init__(self) -> None:
        """Initialise the runner (does not apply anything yet)."""
        self.status: MigrationStatus = MigrationStatus.OK
        self.bootstrap_required: bool = False
        self.pending_count: int = 0
        self.last_error: str | None = None
        self.overlay_repair_needed: bool = False
        self.overlay_applied: bool = True
        self._manifest: dict[str, str] = {}
        self._all_migrations: list[MigrationInfo] = []
        self._applied: set[str] = set()
        self._v2_available: bool | None = None
        # Held across the selftest, so the startup check and a status request
        # arriving together share one run instead of each starting it.
        self._v2_lock = threading.Lock()
        self.hardening_pending: bool = False
        # A skipped migration never gets its applied flag, so every status
        # request finds it again; say so once per process, not on each poll.
        self._skips_logged: set[str] = set()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def startup_check(self, progress_callback: Any | None = None) -> MigrationStatus:
        """Discover migrations, check helper, apply if possible.

        Args:
            progress_callback: Optional callable(pct, msg), called before each
                migration is applied.

        Returns:
            Current :class:`MigrationStatus` after the check.
        """
        try:
            self._load_manifest()
            self._discover_migrations()
            self._load_applied_flags()

            pending = self._get_pending()
            self.pending_count = len(pending)

            if not pending:
                _LOGGER.debug("No pending system migrations.")
                self.status = MigrationStatus.OK
                return self.status

            _LOGGER.info(
                "%d pending system migration(s): %s",
                len(pending),
                [m.version for m in pending],
            )

            # Either helper will do. Checking only the legacy path would break
            # the device the moment 1.6.6 retires it: v2 would be installed and
            # working, and the runner would still report "bootstrap required"
            # and ask for a system password — undoing the point of removing the
            # password prompts in the first place.
            if not self._any_helper_available():
                _LOGGER.warning(
                    "No migration helper found (neither %s nor %s). Bootstrap "
                    "required — open the panel to install one.",
                    HELPER_V2_PATH,
                    HELPER_PATH,
                )
                self.bootstrap_required = True
                self.status = MigrationStatus.BOOTSTRAP_REQUIRED
                return self.status

            self._ensure_helper_up_to_date()
            self._apply_pending(pending, progress_callback)

        except Exception as exc:
            _LOGGER.error("Migration startup_check failed: %s", exc, exc_info=True)
            self.last_error = str(exc)
            self.status = MigrationStatus.ERROR
        finally:
            # Safety net: always check overlay in current kernel dir,
            # even when early-returning from no-pending or bootstrap paths.
            self._check_overlay_in_current_kernel()

        return self.status

    def apply_all(self, progress_callback: Any | None = None) -> bool:
        """Apply all pending migrations (called after bootstrap or by WebUI).

        Args:
            progress_callback: Optional callable(pct, msg) for progress updates.

        Returns:
            True if all pending migrations succeeded.
        """
        self._load_manifest()
        self._discover_migrations()
        self._load_applied_flags()
        pending = self._get_pending()

        if not pending:
            _LOGGER.info("No pending migrations to apply.")
            self.pending_count = 0
            self.status = MigrationStatus.OK
            return True

        # Only meaningful while the legacy helper exists; it returns early
        # once 1.6.6 has removed it.
        self._ensure_helper_up_to_date()
        return self._apply_pending(pending, progress_callback=progress_callback)

    def get_status_dict(self) -> dict[str, Any]:
        """Return serialisable status dict for WebUI / MQTT.

        Returns:
            Dict with status, pending_count, applied list and last_error.
        """
        self._load_manifest()
        self._discover_migrations()
        self._load_applied_flags()
        pending = self._get_pending()

        # Build applied list with descriptions from discovered migrations
        migration_by_version = {m.version: m for m in self._all_migrations}
        applied_list = []
        for version in sorted(self._applied):
            migration = migration_by_version.get(version)
            applied_list.append(
                {
                    "version": version,
                    "description": migration.description if migration else "",
                    "module_name": migration.module_name if migration else "",
                }
            )

        return {
            "status": self.status.value,
            "bootstrap_required": self.bootstrap_required,
            "helper_installed": self._helper_installed(),
            # Which protocol is in play. The UI needs to distinguish "not
            # hardened yet" from "broken": a device applying migrations through
            # the legacy helper still works, it just has F-04 open.
            "helper_v2": self.helper_v2_available(),
            "hardening_pending": self.hardening_pending,
            "pending_count": len(pending),
            "pending": [{"version": m.version, "description": m.description} for m in pending],
            "applied": applied_list,
            "last_error": self.last_error,
            # Effective device tree state, not file presence. False means the
            # board is running the stock BeagleBone pinmux.
            "overlay_applied": self.overlay_applied,
            "overlay_repair_needed": self.overlay_repair_needed,
        }

    def bootstrap_install(self, sudo_password: str) -> tuple[bool, str]:
        """Install the boneio-migrate helper using the user's sudo password.

        The password is passed via stdin to ``sudo -S`` and is never
        written to disk.

        Args:
            sudo_password: The system user's sudo password (boneio user).

        Returns:
            Tuple of (success: bool, message: str).
        """
        if not BOOTSTRAP_HELPER_SRC.exists():
            return False, f"Bootstrap helper source not found: {BOOTSTRAP_HELPER_SRC}"
        if not BOOTSTRAP_SUDOERS_SRC.exists():
            return False, f"Bootstrap sudoers source not found: {BOOTSTRAP_SUDOERS_SRC}"
        if not BOOTSTRAP_INSTALL_SCRIPT.exists():
            return False, f"Bootstrap install script not found: {BOOTSTRAP_INSTALL_SCRIPT}"

        cmd = [
            "sudo",
            "-S",
            "-k",
            "bash",
            str(BOOTSTRAP_INSTALL_SCRIPT),
            str(BOOTSTRAP_HELPER_SRC),
            str(BOOTSTRAP_SUDOERS_SRC),
        ]

        _LOGGER.info("Running bootstrap install of boneio-migrate helper...")
        try:
            result = subprocess.run(
                cmd,
                input=sudo_password + "\n",
                capture_output=True,
                text=True,
                timeout=30,
            )
        finally:
            # Clear password from local variable
            sudo_password = ""  # noqa: F841

        if result.returncode != 0:
            err = (result.stderr or result.stdout or "unknown error").strip()
            _LOGGER.error("Bootstrap install failed: %s", err)
            return False, f"Bootstrap failed: {err}"

        if not self._helper_installed():
            return False, "Helper not found after install — check permissions."

        _LOGGER.info("boneio-migrate helper installed successfully.")
        self.bootstrap_required = False
        return True, "Helper installed successfully."

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def helper_v2_available(self, recheck: bool = False) -> bool:
        """Whether the protocol 2 helper is installed and actually works.

        Presence is not enough. The pivot installs v2 but keeps the old helper,
        and the decision to retire the old one rests on this answer, so it is
        taken from the helper's own selftest — which verifies a known-answer
        signature in both directions and checks that both trust anchors are
        pinned. A helper that parses but cannot verify signatures would refuse
        every migration, silently, on a device in a cabinet.

        Args:
            recheck: Ask again instead of reusing this startup's answer. Used
                immediately after the pivot, so the retirement migration can go
                through v2 in the same run.

        Returns:
            True when v2 can be relied on.
        """
        if self._v2_available is not None and not recheck:
            return self._v2_available

        with self._v2_lock:
            if self._v2_available is not None and not recheck:
                return self._v2_available
            return self._probe_v2()

    def _probe_v2(self) -> bool:
        """Run the v2 selftest and remember the answer."""
        if not (os.path.isfile(HELPER_V2_PATH) and os.access(HELPER_V2_PATH, os.X_OK)):
            self._v2_available = False
            return False

        try:
            result = subprocess.run(
                ["sudo", "-n", HELPER_V2_PATH, "--selftest"],
                capture_output=True,
                text=True,
                timeout=90,
            )
        except (subprocess.SubprocessError, OSError) as exc:
            _LOGGER.warning("Could not run the v2 helper selftest: %s", exc)
            self._v2_available = False
            return False

        if result.returncode != 0:
            _LOGGER.warning(
                "boneio-migrate-v2 is installed but its selftest failed (rc=%d): %s",
                result.returncode,
                result.stderr.strip(),
            )
            self._v2_available = False
            return False

        _LOGGER.info("boneio-migrate-v2 selftest passed; using protocol %d.",
                     HELPER_PROTOCOL)
        self._v2_available = True
        return True

    def _apply_via_v2(self, migration: MigrationInfo) -> bool:
        """Apply a migration through the protocol 2 helper.

        The request carries a version and where to look, and nothing else. The
        helper builds the plan from the signed release itself, which is the
        whole point: under protocol 1 this process handed over the actions, the
        asset digests and a command to run as root (F-04).

        Args:
            migration: Migration descriptor.

        Returns:
            True on success.
        """
        request = json.dumps({
            "protocol": HELPER_PROTOCOL,
            "version": migration.version,
            "package_root": str(PACKAGE_ROOT),
        })
        try:
            result = subprocess.run(
                ["sudo", "-n", HELPER_V2_PATH],
                input=request,
                capture_output=True,
                text=True,
                timeout=300,
            )
        except subprocess.TimeoutExpired:
            _LOGGER.error("Migration %s timed out.", migration.version)
            return False
        except Exception as exc:
            _LOGGER.error("Migration %s subprocess error: %s", migration.version, exc)
            return False

        if result.returncode != 0:
            _LOGGER.error(
                "Migration %s refused or failed via v2 (rc=%d): %s",
                migration.version,
                result.returncode,
                result.stderr.strip(),
            )
            self.last_error = self._reason_from_helper(result.stderr)
            return False

        self._write_applied_flag(migration)
        self._applied.add(migration.version)
        _LOGGER.info("Migration %s applied via v2.", migration.version)
        return True

    @staticmethod
    def _reason_from_helper(stderr: str) -> str:
        """The one line out of the helper's output worth showing a person.

        The helper writes its refusals in full and explains them — the release
        floor check, for instance, says which release the manifest is for and
        which one this device has already accepted. All of that went to the
        journal while the panel was told "Migration 1.6.15 failed", which is
        not something anybody can act on.

        The last REFUSED or ERROR line is taken rather than the whole stream,
        because stderr also carries the helper's startup chatter, and the last
        such line is the one that stopped the run. The log prefix is stripped:
        a timestamp and a level tell a reader of the panel nothing.

        Args:
            stderr: Everything the helper wrote to standard error.

        Returns:
            The reason, or an empty string when there is nothing quotable.
        """
        interesting = [
            line.strip()
            for line in stderr.splitlines()
            if "REFUSED:" in line or "[ERROR]" in line
        ]
        chosen = interesting[-1] if interesting else ""
        if not chosen:
            remaining = [line.strip() for line in stderr.splitlines() if line.strip()]
            chosen = remaining[-1] if remaining else ""
        # "2026-09-21 15:40:22,929 [ERROR] REFUSED: ..." -> "REFUSED: ..."
        for marker in ("[ERROR]", "[WARNING]", "[INFO]"):
            _, _, tail = chosen.partition(marker)
            if tail:
                chosen = tail.strip()
                break
        return chosen

    def _any_helper_available(self) -> bool:
        """Whether some helper can apply a migration.

        v2 first: once the retirement migration has run, it is the only one
        there is.

        Returns:
            True when a migration can be applied.
        """
        return self.helper_v2_available() or self._helper_installed()

    def _helper_installed(self) -> bool:
        """Return True when the helper binary exists and is executable."""
        return os.path.isfile(HELPER_PATH) and os.access(HELPER_PATH, os.X_OK)

    def _ensure_helper_up_to_date(self) -> None:
        """Auto-update /usr/sbin/boneio-migrate if the bundled version differs.

        Compares SHA256 of the installed helper vs the one shipped in the
        package. If they differ, sends an ``install_file`` action to the
        currently installed helper to overwrite itself with the new version.
        This works because ``sudo -n /usr/sbin/boneio-migrate`` is already
        allowed in sudoers on all systems.
        """
        if not BOOTSTRAP_HELPER_SRC.exists():
            return
        if not self._helper_installed():
            return

        try:
            installed_hash = hashlib.sha256(
                Path(HELPER_PATH).read_bytes()
            ).hexdigest()
            bundled_hash = hashlib.sha256(
                BOOTSTRAP_HELPER_SRC.read_bytes()
            ).hexdigest()

            if installed_hash == bundled_hash:
                _LOGGER.debug("boneio-migrate helper is up to date.")
                return

            _LOGGER.info(
                "boneio-migrate helper outdated (installed=%s, bundled=%s). Updating...",
                installed_hash[:12],
                bundled_hash[:12],
            )

            # Copy the new helper to assets dir so install_file can find it
            update_asset = ASSETS_DIR / "_helper_update"
            update_asset.mkdir(parents=True, exist_ok=True)
            update_src = update_asset / "boneio-migrate"
            update_src.write_bytes(BOOTSTRAP_HELPER_SRC.read_bytes())

            # Send install_file action to the old helper to overwrite itself
            plan_payload = {
                "version": "_helper_update",
                "actions": [
                    {
                        "action": "install_file",
                        "src": "_helper_update/boneio-migrate",
                        "dst": HELPER_PATH,
                        "mode": 0o755,
                        "owner": "root",
                        "group": "root",
                        "template_vars": {},
                        "expected_sha256": bundled_hash,
                    }
                ],
                "assets_base": str(ASSETS_DIR),
            }

            result = subprocess.run(
                ["sudo", "-n", HELPER_PATH],
                input=json.dumps(plan_payload),
                capture_output=True,
                text=True,
                timeout=15,
            )

            # Clean up temp asset
            update_src.unlink(missing_ok=True)
            update_asset.rmdir()

            if result.returncode == 0:
                _LOGGER.info("boneio-migrate helper updated successfully.")
            else:
                _LOGGER.warning(
                    "Helper self-update failed (rc=%d): %s",
                    result.returncode,
                    result.stderr.strip(),
                )
        except Exception as exc:
            _LOGGER.warning("Could not check/update boneio-migrate helper: %s", exc)

    def _load_manifest(self) -> None:
        """Load MANIFEST.sha256 from the assets directory."""
        if not MANIFEST_PATH.exists():
            _LOGGER.warning("MANIFEST.sha256 not found at %s", MANIFEST_PATH)
            self._manifest = {}
            return

        manifest: dict[str, str] = {}
        for line in MANIFEST_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(None, 1)
            if len(parts) == 2:
                sha, rel_path = parts
                manifest[rel_path] = sha
        self._manifest = manifest
        _LOGGER.debug("Loaded %d entries from MANIFEST.sha256", len(manifest))

    def _discover_migrations(self) -> None:
        """Import all migration modules from ``boneio.migrations.versions``."""
        if self._all_migrations:
            return  # already discovered

        versions_path = Path(__file__).parent / "versions"
        if not versions_path.is_dir():
            _LOGGER.warning("Migration versions directory not found: %s", versions_path)
            return

        migrations: list[MigrationInfo] = []

        for _, module_name, _ in pkgutil.iter_modules([str(versions_path)]):
            full_name = f"{VERSIONS_PKG}.{module_name}"
            try:
                mod = importlib.import_module(full_name)
                version = getattr(mod, "VERSION", None)
                description = getattr(mod, "DESCRIPTION", module_name)
                requires_root = getattr(mod, "REQUIRES_ROOT", True)
                superseded_by = getattr(mod, "SUPERSEDED_BY", None)

                if version is None:
                    _LOGGER.warning("Migration module %s has no VERSION, skipping.", full_name)
                    continue

                migrations.append(
                    MigrationInfo(
                        version=version,
                        module_name=full_name,
                        description=description,
                        requires_root=requires_root,
                        superseded_by=superseded_by,
                    )
                )
            except Exception as exc:
                _LOGGER.error("Failed to import migration module %s: %s", full_name, exc)

        # Sort by version ascending
        migrations.sort(key=lambda m: m.version_tuple())
        self._all_migrations = migrations
        _LOGGER.debug("Discovered %d migration(s).", len(migrations))

    def _load_applied_flags(self) -> None:
        """Read applied migration flags from APPLIED_DIR."""
        applied: set[str] = set()
        if APPLIED_DIR.is_dir():
            for p in APPLIED_DIR.glob("*.applied"):
                applied.add(p.stem)
        self._applied = applied
        _LOGGER.debug("Applied migrations: %s", applied)

    def _get_pending(self) -> list[MigrationInfo]:
        """Return migrations not yet applied, and not made pointless by a later one.

        A file installed by one migration and replaced by a later one is
        written twice on a device that applies both from scratch — three times
        by the third revision, and so on. Each write is a signature check, a
        digest check and a validator run through the privileged helper, which
        on a controller is seconds, and each is another step that can fail on
        the way to a result the next step throws away.

        Only whole migrations are ever skipped, never individual actions. The
        helper reads the plan from a signed file and is given nothing but a
        version string; letting the application say which parts to run would
        put it back in charge of what happens as root, which is the hole this
        protocol exists to close. Choosing not to apply something can only ever
        do less, so it is safe here.

        A migration is skipped only when the one that supersedes it is itself
        about to run or has already run — otherwise the work would be dropped
        rather than deferred. ``test_migration_consistency`` checks that every
        declared supersession really does cover everything the older migration
        did, because getting that wrong loses a change silently.

        Returns:
            The migrations to apply, in version order.
        """
        pending = [m for m in self._all_migrations if m.version not in self._applied]
        known = {m.version for m in self._all_migrations}
        pending_versions = {m.version for m in pending}

        kept = []
        for migration in pending:
            successor = migration.superseded_by
            if successor and successor in known and (
                successor in pending_versions or successor in self._applied
            ):
                if migration.version not in self._skips_logged:
                    self._skips_logged.add(migration.version)
                    _LOGGER.info(
                        "Skipping %s: %s does everything it does.",
                        migration.version,
                        successor,
                    )
                continue
            kept.append(migration)
        return kept

    def _apply_pending(
        self,
        pending: list[MigrationInfo],
        progress_callback: Any | None = None,
    ) -> bool:
        """Apply a list of pending migrations via boneio-migrate helper.

        Args:
            pending: List of migrations to apply, in order.
            progress_callback: Optional callable(pct, msg).

        Returns:
            True if all succeeded.
        """
        pending = self._pivot_first(pending)
        total = len(pending)
        all_ok = True

        for idx, migration in enumerate(pending):
            pct = int((idx / total) * 100)
            msg = f"Applying migration {migration.version}: {migration.description}"
            _LOGGER.info(msg)
            if progress_callback:
                progress_callback(pct, msg)

            if (
                migration.version in V2_ONLY_VERSIONS
                and not self.helper_v2_available()
            ):
                self.hardening_pending = True
                _LOGGER.warning(
                    "Deferring %s: it needs boneio-migrate-v2, which is not "
                    "available on this device. The legacy helper would refuse "
                    "it and a refusal stops every migration behind it. Retried "
                    "on the next start.",
                    migration.version,
                )
                continue

            # Cleared per migration: a reason left over from an earlier one
            # would be attached to this failure and read as its explanation.
            self.last_error = None
            ok = self._apply_one(migration)
            if ok and migration.version in PIVOT_VERSIONS:
                # Ask again in this same run: the pivot has just installed v2,
                # and the migration that retires the legacy helper has to go
                # through v2 — otherwise the old helper removes itself using
                # the very path we are trying to close.
                self.helper_v2_available(recheck=True)
            if ok and migration.version in RECREATE_CADDY_AFTER:
                self._recreate_caddy()
            if not ok:
                _LOGGER.error("Migration %s failed, stopping.", migration.version)
                self.last_error = (
                    self.last_error or f"Migration {migration.version} failed"
                )
                self.status = MigrationStatus.ERROR
                all_ok = False
                break

        if all_ok:
            self.pending_count = 0
            self.status = MigrationStatus.OK
            _LOGGER.info("All pending migrations applied successfully.")

        return all_ok

    @staticmethod
    def _recreate_caddy() -> None:
        """Have the Caddy container created again, where Caddy is a container.

        Never a reason to fail the migration: the helper is in place either
        way, and every later start or restart of Caddy through it creates the
        container from the root-owned files. Docker not answering yet only
        means the old container lives until then.
        """
        from boneio.core import containers

        if containers.proxy_mode() == "native" or not containers.helper_available(recheck=True):
            return
        _LOGGER.info("Creating the Caddy container again from the root-owned files.")
        result = containers.restart_caddy(timeout=180)
        if not result.ok:
            _LOGGER.warning(
                "The Caddy container could not be created again (%s). It keeps "
                "running the init script from the project directory until Caddy "
                "is next restarted from the panel.",
                result.stderr.strip() or f"rc={result.returncode}",
            )

    def _pivot_first(self, pending: list[MigrationInfo]) -> list[MigrationInfo]:
        """Put the hardening migrations, then the v2 reinstalls, at the front.

        See :data:`HARDENING_FIRST` for why. Unconditional: even when v2 is
        already present, running the pair first keeps the retirement of the
        legacy helper from sitting behind a migration that can fail. The
        reinstalls follow so that nothing is sent to a v2 too old to know it.

        Args:
            pending: Migrations in version order.

        Returns:
            The same migrations, hardening and helper reinstalls first.
        """
        by_version = {m.version: m for m in pending}
        hoisted = [by_version[v] for v in HARDENING_FIRST if v in by_version]
        # Then every reinstall of v2. A device can carry a v2 older than the
        # actions later plans use, and the reinstalls sit behind those plans in
        # version order: the first refusal would stop the queue in front of the
        # very migration that fixes it, on every start.
        # Not the ones that create the Caddy container again: ahead of the
        # migrations to the packaged Caddy that would be done for nothing, with
        # the panel away meanwhile. An earlier reinstall has the same helper.
        hoisted += [
            m for m in pending
            if m.version not in HARDENING_FIRST
            and m.version not in RECREATE_CADDY_AFTER
            and self._reinstalls_helper(m.version)
        ]
        if not hoisted:
            return pending
        rest = [m for m in pending if m not in hoisted]
        _LOGGER.info(
            "Applying %s before the other %d pending migration(s), so the rest "
            "go through the current signing helper and an unrelated failure "
            "cannot block the hardening.",
            ", ".join(m.version for m in hoisted),
            len(rest),
        )
        return hoisted + rest

    @staticmethod
    def _reinstalls_helper(version: str) -> bool:
        """Whether the signed plan for *version* installs the v2 helper.

        Read from the plan the helper itself will run, so the next helper bump
        is picked up without anyone remembering to list it here.

        Args:
            version: Migration version.

        Returns:
            True when the plan writes :data:`HELPER_V2_PATH`.
        """
        try:
            actions = json.loads(
                (PACKAGE_ROOT / "migrations" / "plans" / f"{version}.json").read_bytes()
            )
        except (OSError, ValueError):
            return False
        return any(action.get("dst") == HELPER_V2_PATH for action in actions)

    def _apply_one(self, migration: MigrationInfo) -> bool:
        """Apply a single migration through whichever helper is allowed.

        v2 handles everything it can. The legacy helper is permitted for the
        pivot alone, because that migration is what installs v2 and therefore
        cannot run through it. Anything else waits: applying it through legacy
        would mean sending a plan over stdin, which is the vulnerability.

        Args:
            migration: Migration descriptor.

        Returns:
            True on success.
        """
        if self.helper_v2_available():
            return self._apply_via_v2(migration)

        # No v2 yet, so the legacy helper is all there is. Refusing here would
        # be the stricter choice and the wrong one: it would leave a device
        # unable to migrate at all, which is worse than the state it is already
        # in. The escalation path is open on such a device today; what closes it
        # is the pivot, which is why the pivot is hoisted to the front rather
        # than everything else being blocked behind it.
        self.hardening_pending = True
        if migration.version in PIVOT_VERSIONS:
            _LOGGER.info(
                "Applying the pivot %s through the legacy helper — it is what "
                "installs the replacement, so it cannot go through it.",
                migration.version,
            )
        else:
            _LOGGER.warning(
                "Applying %s through the legacy helper: boneio-migrate-v2 is not "
                "available yet, so F-04 is still open on this device. "
                "The hardening is reported as unfinished and retried on each "
                "start.",
                migration.version,
            )
        return self._apply_via_legacy(migration)

    def _apply_via_legacy(self, migration: MigrationInfo) -> bool:
        """Apply a migration through the protocol 1 helper.

        Args:
            migration: Migration descriptor.

        Returns:
            True on success.
        """
        mod = importlib.import_module(migration.module_name)
        plan_fn = getattr(mod, "plan", None)
        if plan_fn is None:
            _LOGGER.error("Migration %s has no plan() function.", migration.module_name)
            return False

        actions: list[MigrationAction] = plan_fn()

        # Inject SHA256 from manifest into InstallFile actions
        enriched = self._inject_sha256(actions)

        plan_payload = {
            "version": migration.version,
            "actions": [a.to_dict() for a in enriched],
            "assets_base": str(ASSETS_DIR),
        }

        payload_json = json.dumps(plan_payload)

        try:
            result = subprocess.run(
                ["sudo", "-n", HELPER_PATH],
                input=payload_json,
                capture_output=True,
                text=True,
                timeout=120,
            )
        except subprocess.TimeoutExpired:
            _LOGGER.error("Migration %s timed out.", migration.version)
            return False
        except Exception as exc:
            _LOGGER.error("Migration %s subprocess error: %s", migration.version, exc)
            return False

        if result.returncode != 0:
            _LOGGER.error(
                "Migration %s failed (rc=%d): %s",
                migration.version,
                result.returncode,
                result.stderr.strip(),
            )
            return False

        # Record success flag
        self._write_applied_flag(migration)
        self._applied.add(migration.version)
        _LOGGER.info("Migration %s applied successfully.", migration.version)
        return True

    def _inject_sha256(self, actions: list[MigrationAction]) -> list[MigrationAction]:
        """Inject ``expected_sha256`` from MANIFEST into InstallFile actions.

        Args:
            actions: List of actions from a migration plan.

        Returns:
            Same list with sha256 injected into InstallFile entries.
        """
        for action in actions:
            if isinstance(action, InstallFile):
                # Compute manifest key: src is relative to assets/
                manifest_key = action.src
                if manifest_key in self._manifest:
                    action.expected_sha256 = self._manifest[manifest_key]
                else:
                    _LOGGER.warning(
                        "Asset '%s' not found in MANIFEST.sha256 — skipping sha256 check.",
                        action.src,
                    )
        return actions

    def _write_applied_flag(self, migration: MigrationInfo) -> None:
        """Write a .applied flag file for a successfully applied migration.

        Note: The flag is written by the helper (root-owned). This method
        is called if the helper writes stdout confirming success. If the
        directory is not writable by the boneio user we skip silently —
        the helper is responsible for writing the flag.

        Args:
            migration: The migration that was applied.
        """
        # Applied flags are written by boneio-migrate helper (as root).
        # We reload from disk to pick them up.
        self._load_applied_flags()

    def _check_overlay_in_current_kernel(self) -> None:
        """Ensure boneIO overlays are present where U-Boot and tooling expect them.

        Two destinations must be populated for the running kernel:

        * ``/boot/dtbs/$uname_r/`` — the only path U-Boot resolves bare overlay
          filenames from, and therefore the only one that affects boot
        * ``/boot/dtbs/$uname_r/overlays/`` — kernel/userspace overlay tooling

        This is a safety net for systems whose kernel was upgraded before the
        ``zz-boneio-overlay`` postinst hook existed. Until now it only ever
        checked and repaired ``overlays/``, so it reported success while leaving
        the boot-relevant path empty.

        Also verifies the *effective* state via
        ``/proc/device-tree/chosen/overlays/``. Files on disk prove nothing
        about what U-Boot merged, so a present-but-not-applied overlay is
        reported distinctly — it means uEnv.txt is wrong rather than the files
        being absent, and a reboot alone will not fix it.

        A copy that differs from the overlay boneIO ships (see
        :func:`overlay_util.stale_overlay_copies`) is repaired the same way:
        that is how a corrected overlay installed by a migration reaches the
        directories U-Boot reads.

        Sets :attr:`overlay_repair_needed` when files had to be copied and
        :attr:`overlay_applied` to the kernel-reported state.
        """
        try:
            kernel_version = overlay_util.kernel_release()
            if not kernel_version:
                return

            self.overlay_applied = overlay_util.is_boneio_overlay_applied()

            missing = overlay_util.missing_overlay_dirs(kernel_version)
            stale = overlay_util.stale_overlay_copies()
            if missing or stale:
                self.overlay_repair_needed = True
                self._repair_overlay_dirs(kernel_version, missing, stale)
            else:
                _LOGGER.debug(
                    "Overlay files present in both destinations for %s", kernel_version
                )

            if not self.overlay_applied:
                applied = overlay_util.applied_overlay_names()
                if missing:
                    _LOGGER.error(
                        "No boneIO overlay is active in the device tree and overlay "
                        "files were missing from %s. Files have been repaired where "
                        "possible — REBOOT REQUIRED. Inputs/outputs, Modbus UART and "
                        "1-Wire may be misconfigured until then. "
                        "Device tree currently reports: %s",
                        ", ".join(str(d) for d in missing),
                        applied or "no overlays at all",
                    )
                else:
                    # Files are in place, so uEnv.txt is the problem: wrong
                    # filename, a stale duplicate declaration, or
                    # enable_uboot_overlays not set. Rebooting will not help.
                    _LOGGER.error(
                        "boneIO overlay files are installed for %s but NO boneIO "
                        "overlay is active in the device tree. This points at "
                        "/boot/uEnv.txt, not at the files — check "
                        "enable_uboot_overlays=1 and a single "
                        "uboot_overlay_addr0=BONEIO-BLACK-PINS-*.dtbo line. "
                        "Device tree currently reports: %s",
                        kernel_version,
                        applied or "no overlays at all",
                    )
        except Exception as exc:
            _LOGGER.warning("Overlay check failed: %s", exc)

    def _repair_overlay_dirs(
        self, kernel_version: str, missing: list[Path], stale: list[Path] | None = None
    ) -> None:
        """Have boneio-system copy the missing or stale overlays into place.

        This used to pipe an ad-hoc plan to the legacy boneio-migrate, which
        1.6.6 removed, so on every 1.6.x controller it only logged that it
        could not help. boneio-system decides everything itself: the overlay
        uEnv.txt names, the files the board ships, sources under /boot/dtbs.
        It repairs the kernel uEnv.txt boots, which is the one that matters
        for the next boot, and never edits uEnv.txt from here.

        Args:
            kernel_version: Running kernel release.
            missing: Destination directories lacking boneIO overlays.
            stale: Copies that differ from the overlay boneIO ships.
        """
        stale = stale or []
        if missing:
            _LOGGER.warning(
                "No boneIO overlays in %s — asking boneio-system to repair.",
                ", ".join(str(d) for d in missing),
            )
        if stale:
            _LOGGER.warning(
                "%s differ from the overlay boneIO ships — asking boneio-system to "
                "replace them.",
                ", ".join(str(c) for c in stale),
            )

        if not system_ops.helper_supports("overlay-repair"):
            _LOGGER.error(
                "Cannot copy overlays — the installed boneio-system has no "
                "overlay-repair. Migration 1.6.27 installs it; check the "
                "migrations page in the panel."
            )
            return

        result = system_ops.overlay_repair()
        report = result.json()
        if report is None:
            _LOGGER.error(
                "Overlay repair failed (rc=%d): %s",
                result.returncode,
                result.stderr.strip() or "no report",
            )
            return

        status, message = report.get("status"), report.get("message")
        if status == "problem":
            _LOGGER.error("Overlay repair for kernel %s failed: %s", report.get("kernel"), message)
        elif status == "repaired":
            _LOGGER.warning(
                "Overlay repaired for kernel %s: %s. It takes effect on the next boot.",
                report.get("kernel"),
                message,
            )

        still_stale = overlay_util.stale_overlay_copies() if stale else []
        if still_stale and status != "problem":
            # A boneio-system older than the refresh copies only what is
            # missing and reports "ok" for the rest.
            _LOGGER.error(
                "%s still differ from the overlay boneIO ships; the installed "
                "boneio-system does not replace them (migration 1.6.31 installs "
                "one that does).",
                ", ".join(str(c) for c in still_stale),
            )

        still_missing = overlay_util.missing_overlay_dirs(kernel_version) if missing else []
        if still_missing and status != "problem":
            # Not something boneio-system repairs: uEnv.txt names no boneIO
            # overlay, or it boots another kernel than the one running.
            _LOGGER.warning(
                "%s still hold no boneIO overlay; boneio-system found nothing to "
                "copy for the overlay uEnv.txt loads (kernel %s)%s",
                ", ".join(str(d) for d in still_missing),
                report.get("kernel"),
                f": {message}" if message else ".",
            )

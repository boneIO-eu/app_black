"""Tests for how the runner chooses between the two migration helpers.

This is where it is decided whether F-04 is open on a given boot, so
the interesting cases are the transitions: no v2 yet, v2 present but broken, v2
working, and the moment in between when the pivot has just installed it.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from boneio.migrations.runner import (
    HARDENING_FIRST,
    HELPER_V2_PATH,
    MigrationInfo,
    MigrationRunner,
    PIVOT_VERSIONS,
    V2_ONLY_VERSIONS,
)


@pytest.fixture
def runner() -> MigrationRunner:
    return MigrationRunner()


def _info(version: str) -> MigrationInfo:
    return MigrationInfo(
        version=version,
        module_name=f"boneio.migrations.versions.v{version.replace('.', '_')}",
        description=f"migration {version}",
    )


def _completed(returncode: int, stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout="", stderr=stderr
    )


# ------------------------------------------------------------------- selftest


def test_v2_is_unavailable_when_it_is_not_installed(runner, monkeypatch):
    monkeypatch.setattr("os.path.isfile", lambda path: False)
    assert runner.helper_v2_available() is False


def test_v2_is_unavailable_when_its_selftest_fails(runner, monkeypatch):
    """Presence is not enough.

    A helper that parses but cannot verify signatures would refuse every
    migration, silently, on a device in a cabinet — so the decision to retire
    the old helper rests on the selftest, not on the file existing.
    """
    monkeypatch.setattr("os.path.isfile", lambda path: True)
    monkeypatch.setattr("os.access", lambda path, mode: True)
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: _completed(1, "anchor missing")
    )
    assert runner.helper_v2_available() is False


def test_v2_is_available_when_its_selftest_passes(runner, monkeypatch):
    monkeypatch.setattr("os.path.isfile", lambda path: True)
    monkeypatch.setattr("os.access", lambda path, mode: True)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _completed(0))
    assert runner.helper_v2_available() is True


def test_the_selftest_runs_once_per_startup(runner, monkeypatch):
    calls: list[list[str]] = []

    monkeypatch.setattr("os.path.isfile", lambda path: True)
    monkeypatch.setattr("os.access", lambda path, mode: True)

    def _run(argv, **kwargs):
        calls.append(argv)
        return _completed(0)

    monkeypatch.setattr(subprocess, "run", _run)
    runner.helper_v2_available()
    runner.helper_v2_available()
    assert len(calls) == 1
    assert calls[0] == ["sudo", "-n", HELPER_V2_PATH, "--selftest"]


def test_a_recheck_asks_again(runner, monkeypatch):
    """Needed right after the pivot, which installs v2 mid-run."""
    answers = iter([1, 0])
    monkeypatch.setattr("os.path.isfile", lambda path: True)
    monkeypatch.setattr("os.access", lambda path, mode: True)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _completed(next(answers)))

    assert runner.helper_v2_available() is False
    assert runner.helper_v2_available(recheck=True) is True


def test_a_selftest_that_cannot_run_is_not_treated_as_success(runner, monkeypatch):
    monkeypatch.setattr("os.path.isfile", lambda path: True)
    monkeypatch.setattr("os.access", lambda path, mode: True)

    def _explode(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="selftest", timeout=90)

    monkeypatch.setattr(subprocess, "run", _explode)
    assert runner.helper_v2_available() is False


# ---------------------------------------------------------------------- order


def test_the_hardening_migrations_go_first(runner, monkeypatch):
    """1.6.4 can fail and a failure stops everything behind it."""
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: False)
    pending = [_info(v) for v in ("1.5.4", "1.6.2", "1.6.4", "1.6.5", "1.6.6")]
    ordered = [m.version for m in runner._pivot_first(pending)]
    assert ordered[:2] == list(HARDENING_FIRST)
    assert ordered[2:] == ["1.5.4", "1.6.2", "1.6.4"]


def test_the_pivot_comes_before_the_retirement(runner, monkeypatch):
    """Retiring the old helper before installing the new one would be fatal."""
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: False)
    pending = [_info("1.6.6"), _info("1.6.5")]
    assert [m.version for m in runner._pivot_first(pending)] == ["1.6.5", "1.6.6"]


def test_the_order_is_untouched_when_nothing_needs_hoisting(runner, monkeypatch):
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: True)
    pending = [_info(v) for v in ("1.5.4", "1.6.2")]
    assert [m.version for m in runner._pivot_first(pending)] == ["1.5.4", "1.6.2"]


def test_a_device_still_on_15x_does_not_stall_before_the_pivot(runner, monkeypatch):
    """The failure this ordering exists to prevent.

    In plain version order the whole 1.5.x backlog would be applied through the
    legacy helper before the pivot was ever reached, leaving the escalation path
    open for the entire run.
    """
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: False)
    backlog = [_info(v) for v in ("1.5.4", "1.5.5", "1.5.6", "1.6.0", "1.6.5")]
    assert runner._pivot_first(backlog)[0].version == "1.6.5"


def test_a_helper_refresh_runs_before_the_migrations_that_need_it(runner):
    """A device whose v2 predates an action must get the new helper first.

    A helper installed by an early 1.6.0 development build has no
    ``remove_from_group``. Its pivot is already applied, so the only way to a
    newer helper is a later migration that reinstalls it — and in version order
    those sit behind 1.6.11, which that helper refuses, stopping the queue for
    good.
    """
    backlog = [_info(v) for v in ("1.6.10", "1.6.11", "1.6.16", "1.6.20", "1.6.36", "1.6.37")]
    ordered = [m.version for m in runner._pivot_first(backlog)]
    assert ordered == ["1.6.16", "1.6.36", "1.6.10", "1.6.11", "1.6.20", "1.6.37"]


def test_helper_refreshes_wait_for_the_pivot(runner):
    """Before 1.6.5 there is no v2 to refresh, and nothing that may install it."""
    backlog = [_info(v) for v in ("1.6.5", "1.6.6", "1.6.16")]
    assert [m.version for m in runner._pivot_first(backlog)] == ["1.6.5", "1.6.6", "1.6.16"]


def test_the_migration_that_recreates_caddy_keeps_its_place(runner):
    """It reinstalls v2 as well, but its container is wanted only without the package."""
    backlog = [_info(v) for v in ("1.6.36", "1.6.42", "1.6.44", "1.6.47")]
    ordered = [m.version for m in runner._pivot_first(backlog)]
    assert ordered == ["1.6.36", "1.6.42", "1.6.44", "1.6.47"]


# ------------------------------------------------------------------- dispatch


def test_v2_gets_a_version_and_nothing_else(runner, monkeypatch):
    """The entire fix, expressed as what is not in the request."""
    sent: dict = {}

    def _run(argv, input=None, **kwargs):
        sent.update(json.loads(input))
        return _completed(0)

    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: True)
    monkeypatch.setattr(subprocess, "run", _run)
    monkeypatch.setattr(runner, "_write_applied_flag", lambda migration: None)

    assert runner._apply_one(_info("1.6.1")) is True
    assert set(sent) == {"protocol", "version", "package_root"}
    assert sent["protocol"] == 2
    assert sent["version"] == "1.6.1"
    assert "actions" not in sent
    assert "assets_base" not in sent
    assert "validate_cmd" not in json.dumps(sent)


def test_a_refusal_from_v2_is_a_failure(runner, monkeypatch):
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: True)
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: _completed(1, "REFUSED: not signed")
    )
    flagged: list = []
    monkeypatch.setattr(runner, "_write_applied_flag", flagged.append)

    assert runner._apply_one(_info("1.6.1")) is False
    assert flagged == [], "a refused migration must not be marked as applied"


def test_without_v2_the_legacy_helper_is_used_and_the_state_is_reported(
    runner, monkeypatch
):
    """Refusing here would be stricter and wrong.

    A device with no v2 yet is in exactly the state it is in today. Blocking
    every migration would leave it unable to update at all, which is worse than
    unhardened — so legacy stays the fallback and the UI is told the hardening
    is unfinished.
    """
    used: list[str] = []
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: False)
    monkeypatch.setattr(
        runner, "_apply_via_legacy", lambda migration: used.append(migration.version) or True
    )

    assert runner._apply_one(_info("1.5.4")) is True
    assert used == ["1.5.4"]
    assert runner.hardening_pending is True


def test_the_pivot_itself_goes_through_the_legacy_helper(runner, monkeypatch):
    """It installs v2, so it cannot go through v2."""
    used: list[str] = []
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: False)
    monkeypatch.setattr(
        runner, "_apply_via_legacy", lambda migration: used.append(migration.version) or True
    )

    pivot = sorted(PIVOT_VERSIONS)[0]
    assert runner._apply_one(_info(pivot)) is True
    assert used == [pivot]


def test_v2_is_preferred_once_it_works(runner, monkeypatch):
    legacy: list[str] = []
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: True)
    monkeypatch.setattr(runner, "_apply_via_legacy", legacy.append)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _completed(0))
    monkeypatch.setattr(runner, "_write_applied_flag", lambda migration: None)

    pivot = sorted(PIVOT_VERSIONS)[0]
    runner._apply_one(_info(pivot))
    assert legacy == [], "the pivot went through legacy even though v2 works"


# ----------------------------------------------------------- the pivot moment


def test_v2_is_rechecked_immediately_after_the_pivot(runner, monkeypatch):
    """Otherwise the retirement migration would go through the old helper.

    That would mean the legacy helper removing itself over the very channel
    being closed — and it would do so using a plan supplied over stdin.
    """
    rechecks: list[bool] = []
    applied: list[str] = []

    def _available(recheck=False):
        rechecks.append(recheck)
        return False

    monkeypatch.setattr(runner, "helper_v2_available", _available)
    monkeypatch.setattr(
        runner, "_apply_via_legacy", lambda m: applied.append(m.version) or True
    )
    monkeypatch.setattr(runner, "_write_applied_flag", lambda m: None)

    runner._apply_pending([_info("1.6.5")])
    assert applied == ["1.6.5"]
    assert True in rechecks, "the runner did not re-evaluate v2 after the pivot"


def test_a_failed_pivot_leaves_the_device_working(runner, monkeypatch):
    """The whole reason v2 is installed at its own path."""
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: False)
    monkeypatch.setattr(runner, "_apply_via_legacy", lambda m: False)

    assert runner._apply_pending([_info("1.6.5"), _info("1.5.4")]) is False
    assert runner.status == "error"
    # The old helper is untouched by the pivot, so the next boot retries.
    assert runner.hardening_pending is True


def test_the_status_says_which_protocol_is_in_play(runner, monkeypatch):
    """The UI has to tell "not hardened yet" from "broken"."""
    monkeypatch.setattr(runner, "_load_manifest", lambda: None)
    monkeypatch.setattr(runner, "_discover_migrations", lambda: None)
    monkeypatch.setattr(runner, "_load_applied_flags", lambda: None)
    monkeypatch.setattr(runner, "_get_pending", lambda: [])
    monkeypatch.setattr(runner, "_helper_installed", lambda: True)
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: False)
    runner.hardening_pending = True

    status = runner.get_status_dict()
    assert status["helper_v2"] is False
    assert status["hardening_pending"] is True


# ------------------------------------------------- the gate after retirement


def test_a_device_with_only_v2_is_not_asked_to_bootstrap(runner, monkeypatch):
    """The bug this guards against would have surfaced on the first upgrade.

    Migration 1.6.6 removes /usr/sbin/boneio-migrate. The startup gate used to
    check that path alone, so the next pending migration on a hardened device
    would report "bootstrap required" and ask for a system password — putting
    back the prompt the whole exercise removes.
    """
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: True)
    monkeypatch.setattr(runner, "_helper_installed", lambda: False)
    assert runner._any_helper_available() is True


def test_a_device_with_only_the_legacy_helper_still_migrates(runner, monkeypatch):
    """The state every field device is in before the pivot."""
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: False)
    monkeypatch.setattr(runner, "_helper_installed", lambda: True)
    assert runner._any_helper_available() is True


def test_a_device_with_no_helper_at_all_needs_bootstrap(runner, monkeypatch):
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: False)
    monkeypatch.setattr(runner, "_helper_installed", lambda: False)
    assert runner._any_helper_available() is False


def test_the_startup_gate_uses_both_helpers(runner, monkeypatch):
    """End to end: v2 present, legacy gone, migrations pending."""
    monkeypatch.setattr(runner, "_load_manifest", lambda: None)
    monkeypatch.setattr(runner, "_discover_migrations", lambda: None)
    monkeypatch.setattr(runner, "_load_applied_flags", lambda: None)
    monkeypatch.setattr(runner, "_get_pending", lambda: [_info("1.6.10")])
    monkeypatch.setattr(runner, "_check_overlay_in_current_kernel", lambda: None)
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: True)
    monkeypatch.setattr(runner, "_helper_installed", lambda: False)
    monkeypatch.setattr(runner, "_ensure_helper_up_to_date", lambda: None)
    applied: list[str] = []
    monkeypatch.setattr(
        runner, "_apply_one", lambda m: applied.append(m.version) or True
    )

    runner.startup_check()
    assert runner.bootstrap_required is False, "a hardened device was asked for a password"
    assert applied == ["1.6.10"]


# ------------------------------------------------------- migrations v2 must do
#
# Some migrations use an action the legacy helper has never heard of. Sending
# one to it would be refused, and a refusal stops every migration behind it —
# so a controller whose pivot failed would stop migrating for good, over a
# hardening step rather than over anything it needs.


def test_a_v2_only_migration_is_deferred_rather_than_refused(runner, monkeypatch):
    applied = []
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: False)
    monkeypatch.setattr(runner, "_apply_one", lambda m: applied.append(m.version) or True)

    version = sorted(V2_ONLY_VERSIONS)[0]
    assert runner._apply_pending([_info(version), _info("1.5.4")]) is True
    assert version not in applied, "sent a v2-only migration to the legacy helper"
    assert "1.5.4" in applied, "the deferral blocked the migrations behind it"
    assert runner.hardening_pending is True


def test_a_v2_only_migration_is_applied_once_v2_works(runner, monkeypatch):
    applied = []
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: True)
    monkeypatch.setattr(runner, "_apply_one", lambda m: applied.append(m.version) or True)

    version = sorted(V2_ONLY_VERSIONS)[0]
    assert runner._apply_pending([_info(version)]) is True
    assert applied == [version]


def test_a_deferred_migration_is_not_marked_applied(runner, monkeypatch):
    """It has to come back on the next start, so nothing may record it."""
    written = []
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: False)
    monkeypatch.setattr(runner, "_apply_one", lambda m: written.append(m.version) or True)

    version = sorted(V2_ONLY_VERSIONS)[0]
    runner._apply_pending([_info(version)])
    assert written == []


def test_every_v2_only_version_uses_an_action_legacy_does_not_have(runner):
    """Guards the list against growing by habit.

    A version listed here that the old helper could in fact apply would be
    deferred for no reason on exactly the devices least able to afford it.
    """
    import importlib

    from boneio.migrations.runner import BOOTSTRAP_HELPER_SRC

    legacy_text = Path(BOOTSTRAP_HELPER_SRC).read_text()

    for version in V2_ONLY_VERSIONS:
        module = importlib.import_module(_module_name(version))
        kinds = {a.to_dict()["action"] for a in module.plan()}
        assert kinds, f"{version} has an empty plan"
        assert any(f'"{kind}"' not in legacy_text for kind in kinds), (
            f"{version} is marked v2-only but the legacy helper knows all of "
            f"{sorted(kinds)}"
        )


def _module_name(version: str) -> str:
    """Find the versions module for *version* by its VERSION attribute."""
    import importlib
    import pkgutil

    from boneio.migrations import versions

    for info in pkgutil.iter_modules(versions.__path__):
        module = importlib.import_module(f"{versions.__name__}.{info.name}")
        if getattr(module, "VERSION", None) == version:
            return f"{versions.__name__}.{info.name}"
    raise AssertionError(f"no migration module declares VERSION {version!r}")


# ----------------------------------------- migrations a later one makes moot


def _superseded(version, successor):
    info = _info(version)
    info.superseded_by = successor
    return info


def test_a_superseded_migration_is_skipped_when_its_successor_will_run(runner):
    """A device applying both from scratch writes the file once, not twice."""
    runner._all_migrations = [_superseded("1.6.13", "1.6.14"), _info("1.6.14")]
    runner._applied = set()
    assert [m.version for m in runner._get_pending()] == ["1.6.14"]


def test_it_is_skipped_when_its_successor_is_already_applied(runner):
    """Nothing left to do: the newer content is on the device."""
    runner._all_migrations = [_superseded("1.6.13", "1.6.14"), _info("1.6.14")]
    runner._applied = {"1.6.14"}
    assert runner._get_pending() == []


def test_a_skip_is_logged_once_not_on_every_status_request(runner, caplog):
    """The skipped one never gets an applied flag, and the panel polls the
    status: the same line every few seconds filled the journal."""
    runner._all_migrations = [_superseded("1.6.13", "1.6.14"), _info("1.6.14")]
    runner._applied = {"1.6.14"}
    with caplog.at_level("INFO", logger="boneio.migrations.runner"):
        for _ in range(3):
            assert runner._get_pending() == []
    assert sum("Skipping 1.6.13" in r.getMessage() for r in caplog.records) == 1


def test_it_still_runs_when_the_successor_is_not_in_this_release(runner):
    """Otherwise the work is dropped rather than deferred — a device on an
    older package would simply never get it."""
    runner._all_migrations = [_superseded("1.6.13", "1.6.14")]
    runner._applied = set()
    assert [m.version for m in runner._get_pending()] == ["1.6.13"]


def test_a_chain_of_supersessions_leaves_only_the_last(runner):
    runner._all_migrations = [
        _superseded("1.6.13", "1.6.14"),
        _superseded("1.6.14", "1.6.20"),
        _info("1.6.20"),
    ]
    runner._applied = set()
    assert [m.version for m in runner._get_pending()] == ["1.6.20"]


def test_an_ordinary_migration_is_untouched(runner):
    runner._all_migrations = [_info("1.6.13"), _info("1.6.14")]
    runner._applied = set()
    assert [m.version for m in runner._get_pending()] == ["1.6.13", "1.6.14"]


# --------------------------------------------- the Caddy container, created again


@pytest.fixture
def caddy(runner, monkeypatch):
    """A runner whose migrations succeed, and a record of what Caddy was asked."""
    from boneio.core import containers

    asked: list[str] = []
    state = {"mode": "container", "rc": 0}
    monkeypatch.setattr(runner, "helper_v2_available", lambda recheck=False: True)
    monkeypatch.setattr(runner, "_apply_via_v2", lambda m: True)
    monkeypatch.setattr(runner, "_write_applied_flag", lambda m: None)
    monkeypatch.setattr(containers, "proxy_mode", lambda: state["mode"])
    monkeypatch.setattr(containers, "helper_available", lambda recheck=False: True)
    monkeypatch.setattr(
        containers, "restart_caddy",
        lambda timeout=60: asked.append("restart-caddy")
        or containers.Result(state["rc"], "", "docker is not running", True),
    )
    return asked, state


def test_the_caddy_container_is_created_again_after_the_helpers_change(runner, caddy):
    """A container keeps the mounts it was created with: until it is made
    again it runs the init script from the application's own directory."""
    asked, _ = caddy
    assert runner._apply_pending([_info("1.6.47")]) is True
    assert asked == ["restart-caddy"]


def test_other_migrations_leave_caddy_alone(runner, caddy):
    asked, _ = caddy
    assert runner._apply_pending([_info("1.6.46")]) is True
    assert asked == []


def test_the_packaged_caddy_is_not_touched(runner, caddy):
    asked, state = caddy
    state["mode"] = "native"
    assert runner._apply_pending([_info("1.6.47")]) is True
    assert asked == []


def test_a_caddy_that_cannot_be_created_again_does_not_fail_the_migration(
    runner, caddy, caplog
):
    asked, state = caddy
    state["rc"] = 1
    assert runner._apply_pending([_info("1.6.47")]) is True
    assert runner.status == "ok"
    assert "could not be created again" in caplog.text


def test_a_failed_migration_does_not_touch_caddy(runner, caddy, monkeypatch):
    asked, _ = caddy
    monkeypatch.setattr(runner, "_apply_via_v2", lambda m: False)
    assert runner._apply_pending([_info("1.6.47")]) is False
    assert asked == []

"""A finished run leaves through the exit hooks and os._exit, not interpreter teardown."""

from __future__ import annotations

import atexit
import threading

import pytest

from boneio import bonecli
from boneio.core.config import write_lock


@pytest.fixture
def save_lock(monkeypatch):
    """A lock of the test's own: the real one is taken for good, as the process is about to end."""
    lock = threading.RLock()
    monkeypatch.setattr(write_lock, "CONFIG_WRITE_LOCK", lock)
    return lock


def test_exit_runs_the_hooks_then_leaves_with_the_code(monkeypatch, save_lock):
    order: list[object] = []
    monkeypatch.setattr(atexit, "_run_exitfuncs", lambda: order.append("hooks"))

    def fake_exit(code):
        order.append(code)
        raise SystemExit(code)

    monkeypatch.setattr(bonecli.os, "_exit", fake_exit)

    with pytest.raises(SystemExit):
        bonecli._exit_now(3)

    assert order == ["hooks", 3]


def test_no_save_can_start_once_the_exit_began(monkeypatch, save_lock):
    monkeypatch.setattr(atexit, "_run_exitfuncs", lambda: None)
    monkeypatch.setattr(bonecli.os, "_exit", lambda code: None)

    bonecli._exit_now(0)

    got_it: list[bool] = []
    saver = threading.Thread(target=lambda: got_it.append(save_lock.acquire(blocking=False)))
    saver.start()
    saver.join()
    assert got_it == [False]


def test_a_failing_hook_does_not_keep_the_process(monkeypatch, save_lock):
    def boom():
        raise RuntimeError("hook failed")

    monkeypatch.setattr(atexit, "_run_exitfuncs", boom)
    left: list[int] = []
    monkeypatch.setattr(bonecli.os, "_exit", left.append)

    bonecli._exit_now(0)

    assert left == [0]

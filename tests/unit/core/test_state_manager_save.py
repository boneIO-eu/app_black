"""The state file keeps up with the state in memory, whatever the event loop does while it is written."""

from __future__ import annotations

import asyncio
import json
import threading

import pytest

from boneio.core.state import manager as module
from boneio.core.state.manager import StateManager


class _ChangedWhileWritten(dict):
    """A section the event loop adds to while another thread walks it, as a toggle mid-save does."""

    def items(self):
        for pair in super().items():
            if threading.current_thread() is not threading.main_thread():
                self[f"late_{len(self)}"] = True
            yield pair


def _on_disk(path) -> str:
    return path.read_text(encoding="utf-8")


async def test_a_change_during_the_save_does_not_break_it(tmp_path):
    path = tmp_path / "state.json"
    states = StateManager(str(path))
    states._state["output"] = _ChangedWhileWritten(out_01=True, out_02=False)

    assert await states.save_state() is True
    assert json.loads(_on_disk(path)) == {"output": {"out_01": True, "out_02": False}}


async def test_the_file_format_is_unchanged(tmp_path):
    path = tmp_path / "state.json"
    states = StateManager(str(path))
    states._state.update({"output": {"out_01": True, "żarówka": False}, "cover": {"c1": {"position": 40}}})

    assert await states.save_state() is True
    assert _on_disk(path) == json.dumps(states.state, indent=2)


async def test_a_save_asked_for_during_a_write_follows_it(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    states = StateManager(str(path))
    states._state["output"] = {"out_01": True}

    in_fsync, release = threading.Event(), threading.Event()
    real_fsync = module.os.fsync

    def slow_fsync(fd):
        if not in_fsync.is_set():
            in_fsync.set()
            release.wait(5)
        real_fsync(fd)

    monkeypatch.setattr(module.os, "fsync", slow_fsync)

    first = asyncio.create_task(states.save_state())
    await asyncio.to_thread(in_fsync.wait, 5)
    # A toggle lands while the first write waits on the disk.
    states._state["output"]["out_02"] = True
    assert await states.save_state() is False
    release.set()
    await first

    assert json.loads(_on_disk(path)) == {"output": {"out_01": True, "out_02": True}}


async def test_the_final_save_at_shutdown_writes_at_once(tmp_path):
    path = tmp_path / "state.json"
    states = StateManager(str(path))
    states.save_attribute("output", "out_01", True)

    states.cancel_pending_and_save()

    assert _on_disk(path) == json.dumps({"output": {"out_01": True}}, indent=2)
    assert states._save_attributes_callback is None


async def test_an_older_write_does_not_land_over_the_final_one(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    states = StateManager(str(path))
    states._state["output"] = {"out_01": True}
    older = states._snapshot()
    states._state["output"]["out_01"] = False

    states.cancel_pending_and_save()
    states._write(*older)

    assert json.loads(_on_disk(path)) == {"output": {"out_01": False}}


async def test_a_save_asked_for_during_a_flush_follows_it(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    states = StateManager(str(path))
    states._state["output"] = {"out_01": True}
    in_fsync, release = threading.Event(), threading.Event()
    real_fsync = module.os.fsync

    def slow_fsync(fd):
        in_fsync.set()
        release.wait(5)
        real_fsync(fd)

    monkeypatch.setattr(module.os, "fsync", slow_fsync)
    flush = asyncio.create_task(states.flush())
    await asyncio.to_thread(in_fsync.wait, 5)
    states._state["output"]["out_02"] = True
    assert await states.save_state() is False
    release.set()
    assert await flush is True
    assert json.loads(_on_disk(path)) == {"output": {"out_01": True, "out_02": True}}


@pytest.mark.parametrize("asked", ["flush", "save_state"])
async def test_a_save_under_way_at_the_stop_writes_nothing_after_the_final_one(tmp_path, monkeypatch, asked):
    monkeypatch.setattr(module, "FLUSH_GATHER_SECONDS", 0)
    path = tmp_path / "state.json"
    states = StateManager(str(path))
    states._state["output"] = {"out_01": True}
    pending = asyncio.create_task(getattr(states, asked)())
    if asked == "flush":
        await asyncio.sleep(0)
    states.cancel_pending_and_save()
    states._state["output"]["out_01"] = False              # the stop itself turns it off
    assert await pending is True
    assert json.loads(_on_disk(path)) == {"output": {"out_01": True}}


async def test_a_save_asked_for_during_a_flush_is_not_made_after_the_final_one(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "FLUSH_GATHER_SECONDS", 0)
    path = tmp_path / "state.json"
    states = StateManager(str(path))
    states._state["output"] = {"out_01": True}
    in_fsync, release = threading.Event(), threading.Event()
    real_fsync = module.os.fsync

    def slow_fsync(fd):
        in_fsync.set()
        release.wait(5)
        real_fsync(fd)

    monkeypatch.setattr(module.os, "fsync", slow_fsync)
    flush = asyncio.create_task(states.flush())
    await asyncio.to_thread(in_fsync.wait, 5)
    assert await states.save_state() is False
    release.set()
    states.cancel_pending_and_save()
    states._state["output"]["out_01"] = False
    assert await flush is True
    assert json.loads(_on_disk(path)) == {"output": {"out_01": True}}


async def test_a_flush_cut_by_a_final_save_that_failed_is_not_saved(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "FLUSH_GATHER_SECONDS", 0)
    states = StateManager(str(tmp_path / "state.json"))
    flush = asyncio.create_task(states.flush())
    await asyncio.sleep(0)
    monkeypatch.setattr(states, "_replace_file", lambda payload: False)
    states.cancel_pending_and_save()
    monkeypatch.undo()
    assert await flush is False
    assert not (tmp_path / "state.json").exists()


async def test_a_flush_asked_for_after_the_final_save_is_not_saved(tmp_path):
    """What changed since is not in the file, and whoever asks may give up the only other copy."""
    path = tmp_path / "state.json"
    states = StateManager(str(path))
    states.cancel_pending_and_save()
    states._state["output"] = {"out_01": True}
    assert await asyncio.wait_for(states.flush(), 0.5) is False
    assert json.loads(_on_disk(path)) == {}

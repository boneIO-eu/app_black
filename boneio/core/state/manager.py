"""State files manager."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import tempfile
import threading
import time
from typing import Any

from boneio.core.atomic_file import write_atomically

_LOGGER = logging.getLogger(__name__)

#: How long a flush waits for others to share its write.
FLUSH_GATHER_SECONDS = 1.0

#: What the state file holds about the controller itself and not about its
#: configuration: how each relay board switches, detected on a cold boot only.
HARDWARE_SECTION = "hardware"

#: Which alarm is pending or triggered. True of this moment alone, so no
#: backup carries it and none brings it back.
ALARM_PHASE_SECTION = "alarm_phase"


def state_file_path(config_file: str) -> str:
    """The state file of the configuration ``config_file``.

    Beside the config directory, not in it: its name is the directory's name
    with ``state.json`` appended, which is where controllers have it.
    """
    return f"{os.path.split(config_file)[0]}state.json"


class StateManager:
    """StateManager to load and save states to file."""

    def __init__(self, state_file: str) -> None:
        """Initialize disk StateManager."""
        self._loop = asyncio.get_event_loop()
        self._lock = asyncio.Lock()
        self._file = state_file
        self._state = self.load_states()
        _LOGGER.info("Loaded state file from %s", self._file)
        self._file_uptodate = False
        self._save_attributes_callback = None
        # Set by the final save; nothing is written after it.
        self._shutting_down = False
        self._final_saved = False
        self._final_state: dict = {}
        # Set by start_over() and restore(): what every later save writes,
        # whatever the running application holds.
        self._held: dict | None = None
        # A save asked for while one is being written, done once that one is.
        self._save_again = False
        # Snapshots are numbered on the event loop, in the order the state
        # changed; the file never goes back to an older one than it has.
        self._write_lock = threading.Lock()
        self._snapshot_seq = 0
        self._written_seq = 0
        self._snapshot_at = time.monotonic()
        # The flush whose write has not started yet.
        self._next_flush: asyncio.Task[bool] | None = None
        self._writing: asyncio.Task[bool] | None = None

    def load_states(self) -> dict:
        """Load state file.

        If the file is corrupted or contains invalid JSON, logs an error,
        resets the file to an empty state, and returns an empty dictionary.
        All devices will use their default state (typically OFF).

        Returns:
            dict: The loaded state or empty dict if file is missing/corrupted.
        """
        try:
            with open(self._file) as state_file:
                datastore = json.load(state_file)
                return datastore
        except FileNotFoundError:
            _LOGGER.debug("State file %s not found, starting with empty state", self._file)
        except json.JSONDecodeError as err:
            _LOGGER.error(
                "State file %s is corrupted (JSON error: %s). "
                "Resetting to empty state. All devices will use default state (OFF).",
                self._file,
                err,
            )
            self._reset_state_file()
        except OSError as err:
            _LOGGER.error(
                "Failed to read state file %s: %s. Starting with empty state.",
                self._file,
                err,
            )
        return {}

    def _reset_state_file(self) -> None:
        """Reset state file to empty valid JSON.

        Creates a backup of the corrupted file before resetting.
        """
        import shutil
        from datetime import datetime

        try:
            # Create backup of corrupted file
            backup_file = f"{self._file}.corrupted.{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            shutil.copy2(self._file, backup_file)
            _LOGGER.info("Corrupted state file backed up to %s", backup_file)

            # Reset to empty state
            with open(self._file, "w", encoding="utf-8") as f:
                json.dump({}, f, indent=2)
            _LOGGER.info("State file %s reset to empty state", self._file)
        except OSError as err:
            _LOGGER.warning(
                "Failed to reset state file %s: %s. Continuing with empty state in memory.",
                self._file,
                err,
            )

    def del_attribute(self, attr_type: str, attribute: str) -> None:
        """Delete attribute"""
        if attr_type in self._state and attribute in self._state[attr_type]:
            del self._state[attr_type][attribute]

    def save_attribute(
        self, attr_type: str, attribute: str, value: Any
    ) -> None:
        """Save single attribute to state dict, scheduling async disk write.

        The value can be any JSON-serializable type (str, bool, int, float,
        dict, list). It is stored directly in the in-memory state dict and
        serialized to JSON when save_state() writes to disk.

        Args:
            attr_type: Category key (e.g. 'output', 'cover', 'irrigation').
            attribute: Entity identifier within the category.
            value: Any JSON-serializable value to persist.
        """
        if attr_type not in self._state:
            self._state[attr_type] = {}
        self._state[attr_type][attribute] = value
        self._save_soon()

    def save_to_the_end(self, attr_type: str, attribute: str, value: Any) -> None:
        """:meth:`save_attribute` that also reaches the file after the final save, by itself.

        What else changes after it is only how the application ends.
        """
        self.save_attribute(attr_type, attribute, value)
        if self._shutting_down and self._held is None:
            self._final_state.setdefault(attr_type, {})[attribute] = value
            self._snapshot_seq += 1
            self._write(self._snapshot_seq, json.dumps(self._final_state, indent=2))

    def _save_soon(self) -> None:
        """Schedule a save, putting off the one scheduled before."""
        if self._shutting_down:
            return
        if self._save_attributes_callback is not None:
            self._save_attributes_callback.cancel()
            self._save_attributes_callback = None
        self._save_attributes_callback = self._loop.call_later(
            1, lambda: self._loop.create_task(self.save_state())
        )

    def write_now(self) -> None:
        """Write the state in the background, without the pause that gathers changes.

        For what must outlive a power cut the next moment: every other change
        pushes the save that ``save_attribute`` schedules further away. One
        that fails is left to such a save.
        """
        if self._shutting_down:
            return
        self._writing = self._loop.create_task(self._write_or_save_soon())

    async def _write_or_save_soon(self) -> bool:
        if saved := await self.save_state():
            return saved
        self._save_soon()
        return False

    def keep_attribute(self, attr_type: str, attribute: str, value: Any, within: float) -> None:
        """Save an attribute that changes all the time, sparing the flash.

        In memory at once, so every save made for any other reason carries
        it; a save of its own only when the file is ``within`` seconds old.
        """
        self._state.setdefault(attr_type, {})[attribute] = value
        if time.monotonic() - self._snapshot_at >= within:
            self.save_attribute(attr_type, attribute, value)

    def start_over(self) -> bool:
        """Drop from the file every state but the hardware's, at once and for good.

        For when the configuration is replaced by another board's. The running
        application still holds the old states and goes on changing them until
        the restart; no save writes them again. Call on the event loop.

        Returns:
            bool: Whether the file was written.
        """
        held = self._state if self._held is None else self._held
        return self._hold({key: value for key, value in held.items() if key == HARDWARE_SECTION})

    def restore(self, path: str) -> bool:
        """Put back the states ``backup`` wrote to ``path``, at once and for good.

        They belong to the configuration restored with them, which the running
        application takes on at the restart, so no save writes anything else.
        The hardware's states stay as they are now. Call on the event loop.

        Returns:
            bool: Whether the file was written.
        """
        try:
            with open(path, encoding="utf-8") as f:
                states = json.load(f)
            if not isinstance(states, dict):
                raise ValueError("not a mapping")
        except (OSError, ValueError) as err:
            _LOGGER.error("The states in %s could not be read, keeping the present ones: %s", path, err)
            return False
        states.pop(ALARM_PHASE_SECTION, None)
        now = self._state if self._held is None else self._held
        if HARDWARE_SECTION in now:
            states[HARDWARE_SECTION] = now[HARDWARE_SECTION]
        return self._hold(states)

    def backup(self, path: str) -> None:
        """Write the states as the file should hold them now to ``path``.

        Raises:
            OSError: ``path`` cannot be written.
        """
        states = json.loads(self._snapshot()[1])
        states.pop(ALARM_PHASE_SECTION, None)
        write_atomically(path, json.dumps(states, indent=2))

    def _hold(self, states: dict) -> bool:
        """Write ``states`` now and at every later save."""
        self._held = json.loads(json.dumps(states))
        saved = self._save_state()
        if not saved:
            _LOGGER.error(
                "The state file %s still holds the old states. The next save writes it again; "
                "a restart before one succeeds starts from the old states.",
                self._file,
            )
        return saved

    def get(self, attr_type: str, attr: str, default_value: Any = None) -> Any:
        """Retrieve attribute from json."""
        attrs = self._state.get(attr_type)
        if attrs:
            return attrs.get(attr, default_value)
        return default_value

    @property
    def state(self) -> dict:
        """Retrieve all states."""
        return self._state

    def _snapshot(self) -> tuple[int, str]:
        """The state as the file holds it, numbered. Call on the event loop.

        Serialised where the state is changed: walked from another thread, a
        key added meanwhile raises "dictionary changed size during iteration".
        """
        self._snapshot_seq += 1
        self._snapshot_at = time.monotonic()
        state = self._state if self._held is None else self._held
        return self._snapshot_seq, json.dumps(state, indent=2)

    def _save_state(self) -> bool:
        """Save the state as it is now, synchronously."""
        return self._write(*self._snapshot())

    def _write(self, seq: int, payload: str) -> bool:
        """Write a snapshot to the file atomically, unless a newer one is there.

        Uses a temporary file and atomic rename to prevent corruption
        if disk is full or write fails mid-operation.

        Args:
            seq: The snapshot's number, from ``_snapshot``.
            payload: The serialised state.

        Returns:
            bool: True if the file holds this snapshot or a newer one, False otherwise.
        """
        with self._write_lock:
            if seq <= self._written_seq:
                return True
            if self._replace_file(payload):
                self._written_seq = seq
                return True
            return False

    def _replace_file(self, payload: str) -> bool:
        dir_path = os.path.dirname(self._file) or "."
        fd = None
        temp_path = None
        
        try:
            # Write to temporary file in same directory (for atomic rename)
            fd, temp_path = tempfile.mkstemp(
                suffix=".tmp",
                prefix=".state_",
                dir=dir_path
            )
            
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                fd = None  # os.fdopen takes ownership
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())  # Ensure data is on disk
            
            # Atomic rename (on POSIX systems)
            os.replace(temp_path, self._file)
            temp_path = None  # Successfully moved
            return True
            
        except OSError as err:
            _LOGGER.error(
                "Failed to save state file %s: %s. State kept in memory.",
                self._file,
                err
            )
            return False
        finally:
            # Cleanup on failure
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)
            if temp_path is not None:
                with contextlib.suppress(OSError):
                    os.unlink(temp_path)

    async def save_state(self) -> bool:
        """Async save state.
        
        Returns:
            bool: True if save succeeded, False otherwise.
        """
        if self._lock.locked():
            # The write in progress goes round once more when it is done.
            self._save_again = True
            return False
        async with self._lock:
            while True:
                if self._shutting_down:
                    return self._final_saved
                self._save_again = False
                snapshot = self._snapshot()
                try:
                    saved = await self._loop.run_in_executor(None, self._write, *snapshot)
                except RuntimeError as err:
                    if "Executor shutdown" in str(err):
                        # Python 3.13+: executor already closed, fall back to sync
                        _LOGGER.debug("Executor shutdown, saving state synchronously")
                        return self._write(*snapshot)
                    raise
                # The final save at shutdown writes whatever is left.
                if not self._save_again or self._shutting_down:
                    return saved

    async def flush(self) -> bool:
        """Return once the file holds the state as it is now; whether it does.

        Those who ask before the write starts share it. After the final save
        nothing more reaches the file. After start_over() or restore() the file
        does not hold the state.
        """
        if self._shutting_down or self._held is not None:
            return False
        if self._next_flush is None:
            self._next_flush = self._loop.create_task(self._flush())
        return await asyncio.shield(self._next_flush)

    async def _flush(self) -> bool:
        await asyncio.sleep(FLUSH_GATHER_SECONDS)
        async with self._lock:
            self._next_flush = None
            if self._shutting_down:
                # Asked for before the final save, which took the state with it.
                return self._final_saved
            self._save_again = False
            saved = await self._loop.run_in_executor(None, self._write, *self._snapshot())
        if self._save_again:
            await self.save_state()
        return saved

    def cancel_pending_and_save(self) -> None:
        """Cancel any pending deferred save and do a final synchronous write.

        Must be called during application shutdown BEFORE the event loop
        closes the default executor. This prevents the RuntimeError:
        'Executor shutdown has been called' on Python 3.13+.
        """
        self._shutting_down = True
        if self._save_attributes_callback is not None:
            self._save_attributes_callback.cancel()
            self._save_attributes_callback = None
        # Final synchronous save to persist any in-memory changes
        snapshot = self._snapshot()
        self._final_state = json.loads(snapshot[1])
        self._final_saved = self._write(*snapshot)
        _LOGGER.debug("StateManager: pending save cancelled, final state written: %s", self._final_saved)

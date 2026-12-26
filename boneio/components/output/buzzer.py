"""Buzzer Output module."""

from __future__ import annotations

import atexit
import contextlib
import logging
import os
import threading
from typing import override

from boneio.components.output.basic import BasicOutput
from boneio.const import MELODIES, OFF, ON, SWITCH

_LOGGER = logging.getLogger(__name__)


class _Pin:
    """The pin of a buzzer, held on, off, or by a melody.

    Everything that writes it or reads it does so here, under one lock: a
    melody writes only while it is the one playing, so none writes after the
    ON or OFF that ended it. One for each path, whatever outputs use it.
    """

    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.Lock()
        #: As it was last turned; a melody leaves it alone.
        self._on = False
        #: Set to end the melody that plays; None when none does.
        self._playing: threading.Event | None = None

    def turn(self, on: bool) -> None:
        """Hold it on or off; a melody ends, with no gap before an ON."""
        with self._lock:
            self._on = on
            self._end_melody()
            self._write(int(on))

    def play(self, rhythm: tuple[tuple[int, int], ...]) -> bool:
        """Play a rhythm once instead of the one that plays; False, and nothing is done, while it is on."""
        with self._lock:
            if self._is_on():
                return False
            ended = threading.Event()
            # Its own thread: neither a busy event loop nor a full executor stretches a sound.
            # Started before the other melody ends: without a thread that one plays on.
            threading.Thread(target=self._play, args=(rhythm, ended), name="buzzer melody", daemon=True).start()
            self._end_melody()
            self._playing = ended
            return True

    def silence(self) -> None:
        """End the melody that plays, if one does, with the pin as it was last turned."""
        with self._lock:
            if self._playing is not None:
                self._end_melody()
                self._write(int(self._on))

    def is_on(self) -> bool:
        """Whether it is on, a melody aside."""
        with self._lock:
            return self._is_on()

    def _is_on(self) -> bool:
        if self._playing is not None:
            return self._on
        try:
            with open(self.path) as f:
                return f.read().strip() != "0"
        except FileNotFoundError:
            return self._on
        except Exception as e:
            _LOGGER.warning("Failed to read buzzer state from sysfs: %s", e)
            return self._on

    def _end_melody(self) -> None:
        if self._playing is not None:
            self._playing.set()
            self._playing = None

    def _play(self, rhythm: tuple[tuple[int, int], ...], ended: threading.Event) -> None:
        for sound, silence in rhythm:
            for level, length in ((1, sound), (0, silence)):
                if level and not length:
                    continue  # a pause between two parts
                with self._lock:
                    if self._playing is not ended:
                        return
                    if not self._write(level):
                        # The melody is over; once more, or a sound would stay with the state off.
                        self._playing = None
                        self._write(int(self._on))
                        return
                if ended.wait(length / 1000):
                    return
        with self._lock:
            if self._playing is ended:
                self._playing = None

    def _write(self, value: int) -> bool:
        """Write the brightness to sysfs."""
        try:
            with open(self.path, "w") as f:
                f.write(str(value))
        except Exception as e:
            _LOGGER.error("Failed to write to buzzer sysfs at %s: %s", self.path, e)
            return False
        return True


#: The one :class:`_Pin` of each path.
_PINS: dict[str, _Pin] = {}


@atexit.register
def end_melodies() -> None:
    """End every melody, or the pin would stay as it is until the next start.

    Runs by itself at the end of the application; whoever ends it with
    ``os._exit``, which runs no exit hooks, calls it.
    """
    for pin in _PINS.values():
        pin.silence()


class BuzzerOutput(BasicOutput):
    """Represents a buzzer output controlled via sysfs LED interface."""

    def __init__(
        self,
        sysfs_path: str = "/sys/class/leds/boneio:buzzer/brightness",
        output_type: str = SWITCH,
        restored_state: bool = False,
        **kwargs,
    ) -> None:
        """Initialize Buzzer output.

        Args:
            sysfs_path: Path to the brightness file in sysfs.
            output_type: Home Assistant type (default is switch).
            restored_state: Whether to restore state.
            **kwargs: Extra arguments.
        """
        self._pin = _PINS.setdefault(sysfs_path, _Pin(sysfs_path))
        super().__init__(**kwargs, output_type=output_type, restored_state=restored_state)

        # Initialize the output state in sysfs
        self.init_state(restored_state)
        _LOGGER.debug("Setup Buzzer output with sysfs path %s", sysfs_path)

    def init_state(self, restored_state: bool) -> None:
        """Initialize the state in sysfs."""
        with contextlib.suppress(OSError):  # the write says so
            # Create directory if it doesn't exist (useful for test environments)
            os.makedirs(os.path.dirname(self._pin.path), exist_ok=True)
        self._pin.turn(restored_state)

    @property
    @override
    def is_active(self) -> bool:
        """Check if the buzzer is on by reading the sysfs file; one that plays a melody is not."""
        return self._pin.is_on()

    @override
    def turn_on(self, timestamp=None) -> None:
        """Turn on the buzzer."""
        self._pin.turn(True)
        self._state = ON
        if not timestamp:
            self._execute_momentary_turn(momentary_type=ON)

    @override
    def turn_off(self, timestamp=None) -> None:
        """Turn off the buzzer."""
        self._pin.turn(False)
        self._state = OFF
        if not timestamp:
            self._execute_momentary_turn(momentary_type=OFF)

    def refuses_melody(self) -> str | None:
        """Why it would play no melody now, as :meth:`play_melody` says it; None when it would."""
        if self.gone is not None:
            return "gone"
        if not self.check_interlock():
            return "interlock"
        return "on" if self.is_active else None

    def play_melody(self, name: str) -> str | None:
        """Play a melody once: no state, no event and no timed turn comes of it.

        Args:
            name: One of :data:`MELODIES`.

        Returns:
            None when it plays, else why it does not: ``gone``, no output has
            this id any more; ``interlock``, it could not be turned on either;
            ``on``, the buzzer sounds already.
        """
        return self.refuses_melody() or (None if self._pin.play(MELODIES[name]) else "on")

    def stop_melody(self) -> None:
        """End the melody that plays, with the pin as the state says."""
        self._pin.silence()

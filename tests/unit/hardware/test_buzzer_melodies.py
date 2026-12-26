"""A melody of the buzzer: played once by the pin alone, and never in the way of the buzzer as a siren.

The pin is a real file, as sysfs gives it, and the melodies run on their own
threads: what is checked is what the pin does.
"""

from __future__ import annotations

import asyncio
import random
import subprocess
import sys
import textwrap
import threading
import time
from unittest.mock import MagicMock

import pytest

from boneio.components.output import buzzer as buzzer_module
from boneio.components.output.buzzer import BuzzerOutput
from boneio.const import MELODIES, OFF, ON
from boneio.integration.interlock import SoftwareInterlockManager


@pytest.fixture
def pin(tmp_path):
    return tmp_path / "brightness"


@pytest.fixture
def written(monkeypatch):
    """Every level written to a pin, with when."""
    levels: list[tuple[int, float]] = []
    write = buzzer_module._Pin._write

    def seen(self, value):
        levels.append((value, time.monotonic()))
        return write(self, value)

    monkeypatch.setattr(buzzer_module._Pin, "_write", seen)
    return levels


def make(pin, **kwargs) -> BuzzerOutput:
    return BuzzerOutput(sysfs_path=str(pin), id="buzzer", name="Buzzer", event_bus=MagicMock(), topic_prefix="boneio",
                        message_bus=MagicMock(), **kwargs)


def sounding(pin) -> bool:
    return pin.read_text() == "1"


def melodies_running() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == "buzzer melody"]


async def until(condition, limit: float = 5.0) -> None:
    end = time.monotonic() + limit
    while not condition():
        assert time.monotonic() < end, "it did not happen"
        await asyncio.sleep(0.002)


@pytest.fixture(autouse=True)
async def none_left():
    yield
    await until(lambda: not melodies_running())


def test_the_rhythms_are_those_heard_on_the_controller():
    assert MELODIES == {
        "click": ((30, 0),),
        "confirm": ((60, 60), (60, 0)),
        "error": ((400, 120), (400, 0)),
        "doorbell": ((120, 80), (120, 80), (350, 0)),
        "entry": ((40, 460),) * 6,
        "warning": ((150, 100), (150, 100), (150, 100), (0, 600), (150, 100), (150, 100), (150, 100)),
        "fanfare": ((90, 60), (90, 60), (90, 60), (280, 80), (90, 60), (450, 0)),
        "sos": ((80, 80),) * 3 + ((240, 80),) * 3 + ((80, 80),) * 3,
    }


@pytest.mark.parametrize("name", MELODIES)
async def test_a_melody_sounds_as_often_and_as_long_as_it_says(pin, written, name):
    buzzer = make(pin)
    written.clear()
    assert buzzer.play_melody(name) is None
    await until(lambda: not melodies_running(), 10)

    sounds = [(on, off) for on, off in MELODIES[name] if on]
    ups = [at for level, at in written if level]
    # Each sound ends with the first silence written after it.
    lengths = [next(at for level, at in written if not level and at > up) - up for up in ups]
    assert len(ups) == len(sounds)
    for length, (on, _) in zip(lengths, sounds):
        assert length >= on / 1000 - 0.002
    assert not sounding(pin)


async def test_a_busy_loop_does_not_stretch_a_melody(pin, written):
    buzzer = make(pin)
    written.clear()
    buzzer.play_melody("confirm")
    time.sleep(0.5)  # noqa: ASYNC251 - the loop held on purpose
    assert [level for level, _ in written] == [1, 0, 1, 0]
    assert written[-1][1] - written[0][1] < 0.4


async def test_the_state_is_off_and_nobody_is_told(pin):
    buzzer = make(pin, momentary_turn_on="1s", momentary_turn_off="1s")
    buzzer.play_melody("error")
    await until(lambda: sounding(pin))
    assert buzzer.is_active is False and buzzer.state == OFF
    assert buzzer._momentary_due is None
    buzzer._event_bus.trigger_event.assert_not_called()
    buzzer._message_bus.send_message.assert_not_called()
    # Whoever has its state sent meanwhile tells of an output that is off.
    await buzzer.async_send_state()
    assert buzzer._message_bus.send_message.call_args.kwargs["payload"]["state"] == OFF
    buzzer.stop_melody()
    assert not sounding(pin)


async def test_it_does_not_play_while_the_buzzer_is_on(pin, written):
    buzzer = make(pin)
    await buzzer.async_turn_on()
    written.clear()
    assert buzzer.play_melody("click") == "on"
    await asyncio.sleep(0.1)
    assert written == [] and sounding(pin) and buzzer.state == ON


async def test_a_siren_starts_without_a_gap_and_goes_on(pin, written):
    buzzer = make(pin)
    buzzer.play_melody("error")
    await until(lambda: sounding(pin))
    written.clear()
    await buzzer.async_turn_on()
    await asyncio.sleep(0.6)  # past what the melody would have written
    assert [level for level, _ in written] == [1]
    assert buzzer.is_active is True and buzzer.state == ON


async def test_turned_off_it_is_silent_at_once(pin, written):
    buzzer = make(pin)
    buzzer.play_melody("error")
    await until(lambda: sounding(pin))
    written.clear()
    await buzzer.async_turn_off()
    assert not sounding(pin)
    await until(lambda: not melodies_running(), 0.3)
    assert [level for level, _ in written] == [0]


async def test_a_new_melody_replaces_the_one_playing(pin, written):
    buzzer = make(pin)
    buzzer.play_melody("error")
    await until(lambda: sounding(pin))
    assert buzzer.play_melody("click") is None
    await until(lambda: not melodies_running(), 0.4)  # the first would sound 0.4 s
    await asyncio.sleep(0.5)
    assert not sounding(pin)
    assert sum(level for level, _ in written) == 2


async def test_a_melody_that_gets_no_thread_leaves_the_other_playing_to_its_end(pin, monkeypatch):
    buzzer = make(pin)
    buzzer.play_melody("error")
    await until(lambda: sounding(pin))
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", MagicMock(side_effect=RuntimeError("can't start new thread")))
        with pytest.raises(RuntimeError):
            buzzer.play_melody("click")
    await until(lambda: not melodies_running())
    assert not sounding(pin)


async def test_an_interlock_that_refuses_on_refuses_it(pin):
    interlock = SoftwareInterlockManager()
    other = MagicMock(state=ON)
    interlock.register(other, ["g"])
    buzzer = make(pin, interlock_manager=interlock, interlock_groups=["g"])
    interlock.register(buzzer, ["g"])
    assert buzzer.play_melody("click") == "interlock"
    assert not melodies_running()
    buzzer._message_bus.send_message.assert_not_called()  # no ON told that never was
    other.state = OFF
    assert buzzer.play_melody("click") is None


async def test_a_buzzer_that_is_not_there_ends_the_melody_at_its_first_sound(tmp_path, caplog):
    buzzer = make("/proc/none/brightness")
    caplog.clear()
    buzzer.play_melody("sos")
    await until(lambda: not melodies_running(), 0.5)
    assert len([r for r in caplog.records if r.levelname == "ERROR"]) == 2  # the sound, and the silence after it
    assert buzzer.is_active is False


@pytest.mark.parametrize("fails", [1, 0])
async def test_a_step_that_cannot_be_written_leaves_the_pin_as_the_state_says(pin, monkeypatch, fails):
    """One failed write: the sound may have come through, and the silence did not."""
    write = buzzer_module._Pin._write
    failed: list[int] = []

    def once(self, value):
        if value == fails and not failed:
            failed.append(value)
            if value:
                write(self, value)
            return False
        return write(self, value)

    buzzer = make(pin)
    monkeypatch.setattr(buzzer_module._Pin, "_write", once)
    buzzer.play_melody("error")
    await until(lambda: failed and not melodies_running())
    assert not sounding(pin) and not buzzer.is_active and buzzer.state == OFF
    assert buzzer.play_melody("click") is None


async def test_another_output_on_the_same_buzzer_is_heard_too(pin):
    """One pin: a siren is one whichever output turned it on."""
    first, second = make(pin), make(pin)
    second.play_melody("error")
    await until(lambda: sounding(pin))
    first.turn_on()
    await asyncio.sleep(0.6)
    assert sounding(pin)
    assert second.play_melody("click") == "on"


@pytest.mark.parametrize("last", ["on", "off", "melody"])
async def test_whatever_comes_from_whatever_side_the_pin_ends_as_it_was_last_turned(pin, monkeypatch, last):
    monkeypatch.setitem(buzzer_module.MELODIES, "click", ((1, 1),) * 5)
    buzzer = make(pin)
    stop = time.monotonic() + 1.0

    def hammer(seed: int) -> None:
        dice = random.Random(seed)
        while time.monotonic() < stop:
            dice.choice((lambda: buzzer.turn_on(1.0), lambda: buzzer.turn_off(1.0), lambda: buzzer.play_melody("click")))()

    sides = [threading.Thread(target=hammer, args=(seed,)) for seed in range(6)]
    for side in sides:
        side.start()
    await asyncio.gather(*(asyncio.to_thread(side.join) for side in sides))

    if last == "on":
        buzzer.turn_on(1.0)
    else:
        buzzer.turn_off(1.0)
        if last == "melody":
            assert buzzer.play_melody("click") is None
    for _ in range(50):
        if last != "melody":
            assert sounding(pin) is (last == "on")
        await asyncio.sleep(0.002)
    await until(lambda: not melodies_running())
    assert sounding(pin) is buzzer.is_active is (last == "on")


@pytest.mark.parametrize("on", [True, False])
async def test_a_step_that_was_due_as_the_buzzer_was_turned_is_not_taken(pin, written, monkeypatch, on):
    """Both wait to write, the turn first: the step comes after it, and has to see that its melody is over."""
    monkeypatch.setitem(buzzer_module.MELODIES, "click", ((60, 60),) * 3)
    buzzer = make(pin)
    for _ in range(5):
        buzzer.turn_off(1.0)
        buzzer.play_melody("click")
        await until(lambda: sounding(pin))
        with buzzer._pin._lock:
            turning = threading.Thread(target=buzzer.turn_on if on else buzzer.turn_off, args=(1.0,))
            turning.start()
            time.sleep(0.09)  # noqa: ASYNC251 - the sound is over meanwhile
            written.clear()
        turning.join()
        await until(lambda: not melodies_running())
        assert written[-1][0] == on and sounding(pin) is on


async def test_nothing_is_written_after_the_turn_that_ended_a_melody(pin, written, monkeypatch):
    monkeypatch.setitem(buzzer_module.MELODIES, "click", ((1, 1),) * 20)
    buzzer = make(pin)
    for turn in range(200):
        buzzer.turn_off(1.0)
        buzzer.play_melody("click")
        time.sleep(random.random() / 500)  # noqa: ASYNC251
        on = bool(turn % 2)
        (buzzer.turn_on if on else buzzer.turn_off)(1.0)
        last = len(written)
        assert written[-1][0] == on
        time.sleep(0.003)  # noqa: ASYNC251
        assert len(written) == last and sounding(pin) is on


def test_the_end_of_the_application_ends_the_melody(pin):
    """Without it the pin would stay as the last step left it, and the buzzer sound until the next start."""
    code = textwrap.dedent(f"""
        import asyncio, sys, time
        from unittest.mock import MagicMock
        from boneio.components.output.buzzer import BuzzerOutput
        async def main():
            buzzer = BuzzerOutput(sysfs_path={str(pin)!r}, id="b", event_bus=MagicMock(), topic_prefix="b", message_bus=MagicMock())
            buzzer.play_melody("error")
            while open({str(pin)!r}).read() != "1":
                time.sleep(0.001)
            print("sounding", flush=True)
        asyncio.run(main())
    """)
    started = time.monotonic()
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "sounding", done.stderr
    assert pin.read_text() == "0", time.monotonic() - started

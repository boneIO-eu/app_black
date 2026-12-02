"""CANInput: an Edge Input 4 input in the same path as Black's own inputs.

The module detects clicks itself (same timings as MultiClickDetector) and
sends the result; the input passes it on without a detector of its own.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from boneio.components.input.remote.can import CANInput


def make_input(mode: str = "event", **kwargs) -> tuple[CANInput, list]:
    bus = MagicMock()
    events: list = []
    bus.trigger_event.side_effect = events.append
    inp = CANInput(
        device_id="ein4_hall", sensor_id="2", id="hall_2", name="Hall 2", event_bus=bus, actions={},
        mode=mode, **kwargs,
    )
    return inp, events


async def settle() -> None:
    for _ in range(3):
        await asyncio.sleep(0)


@pytest.mark.parametrize("code, clicks", [(3, ["single"]), (4, ["double"]), (6, ["long"])])
async def test_event_codes(code, clicks):
    inp, events = make_input()
    inp.on_event(code)
    await settle()
    assert [e.click_type for e in events] == clicks


async def test_triple_when_enabled():
    inp, events = make_input(enable_triple_click=True)
    inp.on_event(5)
    await settle()
    assert [e.click_type for e in events] == ["triple"]


async def test_triple_disabled_is_double_then_single():
    inp, events = make_input()
    inp.on_event(5)
    await settle()
    assert [e.click_type for e in events] == ["double", "single"]


async def test_unknown_code_ignored():
    inp, events = make_input()
    inp.on_event(9)
    await settle()
    assert events == []


async def test_event_mode_has_no_detector():
    inp, _ = make_input()
    assert inp._detector is None


async def test_long_has_no_duration():
    inp, events = make_input()
    inp.on_event(6)
    await settle()
    assert events[0].duration is None


async def test_state_reaches_binary_sensor():
    inp, events = make_input(mode="binary_sensor")
    inp.on_state(True, False)
    inp.on_state(False, False)
    await settle()
    assert [e.click_type for e in events] == ["pressed", "released"]
    assert not events[0].publish_only


async def test_inverted():
    inp, events = make_input(mode="binary_sensor", inverted=True)
    inp.on_state(False, False)  # inactive on the module = pressed here
    inp.on_state(True, False)
    await settle()
    assert [e.click_type for e in events] == ["pressed", "released"]


async def test_publish_only_runs_no_actions():
    """A state read at start is published, not acted on (Review Focus 3)."""
    inp, events = make_input(mode="binary_sensor")
    inp.on_state(True, True)
    await settle()
    assert events[0].click_type == "pressed"
    assert events[0].publish_only


async def test_state_ignored_in_event_mode_and_event_in_binary_mode():
    inp, events = make_input()
    inp.on_state(True, False)
    sensor, sensor_events = make_input(mode="binary_sensor")
    sensor.on_event(3)
    await settle()
    assert events == [] and sensor_events == []


async def test_pin():
    inp, _ = make_input()
    assert inp.pin == "can:ein4_hall:2"

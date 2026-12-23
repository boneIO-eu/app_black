"""One command to a remote output is one state event, whether and whenever its device reports the change."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from boneio.components.output.remote import RemoteOutputBase


class Device:
    """Takes every command; ``reports`` is what it tells before it answers."""

    def __init__(self, *reports: tuple):
        self.reports, self.sent = reports, []

    async def control_output(self, output_id, action, message_bus=None, brightness=None) -> bool:
        self.sent.append(action)
        for report in self.reports:
            self.output.on_remote_state_change(*report)
        return True


def _output(device: Device, **more) -> tuple[RemoteOutputBase, list]:
    bus = MagicMock()
    output = RemoteOutputBase(id="lamp", name="Lamp", device_id="d", output_id="o", remote_source="any",
                              event_bus=bus, **more)
    output._device_manager = device
    device.output = output
    events = []
    bus.trigger_event.side_effect = lambda event: events.append((event.state.state, event.state.brightness))
    return output, events


async def test_a_device_that_reports_nothing_is_taken_at_its_word():
    output, events = _output(Device())
    await output.async_turn_on()
    await output.async_turn_on()
    await output.async_turn_off()
    assert events == [("ON", None), ("ON", None), ("OFF", None)]


@pytest.mark.parametrize(("report", "told"), [((True,), ("ON", None)), ((True, 90), ("ON", 90))])
async def test_what_is_reported_before_the_answer_is_told_once(report, told):
    output, events = _output(Device(report))
    assert await output.async_turn_on() is True
    assert events == [told]


async def test_a_report_after_the_answer_adds_nothing():
    output, events = _output(Device())
    await output.async_turn_on()
    output.on_remote_state_change(True)
    assert events == [("ON", None)]


async def test_brightness_zero_that_is_reported_as_off_stays_off():
    output, events = _output(Device((False, 0)), supports_brightness=True)
    output.on_remote_state_change(True, 90)
    await output.async_set_brightness(0)
    assert events == [("ON", 90), ("OFF", 0)] and output.state == "OFF"


async def test_a_momentary_turn_follows_a_reported_change():
    device = Device((True,))
    output, _ = _output(device, momentary_turn_on="50ms")
    await output.async_turn_on()
    device.reports = ((False,),)
    await asyncio.sleep(0.15)
    assert device.sent == ["ON", "OFF"] and output.state == "OFF"


async def test_a_report_without_a_brightness_is_no_change_of_it():
    output, events = _output(Device(), supports_brightness=True)
    output._sync_initial_state()
    output.on_remote_state_change(False)
    assert events == [] and output._brightness == 0


async def test_an_owed_off_is_sent_when_the_device_says_again_that_it_is_there():
    device = Device((False,))
    output, _ = _output(device)
    output.on_device_availability_change(True)
    output.on_remote_state_change(True)
    output.on_device_availability_change(True)
    await asyncio.sleep(0)
    assert device.sent == []
    output._forced_off = True
    output.on_device_availability_change(True)
    await asyncio.sleep(0.01)
    assert device.sent == ["OFF"] and not output._forced_off

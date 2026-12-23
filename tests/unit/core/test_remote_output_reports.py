"""One command to a remote output is one state event, whether and whenever its device reports the change."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from boneio.components.output.remote import RemoteOutputBase
from boneio.core.remote.wled import WLEDRemoteDevice


class Device:
    """Takes every command; ``reports`` is what it tells before it answers."""

    reports_before_answer = True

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


# ── a device whose reports may be about something else ───────────────────


def _wled(output_id: str, state: dict, push: dict) -> tuple[RemoteOutputBase, list]:
    """An output of a WLED device in ``state`` that pushes ``push`` while a command's HTTP request is under way."""
    device = WLEDRemoteDevice(id="led", name="LED", host="10.0.0.5")
    device._process_ws_state({"state": state})
    bus = MagicMock()
    output = RemoteOutputBase(id="strip", name="Strip", device_id="led", output_id=output_id, remote_source="wled",
                              event_bus=bus, output_type="light", supports_brightness=True)
    output._device_manager = device
    output._register_state_callback()

    async def send(_state) -> bool:
        device._process_ws_state({"state": push})
        return True

    device._send_state = send
    events = []
    bus.trigger_event.side_effect = lambda event: events.append((event.state.state, event.state.brightness))
    return output, events


async def test_a_brightness_asked_for_stands_when_the_push_does_not_tell_it():
    output, events = _wled("main", {"on": False, "bri": 10}, {"on": True, "bri": 128})
    await output.async_set_brightness(128)
    assert (output.state, output._brightness) == ("ON", 128) and events[-1] == ("ON", 128)


async def test_a_push_about_another_segment_does_not_undo_a_command():
    segments = [{"id": 0, "on": False, "bri": 50}, {"id": 1, "on": False, "bri": 60}]
    output, events = _wled("1", {"on": True, "seg": segments},
                           {"seg": [{"id": 0, "on": True, "bri": 50}, {"id": 1, "on": False, "bri": 60}]})
    await output.async_turn_on()
    assert output.state == "ON" and events[-1][0] == "ON"


async def test_a_push_that_says_all_that_was_asked_is_the_one_event():
    output, events = _wled("1", {"on": True, "seg": [{"id": 1, "on": False, "bri": 60}]},
                           {"seg": [{"id": 1, "on": True, "bri": 128}]})
    await output.async_set_brightness(128)
    assert events == [("ON", 128)]

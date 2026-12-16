"""ESPHome binary sensor inputs: a state learnt is not a change.

The first state a device reports after connect, and a state already known
when an input registers, are taken without running actions; a change on a
live connection runs them. A report with ``missing_state`` says nothing.
A reload unregisters every ESPHome input callback.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from aioesphomeapi import BinarySensorState

from boneio.components.input.remote.esphome import ESPHomeBinarySensorInput
from boneio.const import PRESSED, RELEASED, SINGLE
from boneio.core.manager.remote_input_registrar import RemoteInputRegistrar
from boneio.core.remote import esphome
from boneio.core.remote.esphome import ESPHomeRemoteDevice

KEYS = {"btn": 1, "other": 2}


@pytest.fixture(autouse=True)
def _api_available():
    with patch.object(esphome, "ESPHOME_API_AVAILABLE", True):
        yield


def _device() -> ESPHomeRemoteDevice:
    device = ESPHomeRemoteDevice(id="esp", name="ESP", host="esp.local")
    device._binary_sensors = [{"id": sensor, "key": key} for sensor, key in KEYS.items()]
    return device


def _report(device: ESPHomeRemoteDevice, sensor: str, state: bool, missing: bool = False) -> None:
    device._on_state_change(BinarySensorState(key=KEYS[sensor], state=state, missing_state=missing))


def _input(mode: str = "binary_sensor", **kwargs) -> tuple[ESPHomeBinarySensorInput, MagicMock]:
    bus = MagicMock()
    remote_input = ESPHomeBinarySensorInput(
        id="btn_in", name="Button", device_id="esp", sensor_id="btn",
        event_bus=bus, actions={}, mode=mode, **kwargs,
    )
    return remote_input, bus


def _events(bus: MagicMock) -> list[tuple[str, bool]]:
    return [(c.args[0].click_type, c.args[0].publish_only) for c in bus.trigger_event.call_args_list]


async def _settle(seconds: float = 0) -> None:
    await asyncio.sleep(seconds)
    await asyncio.sleep(0)


async def test_the_first_state_after_connect_is_published_without_actions():
    device = _device()
    remote_input, bus = _input()
    device.register_binary_sensor_callback("btn", remote_input.on_remote_state_change)

    _report(device, "btn", True)
    await _settle()
    assert _events(bus) == [(PRESSED, True)]
    assert remote_input.is_active

    _report(device, "btn", False)
    await _settle()
    assert _events(bus)[1:] == [(RELEASED, False)]


async def test_in_event_mode_the_first_state_is_no_press():
    device = _device()
    remote_input, bus = _input(mode="event", long_press_duration=50, double_click_duration=50)
    device.register_binary_sensor_callback("btn", remote_input.on_remote_state_change)

    _report(device, "btn", True)  # held at connect
    await _settle(0.15)
    _report(device, "btn", False)  # its release, with no press seen
    await _settle(0.15)
    assert _events(bus) == []

    # The detector is not left half-way: a real click is one click.
    _report(device, "btn", True)
    await _settle(0.03)
    _report(device, "btn", False)
    await _settle(0.15)
    assert _events(bus) == [(SINGLE, False)]


async def test_an_input_registered_after_connect_learns_the_known_state():
    device = _device()
    _report(device, "btn", True)
    remote_input, bus = _input()

    device.register_binary_sensor_callback("btn", remote_input.on_remote_state_change)
    await _settle()

    assert remote_input.is_active
    assert _events(bus) == [(PRESSED, True)]


async def test_a_missing_state_neither_overwrites_the_known_one_nor_calls_back():
    device = _device()
    remote_input, bus = _input()
    device.register_binary_sensor_callback("btn", remote_input.on_remote_state_change)
    _report(device, "btn", True)
    await _settle()

    _report(device, "btn", False, missing=True)  # the device rebooting
    _report(device, "btn", True)
    await _settle()

    assert device._binary_sensor_states["btn"] is True
    assert _events(bus) == [(PRESSED, True)]


async def test_a_missing_first_state_does_not_count_as_known():
    device = _device()
    remote_input, bus = _input()
    device.register_binary_sensor_callback("btn", remote_input.on_remote_state_change)

    _report(device, "btn", False, missing=True)
    _report(device, "btn", True)
    await _settle()

    assert _events(bus) == [(PRESSED, True)]


async def test_a_reload_stops_the_previous_input_listening():
    """An input whose sensor changed must not keep reporting the old one under its id."""
    device = _device()
    manager = MagicMock()
    manager.parse_actions.return_value = {}
    registrar = RemoteInputRegistrar(manager=manager)
    devices = MagicMock()
    devices.get_device.return_value = device
    inputs: dict = {}

    registrar.register_all(inputs, devices, [{"id": "btn_in", "device_id": "esp", "input_id": "btn"}])
    registrar.unregister_all(inputs)
    registrar.register_all(inputs, devices, [{"id": "btn_in", "device_id": "esp", "input_id": "other"}])
    _report(device, "btn", True)
    _report(device, "btn", False)
    await _settle()

    assert [c.args[0].entity_id for c in manager._event_bus.trigger_event.call_args_list] == []
    assert "btn" not in device._binary_sensor_callbacks

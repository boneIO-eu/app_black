"""EdgeInput4Device: a module from config, before (or without) the bus."""

from __future__ import annotations

from unittest.mock import MagicMock

from boneio.core.manager.remote import RemoteDeviceManager
from boneio.core.remote.base import RemoteDeviceProtocol, RemoteDeviceType
from boneio.core.remote.can import BlackDevice, EdgeInput4Device


def make_device() -> EdgeInput4Device:
    return EdgeInput4Device(id="ein4_hall", name="Hall", serial=0xA83C6B64)


def test_create_device_from_config_without_bus():
    mgr = RemoteDeviceManager.__new__(RemoteDeviceManager)
    device = mgr._create_device(
        {"id": "ein4_hall", "name": "Hall", "protocol": "can", "device_type": "edge_input4",
         "can": {"serial": "a83c6b64"}}
    )
    assert isinstance(device, EdgeInput4Device)
    assert device.serial == 0xA83C6B64
    assert device.protocol is RemoteDeviceProtocol.CAN
    assert device.device_type is RemoteDeviceType.EDGE_INPUT4
    assert device.node_id is None
    assert not device.is_online


def test_a_can_device_without_device_type_is_a_black_as_the_schema_says():
    # The settings form leaves out a field at its schema default; a slave
    # Black renamed there came back as an input module and lost its inputs.
    mgr = RemoteDeviceManager.__new__(RemoteDeviceManager)
    device = mgr._create_device(
        {"id": "black_22fda742", "name": "Floor", "protocol": "can", "can": {"serial": "22fda742"}}
    )
    assert isinstance(device, BlackDevice)


def test_feed_states_calls_registered_inputs():
    device = make_device()
    one, three = MagicMock(), MagicMock()
    device.register_input_callback("1", one, MagicMock())
    device.register_input_callback("3", three, MagicMock())
    device.feed_states([1, 0, 0, 0], publish_only=True)
    one.assert_called_once_with(True, True)
    three.assert_called_once_with(False, True)


def test_feed_event_routes_by_input_number():
    device = make_device()
    events = {n: MagicMock() for n in "1234"}
    for n, cb in events.items():
        device.register_input_callback(n, MagicMock(), cb)
    device.feed_event(2, 4)
    events["2"].assert_called_once_with(4)
    for n in "134":
        events[n].assert_not_called()


def test_feed_event_for_unknown_input_is_ignored():
    device = make_device()
    device.feed_event(0, 3)
    device.feed_event(5, 3)


def test_bind_and_online():
    device = make_device()
    device.bind(3)
    device.set_online(True)
    assert device.node_id == 3
    assert device.is_online
    assert device.to_dict()["node_id"] == 3


async def test_no_outputs_to_control():
    assert await make_device().control_output("1", "ON") is False

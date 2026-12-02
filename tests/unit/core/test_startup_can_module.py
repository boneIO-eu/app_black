"""A controller starts the way runner.py starts it, with an Edge Input 4 on the bus.

The real Manager, input manager, remote device manager and CAN master, on a
python-can virtual bus with the module stand-in; every other subsystem is
stubbed. The order is runner.py's: the CAN master starts as a task right
away and recognises the module within a second or two, while remote devices
and their inputs register later, once the web stack has loaded (14 s later
on a BeagleBone). Unit tests that build the device first missed what that
order did: the module stayed unbound, and an input held while the controller
restarted had no state in Home Assistant until it changed.
"""

from __future__ import annotations

import asyncio
import inspect
import uuid
from unittest.mock import MagicMock

import pytest

from boneio.core.manager import manager as manager_module
from boneio.core.manager.canopen import CANopenManager
from boneio.core.manager.inputs import InputManager
from boneio.core.manager.manager import Manager
from boneio.core.manager.remote import RemoteDeviceManager
from boneio.core.manager.virtual_switches import VirtualSwitchManager
from boneio.hardware.can.node import NodeKind
from tests.mocks.edge_input4 import FakeEdgeInput4

SERIAL = "a83c6b64"
REAL = (Manager, InputManager, RemoteDeviceManager, VirtualSwitchManager)


class StateManager:
    def get(self, attr_type, attr, default_value=None):
        return default_value

    def save_attribute(self, attr_type, attribute, value):
        pass


async def wait_for(predicate, timeout: float = 3.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


@pytest.fixture
def channel() -> str:
    return f"test-{uuid.uuid4().hex}"


@pytest.fixture
def controller(monkeypatch, channel):
    """Manager as runner.py builds it from a configuration with one module on CAN."""
    for name, value in vars(manager_module).items():
        if (
            inspect.isclass(value)
            and value.__module__.startswith("boneio")
            and value not in REAL
            and not issubclass(value, BaseException)
        ):
            monkeypatch.setattr(manager_module, name, MagicMock(name=name))
    monkeypatch.setattr(Manager, "register_remote_outputs", lambda self: None)
    monkeypatch.setattr(CANopenManager, "CLIENT_INTERFACE", "virtual")
    monkeypatch.setattr(CANopenManager, "COLLISION_LISTEN_SECONDS", 0.05)
    monkeypatch.setattr(CANopenManager, "CLASSIFY_SDO_TIMEOUT", 0.2)
    monkeypatch.setattr(CANopenManager, "SWEEP_LISTEN_SECONDS", 0.05)
    monkeypatch.setattr(CANopenManager, "LSS_INTERVAL", 3600.0)

    remote_inputs = [
        {"id": "hall_1", "name": "Hall 1", "remote_source": "can", "device_id": "ein4_hall",
         "input_id": "1", "mode": "event", "show_in_ha": True},
        {"id": "hall_3", "name": "Hall 3", "remote_source": "can", "device_id": "ein4_hall",
         "input_id": "3", "mode": "binary_sensor", "show_in_ha": True},
    ]
    config_helper = MagicMock()
    config_helper.topic_prefix = "boneio/test"
    config_helper.network_info = {"mac": ""}
    config_helper.get_config.return_value = {"remote_inputs": remote_inputs}
    events: list = []
    event_bus = MagicMock()
    event_bus.trigger_event.side_effect = events.append
    manager = Manager(
        message_bus=MagicMock(),
        event_bus=event_bus,
        state_manager=StateManager(),
        config_helper=config_helper,
        config_file_path="/nonexistent/config.yaml",
        remote_devices=[{"id": "ein4_hall", "name": "Hall", "protocol": "can",
                         "device_type": "edge_input4", "can": {"serial": SERIAL}}],
        can={"enabled": True, "channel": channel, "node_id": 1, "mode": "master",
             "auto_setup": False, "restart_on_error": False},
    )
    return manager, events


async def test_input_held_during_a_restart_has_its_state_once_inputs_register(controller, channel):
    manager, events = controller
    fake = FakeEdgeInput4(channel, serial=int(SERIAL, 16), node_id=3).start()
    fake.set_input(3, 1)  # held while the controller was down
    try:
        # runner.py: the CAN master starts first, as a task ...
        can_task = asyncio.create_task(manager.start_canopen())
        await can_task
        fake.send_heartbeat()
        await wait_for(lambda: 3 in manager.canopen.nodes and manager.canopen.nodes[3].kind is NodeKind.EDGE_INPUT4)
        assert events == []  # nothing to give the state to yet

        # ... remote devices and their inputs only after the web stack.
        await manager.remote_devices.initialize(delay_seconds=0.0)
        await manager.register_remote_inputs()

        await wait_for(lambda: events)
        assert [(e.entity_id, e.click_type, e.publish_only) for e in events] == [("hall_3", "pressed", True)]
        device = manager.remote_devices.get_device("ein4_hall")
        assert device.node_id == 3
        assert device.is_online

        fake.send_event(1, 3)  # and a click after that runs its actions
        await wait_for(lambda: len(events) == 2)
        assert (events[1].entity_id, events[1].click_type, events[1].publish_only) == ("hall_1", "single", False)
    finally:
        fake.stop()
        if manager.canopen is not None:
            await manager.canopen.stop()

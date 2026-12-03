"""A controller starts the way runner.py starts it, with an Edge Input 4 or a slave Black on the bus.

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
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from boneio.const import INPUT_SENSOR
from boneio.core.events import EventBus
from boneio.core.manager import manager as manager_module
from boneio.core.manager.canopen import CANopenManager
from boneio.core.manager.inputs import InputManager
from boneio.core.manager.manager import Manager
from boneio.core.manager.remote import RemoteDeviceManager
from boneio.core.manager.virtual_switches import VirtualSwitchManager
from boneio.hardware.can.node import NodeKind
from boneio.models.events import InputEvent
from boneio.models.state import InputState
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


def _master(monkeypatch, channel, remote_devices, remote_inputs):
    """Manager as runner.py builds it, CAN master, from these remote devices and inputs."""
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
        remote_devices=remote_devices,
        can={"enabled": True, "channel": channel, "node_id": 1, "mode": "master",
             "auto_setup": False, "restart_on_error": False},
    )
    return manager, events


@pytest.fixture
def controller(monkeypatch, channel):
    """A master with one Edge Input 4 configured."""
    return _master(
        monkeypatch,
        channel,
        [{"id": "ein4_hall", "name": "Hall", "protocol": "can", "device_type": "edge_input4",
          "can": {"serial": SERIAL}}],
        [
            {"id": "hall_1", "name": "Hall 1", "remote_source": "can", "device_id": "ein4_hall",
             "input_id": "1", "mode": "event", "show_in_ha": True},
            {"id": "hall_3", "name": "Hall 3", "remote_source": "can", "device_id": "ein4_hall",
             "input_id": "3", "mode": "binary_sensor", "show_in_ha": True},
        ],
    )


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


SLAVE_SERIAL = "cc123456"  # low 32 bits of the slave's MAC


def _slave(channel, event_bus):
    """A slave Black (node 11): IN_05 a button, IN_07 a sensor held on."""
    inputs = {
        id_: SimpleNamespace(id=id_, name=id_, device_class=None, boneio_input=terminal, input_type=kind,
                             is_active=active)
        for id_, terminal, kind, active in (
            ("in_05", "in_05", "input", False),
            ("in_07", "in_07", INPUT_SENSOR, True),
            ("pin_only", "", INPUT_SENSOR, True),
        )
    }
    manager = MagicMock()
    manager.config_helper.network_info = {"mac": "aa:bb:cc:12:34:56"}
    manager.outputs.get_all_outputs.return_value = {}
    manager.covers.get_all_covers.return_value = {}
    manager.inputs.get_all_inputs.return_value = inputs
    manager.inputs.get_inputs_list.return_value = list(inputs.values())
    manager.event_bus = event_bus
    return CANopenManager(
        manager=manager,
        config={"enabled": True, "channel": channel, "node_id": 11, "mode": "slave", "auto_setup": False,
                "restart_on_error": False, "master_node_id": 1},
    )


def _input_event(entity_id, click_type, publish_only=False):
    state = InputState(name=entity_id, state=click_type, type="input", pin="", timestamp=0.0, boneio_input=entity_id)
    return InputEvent(entity_id=entity_id, click_type=click_type, state=state, publish_only=publish_only)


async def test_a_slave_blacks_inputs_are_the_masters_remote_inputs(monkeypatch, channel):
    manager, events = _master(
        monkeypatch,
        channel,
        [{"id": "salon", "name": "Salon", "protocol": "can", "device_type": "boneio_black",
          "can": {"serial": SLAVE_SERIAL}}],
        [
            {"id": "salon_5", "name": "Salon 5", "remote_source": "can", "device_id": "salon",
             "input_id": "5", "mode": "event"},
            {"id": "salon_7", "name": "Salon 7", "remote_source": "can", "device_id": "salon",
             "input_id": "7", "mode": "binary_sensor"},
        ],
    )
    slave_bus = EventBus(loop=asyncio.get_running_loop())
    await slave_bus.start()
    slave = _slave(channel, slave_bus)
    try:
        assert await slave.start()
        await manager.start_canopen()
        await wait_for(lambda: 11 in manager.canopen.nodes and manager.canopen.nodes[11].kind is NodeKind.BLACK)
        assert events == []

        await manager.remote_devices.initialize(delay_seconds=0.0)
        await manager.register_remote_inputs()

        # IN_07 was held before the master started: its state, no actions.
        await wait_for(lambda: events)
        assert [(e.entity_id, e.click_type, e.publish_only) for e in events] == [("salon_7", "pressed", True)]
        device = manager.remote_devices.get_device("salon")
        assert (device.node_id, device.is_online) == (11, True)

        slave_bus.trigger_event(_input_event("in_05", "double"))
        slave_bus.trigger_event(_input_event("in_05", "double_then_long"))  # stays on the slave
        slave._manager.inputs.get_all_inputs.return_value["in_07"].is_active = False
        slave_bus.trigger_event(_input_event("in_07", "released"))
        await wait_for(lambda: len(events) == 3)
        assert [(e.entity_id, e.click_type, e.publish_only) for e in events[1:]] == [
            ("salon_5", "double", False),
            ("salon_7", "released", False),
        ]
        assert slave._input_states == 0
    finally:
        await slave.stop()
        await slave_bus.stop()
        if manager.canopen is not None:
            await manager.canopen.stop()

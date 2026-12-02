"""Edge Input 4 frames reach the configured inputs, bound by serial.

Real manager and client on a python-can virtual bus, the module stand-in, an
EdgeInput4Device from config and CANInput objects on it.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from unittest.mock import MagicMock

import pytest

from boneio.components.input.remote.can import CANInput
from boneio.core.manager.canopen import CANopenManager
from boneio.core.manager.remote_input_registrar import RemoteInputRegistrar
from boneio.core.remote.can import EdgeInput4Device
from boneio.hardware.can.node import NodeKind
from tests.mocks.edge_input4 import FakeEdgeInput4

SERIAL = 0xA83C6B64


@pytest.fixture(autouse=True)
def _virtual_bus(monkeypatch):
    monkeypatch.setattr(CANopenManager, "CLIENT_INTERFACE", "virtual")
    monkeypatch.setattr(CANopenManager, "COLLISION_LISTEN_SECONDS", 0.05)
    monkeypatch.setattr(CANopenManager, "CLASSIFY_SDO_TIMEOUT", 0.2)
    monkeypatch.setattr(CANopenManager, "SWEEP_LISTEN_SECONDS", 0.05)
    monkeypatch.setattr(CANopenManager, "LSS_RESPONSE_TIMEOUT", 0.05)
    monkeypatch.setattr(CANopenManager, "LSS_INTERVAL", 3600.0)


@pytest.fixture
def channel() -> str:
    return f"test-{uuid.uuid4().hex}"


class Setup:
    def __init__(self, channel: str) -> None:
        self.device = EdgeInput4Device(id="ein4_hall", name="Hall", serial=SERIAL)
        self.events: list = []
        bus = MagicMock()
        bus.trigger_event.side_effect = self.events.append
        self.button = CANInput(device_id="ein4_hall", sensor_id="2", id="hall_button_2", name="Hall 2",
                               event_bus=bus, actions={}, mode="event")
        self.sensor = CANInput(device_id="ein4_hall", sensor_id="3", id="hall_sensor_3", name="Hall 3",
                               event_bus=bus, actions={}, mode="binary_sensor")
        self.device.register_input_callback("2", self.button.on_state, self.button.on_event)
        self.device.register_input_callback("3", self.sensor.on_state, self.sensor.on_event)
        manager = MagicMock()
        manager.config_helper.network_info = {"mac": ""}
        manager.remote_devices.get_all_devices.return_value = {"ein4_hall": self.device}
        self.mgr = CANopenManager(
            manager=manager,
            config={"enabled": True, "channel": channel, "node_id": 1, "mode": "master", "auto_setup": False,
                    "restart_on_error": False},
        )

    def clicks(self) -> list:
        return [(e.entity_id, e.click_type, e.publish_only) for e in self.events]

    def actions(self) -> list:
        """What ran actions - the states published at recognition arrive whenever their task runs."""
        return [(e.entity_id, e.click_type, e.publish_only) for e in self.events if not e.publish_only]


async def wait_for(predicate, timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


@pytest.fixture
async def setup(channel):
    s = Setup(channel)
    assert await s.mgr.start()
    yield s
    await s.mgr.stop()


async def identified(setup: Setup, fake: FakeEdgeInput4) -> None:
    fake.send_heartbeat()
    await wait_for(lambda: setup.device.node_id == fake.node_id)


async def test_click_reaches_input_event(setup, channel):
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=3).start()
    try:
        await identified(setup, fake)
        fake.send_event(2, 4)
        await wait_for(lambda: setup.actions())
        assert setup.actions() == [("hall_button_2", "double", False)]
    finally:
        fake.stop()


async def test_state_change_reaches_binary_sensor(setup, channel):
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=3).start()
    try:
        await identified(setup, fake)
        await wait_for(lambda: setup.events)  # the state read at recognition
        fake.send_state([0, 0, 1, 0])
        await wait_for(lambda: setup.actions())
        assert setup.actions() == [("hall_sensor_3", "pressed", False)]
    finally:
        fake.stop()


async def test_initial_states_published_without_actions(setup, channel):
    """Black restarted while an input was active (Review Focus 3)."""
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=3).start()
    fake.set_input(3, 1)
    try:
        await identified(setup, fake)
        await wait_for(lambda: setup.events)
        assert setup.clicks() == [("hall_sensor_3", "pressed", True)]
        assert setup.device.is_online
    finally:
        fake.stop()


async def test_device_configured_after_recognition_gets_states(setup, channel):
    """At start the bus recognises a module before remote_devices exist (seen on a BeagleBone)."""
    devices = setup.mgr._manager.remote_devices.get_all_devices
    devices.return_value = {}
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=3).start()
    fake.set_input(3, 1)
    try:
        fake.send_heartbeat()
        await wait_for(lambda: 3 in setup.mgr.nodes and setup.mgr.nodes[3].kind is NodeKind.EDGE_INPUT4)
        await asyncio.sleep(0.05)
        assert setup.events == []
        devices.return_value = {"ein4_hall": setup.device}
        setup.mgr.attach_configured_modules()
        assert setup.device.node_id == 3
        assert setup.device.is_online
        await wait_for(lambda: setup.events)
        assert setup.clicks() == [("hall_sensor_3", "pressed", True)]
    finally:
        fake.stop()


async def test_seq_gap_counted(setup, channel, caplog):
    caplog.set_level(logging.WARNING)
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=3).start()
    try:
        await identified(setup, fake)
        fake.send_event(2, 3)
        fake.seq += 2  # two frames lost
        fake.send_event(2, 3)
        await wait_for(lambda: setup.mgr.nodes[3].lost_events == 2)
        assert "lost 2 event(s) from module a83c6b64" in caplog.text
    finally:
        fake.stop()


async def test_boot_up_does_not_count_as_gap(setup, channel):
    """Review Focus 5: a restart resets seq."""
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=3).start()
    try:
        await identified(setup, fake)
        for _ in range(5):
            fake.send_event(2, 3)
        fake.send_boot_up()
        fake.send_event(2, 3)
        await wait_for(lambda: len([e for e in setup.events if e.click_type == "single"]) == 6)
        assert setup.mgr.nodes[3].lost_events == 0
    finally:
        fake.stop()


async def test_module_moved_to_new_id_keeps_binding(setup, channel):
    """Review Focus 4: the module gave node-id 3 up and got 5."""
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=3).start()
    try:
        await identified(setup, fake)
        fake.node_id = 5
        fake.send_boot_up()
        await wait_for(lambda: setup.device.node_id == 5)
        assert setup.mgr.nodes[3].kind is not NodeKind.EDGE_INPUT4
        fake.send_event(2, 3)
        await wait_for(lambda: setup.actions())
        assert setup.actions() == [("hall_button_2", "single", False)]
    finally:
        fake.stop()


async def test_unknown_serial_is_not_bound(setup, channel):
    fake = FakeEdgeInput4(channel, serial=0x1234, node_id=4).start()
    try:
        fake.send_heartbeat()
        await wait_for(lambda: 4 in setup.mgr.nodes and setup.mgr.nodes[4].kind is NodeKind.EDGE_INPUT4)
        fake.send_event(2, 3)
        await asyncio.sleep(0.1)
        assert setup.device.node_id is None
        assert setup.events == []
    finally:
        fake.stop()


# ------------------------------------------------------------ registration


def registrar(handles_modules: bool = True) -> RemoteInputRegistrar:
    manager = MagicMock()
    manager.canopen.handles_modules = handles_modules
    manager.parse_actions.return_value = {}
    return RemoteInputRegistrar(manager)


def entry(**over) -> dict:
    e = {"id": "hall_button_2", "remote_source": "can", "device_id": "ein4_hall", "input_id": "2", "mode": "event"}
    e.update(over)
    return e


async def test_registrar_creates_can_input_on_the_device():
    device = EdgeInput4Device(id="ein4_hall", name="Hall", serial=SERIAL)
    devices = MagicMock()
    devices.get_device.return_value = device
    inputs: dict = {}
    registrar().register_all(inputs, devices, [entry()])
    assert isinstance(inputs["hall_button_2"], CANInput)
    assert "2" in device._inputs


async def test_can_input_skipped_on_slave(caplog):
    caplog.set_level(logging.WARNING)
    devices = MagicMock()
    devices.get_device.return_value = EdgeInput4Device(id="ein4_hall", name="Hall", serial=SERIAL)
    inputs: dict = {}
    registrar(handles_modules=False).register_all(inputs, devices, [entry()])
    assert inputs == {}
    assert "hall_button_2" in caplog.text


async def test_can_input_on_a_device_that_is_not_a_module_is_refused(caplog):
    devices = MagicMock()
    devices.get_device.return_value = MagicMock(spec=[])
    inputs: dict = {}
    registrar().register_all(inputs, devices, [entry()])
    assert inputs == {}

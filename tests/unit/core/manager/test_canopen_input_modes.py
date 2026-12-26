"""Each Edge Input 4 input is a button or a sensor - Black's config decides.

The module's 0x2100:n event mask: 0xFF sends click events (event entity),
0x00 only the state (binary sensor). The master writes what remote_inputs
asks for when it recognises the module and after a reload, then "save" once,
and nothing at all when the module already matches.
"""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import MagicMock

import pytest

from boneio.core.manager.canopen import CANopenManager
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


def device_with(modes: dict[str, str]) -> EdgeInput4Device:
    device = EdgeInput4Device(id="ein4_hall", name="Hall", serial=SERIAL)
    for n, mode in modes.items():
        device.register_input_callback(n, MagicMock(), MagicMock(), mode=mode)
    return device


async def start(channel: str, device: EdgeInput4Device) -> CANopenManager:
    manager = MagicMock()
    manager.config_helper.network_info = {"mac": ""}
    manager.remote_devices.get_all_devices.return_value = {"ein4_hall": device}
    mgr = CANopenManager(manager=manager, config={
        "enabled": True, "channel": channel, "node_id": 1, "mode": "master", "auto_setup": False,
        "restart_on_error": False})
    assert await mgr.start()
    return mgr


async def wait_for(predicate, timeout: float = 3.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


def test_device_masks():
    device = device_with({"1": "event", "3": "binary_sensor"})
    assert device.event_masks() == {1: 0xFF, 3: 0x00}


async def test_modes_written_on_recognition(channel):
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=3).start()
    mgr = await start(channel, device_with({"1": "event", "3": "binary_sensor"}))
    try:
        fake.send_heartbeat()
        await wait_for(lambda: fake.saved_masks is not None)
        assert fake.event_masks == [0xFF, 0xFF, 0x00, 0xFF]
        assert fake.saved_masks == [0xFF, 0xFF, 0x00, 0xFF]
        assert [d[:2] for d in fake.downloads] == [(0x2100, 3), (0x1010, 1)]
        assert mgr.nodes[3].event_masks == [0xFF, 0xFF, 0x00, 0xFF]
    finally:
        await mgr.stop()
        fake.stop()


async def test_matching_modes_write_nothing(channel):
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=3).start()
    fake.event_masks = [0xFF, 0xFF, 0x00, 0x00]
    mgr = await start(channel, device_with({"1": "event", "3": "binary_sensor", "4": "binary_sensor"}))
    try:
        fake.send_heartbeat()
        await wait_for(lambda: 3 in mgr.nodes and mgr.nodes[3].kind is NodeKind.EDGE_INPUT4)
        await asyncio.sleep(0.3)
        assert fake.downloads == []
    finally:
        await mgr.stop()
        fake.stop()


async def test_masks_read_on_recognition(channel):
    fake = FakeEdgeInput4(channel, serial=0x1234, node_id=4).start()  # not configured here
    fake.event_masks = [0x00, 0xFF, 0x48, 0xFF]
    mgr = await start(channel, device_with({}))
    try:
        fake.send_heartbeat()
        await wait_for(lambda: 4 in mgr.nodes and mgr.nodes[4].kind is NodeKind.EDGE_INPUT4)
        assert mgr.nodes[4].event_masks == [0x00, 0xFF, 0x48, 0xFF]
        assert mgr.nodes[4].to_dict()["event_masks"] == [0x00, 0xFF, 0x48, 0xFF]
        assert fake.downloads == []
    finally:
        await mgr.stop()
        fake.stop()


async def test_modes_follow_reload(channel):
    device = device_with({"3": "binary_sensor"})
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=3).start()
    mgr = await start(channel, device)
    try:
        fake.send_heartbeat()
        await wait_for(lambda: fake.event_masks[2] == 0x00 and fake.saved_masks is not None)
        # The panel changed input 3 to a button; reload made a new device.
        reloaded = device_with({"3": "event"})
        mgr._manager.remote_devices.get_all_devices.return_value = {"ein4_hall": reloaded}
        await mgr.sync_module_modes()
        assert fake.event_masks[2] == 0xFF
        assert fake.saved_masks[2] == 0xFF
    finally:
        await mgr.stop()
        fake.stop()


async def test_registering_remote_inputs_syncs_modes():
    """A reload of remote_inputs reaches the module without a restart."""
    from unittest.mock import AsyncMock

    from boneio.core.manager.manager import Manager

    mgr = Manager.__new__(Manager)
    mgr._reload_reasons = {}
    mgr._config_helper = MagicMock()
    mgr._config_helper.get_config.return_value = {"remote_inputs": []}
    mgr.inputs = MagicMock()
    mgr.inputs._remote_registrar.start = AsyncMock()
    mgr.remote_devices = MagicMock(follow_covers=AsyncMock())
    mgr.outputs = MagicMock(_outputs={})
    mgr.covers = MagicMock(_covers={})
    mgr.canopen = MagicMock()
    mgr.canopen.sync_module_modes = AsyncMock()
    await mgr.register_remote_inputs()
    await asyncio.sleep(0)
    mgr.canopen.sync_module_modes.assert_awaited_once()

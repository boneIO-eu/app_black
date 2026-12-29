"""Another node on our own node-id at start.

An Edge Input 4 there gives the number up as soon as it hears this controller
(firmware rule), so the controller starts anyway; another Black or an unknown
node keeps CAN from starting, as before.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from unittest.mock import MagicMock

import pytest

from boneio.core.manager.canopen import CANopenManager
from boneio.hardware.can.client import CANopenClient
from tests.mocks.edge_input4 import FakeEdgeInput4


@pytest.fixture(autouse=True)
def _virtual_bus(monkeypatch):
    monkeypatch.setattr(CANopenManager, "CLIENT_INTERFACE", "virtual")
    monkeypatch.setattr(CANopenManager, "SWEEP_LISTEN_SECONDS", 0.05)
    monkeypatch.setattr(CANopenManager, "LSS_RESPONSE_TIMEOUT", 0.05)
    monkeypatch.setattr(CANopenManager, "COLLISION_LISTEN_SECONDS", 0.4)
    monkeypatch.setattr(CANopenManager, "CLASSIFY_SDO_TIMEOUT", 0.2)


@pytest.fixture
def channel() -> str:
    return f"test-{uuid.uuid4().hex}"


def make_manager(channel: str, mode: str = "master") -> CANopenManager:
    return CANopenManager(
        manager=MagicMock(),
        config={"enabled": True, "channel": channel, "node_id": 1, "mode": mode, "auto_setup": False,
                "restart_on_error": False},
    )


async def heartbeat_while(start, send) -> bool:
    async def beat():
        for _ in range(8):
            send()
            await asyncio.sleep(0.05)

    beating = asyncio.create_task(beat())
    try:
        return await start()
    finally:
        beating.cancel()


@pytest.mark.parametrize("mode", ["master", "slave"])
async def test_module_on_own_id_does_not_block_start(channel, mode, caplog):
    caplog.set_level(logging.INFO)
    fake = FakeEdgeInput4(channel, serial=0xA83C6B64, node_id=1).start()
    mgr = make_manager(channel, mode)
    try:
        assert await heartbeat_while(mgr.start, fake.send_heartbeat)
        assert "CAN input controller" in caplog.text
    finally:
        await mgr.stop()
        fake.stop()


async def test_black_on_own_id_blocks_start(channel):
    other = CANopenClient(channel=channel, node_id=1, interface="virtual")
    assert await other.connect()
    mgr = make_manager(channel)
    try:
        assert not await heartbeat_while(mgr.start, lambda: other._network.send_message(0x701, b"\x05"))
    finally:
        await mgr.stop()
        await other.disconnect()


async def test_silent_node_on_own_id_blocks_start(channel):
    fake = FakeEdgeInput4(channel, serial=1, node_id=1, sdo=False).start()
    mgr = make_manager(channel)
    try:
        assert not await heartbeat_while(mgr.start, fake.send_heartbeat)
    finally:
        await mgr.stop()
        fake.stop()


async def test_no_one_on_own_id_starts(channel):
    mgr = make_manager(channel)
    try:
        assert await mgr.start()
    finally:
        await mgr.stop()


async def test_start_waits_for_an_interface_the_driver_registers_late(channel, monkeypatch):
    from unittest.mock import AsyncMock

    from boneio.hardware.can import interface

    looks = iter([False, False, True])
    monkeypatch.setattr(interface, "interface_exists", lambda _channel: next(looks))
    monkeypatch.setattr(interface, "setup_can_interface", AsyncMock(return_value=True))
    monkeypatch.setattr(CANopenManager, "INTERFACE_POLL_SECONDS", 0.01)
    mgr = CANopenManager(
        manager=MagicMock(),
        config={"enabled": True, "channel": channel, "node_id": 1, "auto_setup": True, "restart_on_error": False},
    )
    try:
        assert await mgr.start()
    finally:
        await mgr.stop()


async def test_start_gives_up_on_an_interface_that_never_appears(channel, monkeypatch):
    from boneio.hardware.can import interface

    monkeypatch.setattr(interface, "interface_exists", lambda _channel: False)
    monkeypatch.setattr(CANopenManager, "INTERFACE_POLL_SECONDS", 0.01)
    monkeypatch.setattr(CANopenManager, "INTERFACE_WAIT_SECONDS", 0.05)
    mgr = CANopenManager(
        manager=MagicMock(),
        config={"enabled": True, "channel": channel, "node_id": 1, "auto_setup": True, "restart_on_error": False},
    )
    assert not await mgr.start()


async def test_socketcan_can_load_during_setup_but_never_opens_on_failure(channel, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from boneio.core.manager import canopen as module
    from boneio.hardware.can import interface

    loop = asyncio.get_running_loop()
    loaded = asyncio.Event()
    connect = AsyncMock()

    def load(name):
        if name == "can.interfaces.socketcan":
            loop.call_soon_threadsafe(loaded.set)

    async def fail_setup(channel, bitrate):
        await asyncio.wait_for(loaded.wait(), 1)
        return False

    monkeypatch.setattr(module, "importlib", SimpleNamespace(import_module=load))
    monkeypatch.setattr(interface, "interface_exists", lambda _: True)
    monkeypatch.setattr(interface, "setup_can_interface", fail_setup)
    monkeypatch.setattr(CANopenManager, "CLIENT_INTERFACE", "socketcan")
    monkeypatch.setattr(CANopenClient, "connect", connect)
    mgr = CANopenManager(
        manager=MagicMock(),
        config={"enabled": True, "channel": channel, "node_id": 1, "auto_setup": True},
    )
    assert not await mgr.start()
    assert loaded.is_set()
    connect.assert_not_awaited()

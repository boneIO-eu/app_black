"""CANopenClient receives frames from a real (virtual) bus.

Until this, the client never subscribed to anything: heartbeats and PDOs from
other nodes did not reach the manager on a real bus, only in tests that called
the callbacks directly.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import struct
import threading
import uuid

import can
import pytest

from boneio.hardware.can.client import CANopenClient
from tests.mocks.edge_input4 import FakeEdgeInput4

try:
    import canopen
except ImportError:
    import canopen_asyncio as canopen  # type: ignore[no-redef]


@pytest.fixture
def channel() -> str:
    return f"test-{uuid.uuid4().hex}"


@pytest.fixture
async def client(channel):
    c = CANopenClient(channel=channel, node_id=1, interface="virtual", identity_serial=0xB1AC0001)
    assert await c.connect()
    yield c
    await c.disconnect()


@pytest.fixture
def other(channel):
    bus = can.Bus(interface="virtual", channel=channel)
    yield bus
    bus.shutdown()


def _send(bus: can.BusABC, cob_id: int, data: bytes) -> None:
    bus.send(can.Message(arbitration_id=cob_id, data=data, is_extended_id=False))


async def _collect(register, count: int = 1, timeout: float = 1.0) -> list:
    got: list = []
    done = asyncio.Event()

    def cb(*args):
        got.append((*args, threading.current_thread() is threading.main_thread()))
        if len(got) >= count:
            done.set()

    register(cb)
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(done.wait(), timeout)
    return got


async def test_heartbeat_reaches_callback_on_loop_thread(client, other):
    task = asyncio.ensure_future(_collect(client.add_heartbeat_callback))
    await asyncio.sleep(0)
    _send(other, 0x705, b"\x05")
    assert await task == [(5, "OPERATIONAL", True)]


async def test_boot_up_state(client, other):
    task = asyncio.ensure_future(_collect(client.add_heartbeat_callback))
    await asyncio.sleep(0)
    _send(other, 0x705, b"\x00")
    assert await task == [(5, "BOOT-UP", True)]


async def test_tpdo1_tpdo2_and_own_rpdo_reach_pdo_callbacks(client, other):
    task = asyncio.ensure_future(_collect(client.add_pdo_callback, count=4, timeout=0.5))
    await asyncio.sleep(0)
    _send(other, 0x185, b"\x01\x00\x00\x00")
    _send(other, 0x285, b"\x01\x03\x00")
    _send(other, 0x201, b"\x00\x01\x00\x0a")
    _send(other, 0x202, b"\x00\x01\x00\x0a")  # RPDO for someone else
    got = await task
    assert [(cob, bytes(data)) for cob, data, _ in got] == [
        (0x185, b"\x01\x00\x00\x00"),
        (0x285, b"\x01\x03\x00"),
        (0x201, b"\x00\x01\x00\x0a"),
    ]
    assert all(on_loop for *_, on_loop in got)


async def test_heartbeat_on_own_id_from_another_node_is_delivered(client, other):
    """Our own frames never come back; one on our id is another node (collision)."""
    task = asyncio.ensure_future(_collect(client.add_heartbeat_callback, timeout=0.3))
    await asyncio.sleep(0)
    _send(other, 0x701, b"\x05")
    assert await task == [(1, "OPERATIONAL", True)]


async def test_sdo_upload_to_own_node_id_asks_the_bus(client, channel):
    fake = FakeEdgeInput4(channel, serial=0xA83C6B64, node_id=1).start()
    try:
        assert await client.sdo_upload(1, 0x1018, 2) == (0x45494E34).to_bytes(4, "little")
    finally:
        fake.stop()


async def test_frame_after_disconnect_is_dropped_quietly(channel, caplog):
    c = CANopenClient(channel=channel, node_id=1, interface="virtual")
    assert await c.connect()
    handler = c._on_frame
    await c.disconnect()
    caplog.set_level(logging.DEBUG)
    t = threading.Thread(target=handler, args=(0x705, bytearray(b"\x05"), 0.0))
    t.start()
    t.join()
    await asyncio.sleep(0.05)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_black_identity_object(client, channel):
    net = canopen.Network()
    net.connect(interface="virtual", channel=channel)
    try:
        node = net.add_node(1, canopen.ObjectDictionary())
        product = await asyncio.to_thread(node.sdo.upload, 0x1018, 2)
        serial = await asyncio.to_thread(node.sdo.upload, 0x1018, 4)
    finally:
        net.disconnect()
    assert struct.unpack("<I", product)[0] == 0x424C4B31
    assert struct.unpack("<I", serial)[0] == 0xB1AC0001


async def test_sdo_upload_from_fake_module(client, channel):
    fake = FakeEdgeInput4(channel, serial=0xA83C6B64, node_id=3).start()
    try:
        assert await client.sdo_upload(3, 0x1018, 4) == (0xA83C6B64).to_bytes(4, "little")
        assert await client.sdo_upload(3, 0x100A, 0) == b"0.1"
        with pytest.raises(TimeoutError):
            await client.sdo_upload(9, 0x1018, 2, timeout=0.2)
        with pytest.raises(canopen.SdoAbortedError):
            await client.sdo_upload(3, 0x1018, 9)
    finally:
        fake.stop()


async def test_sdo_download_to_fake_module(client, channel):
    fake = FakeEdgeInput4(channel, serial=1, node_id=3).start()
    try:
        await client.sdo_download(3, 0x2100, 3, b"\x00")
        await client.sdo_download(3, 0x1010, 1, b"save")
        assert fake.event_masks == [0xFF, 0xFF, 0x00, 0xFF]
        assert fake.saved_masks == [0xFF, 0xFF, 0x00, 0xFF]
        with pytest.raises(canopen.SdoAbortedError):
            await client.sdo_download(3, 0x1018, 1, b"\x01\x00\x00\x00")
        with pytest.raises(TimeoutError):
            await client.sdo_download(9, 0x2100, 1, b"\x00", timeout=0.2)
    finally:
        fake.stop()


async def test_cancelling_socketcan_open_closes_late_socket(monkeypatch):
    from unittest.mock import Mock

    loop = asyncio.get_running_loop()
    started, closed = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    bus = Mock()
    bus.shutdown.side_effect = closed.set
    worker = []

    def open_bus(**kwargs):
        worker.append((kwargs["interface"], threading.current_thread()))
        loop.call_soon_threadsafe(started.set)
        release.wait(timeout=2)
        return bus

    monkeypatch.setattr(can, "Bus", open_bus)
    client = CANopenClient(interface="socketcan")
    task = asyncio.create_task(client.connect())
    try:
        await asyncio.wait_for(started.wait(), 1)
        assert worker[0][0] == "socketcan"
        assert worker[0][1] is not threading.current_thread()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
    await asyncio.wait_for(closed.wait(), 1)
    bus.shutdown.assert_called_once_with()
    assert not client.is_connected


async def test_prepared_socket_is_reused_and_receives_heartbeat(monkeypatch, channel, other):
    make_bus = can.Bus
    opened = []

    def open_bus(**kwargs):
        opened.append(kwargs["channel"])
        return make_bus(interface="virtual", channel=kwargs["channel"])

    monkeypatch.setattr(can, "Bus", open_bus)
    client = CANopenClient(channel=channel, interface="socketcan")
    try:
        assert await client.connect()
        assert opened == [channel]
        task = asyncio.create_task(_collect(client.add_heartbeat_callback))
        await asyncio.sleep(0)
        _send(other, 0x705, b"\x05")
        assert await task == [(5, "OPERATIONAL", True)]
    finally:
        await client.disconnect()

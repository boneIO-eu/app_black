"""The master gives Edge Input 4 modules node-ids: in the background and on request."""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import MagicMock

import pytest

from boneio.core.manager.canopen import CANopenManager
from boneio.hardware.can.node import NodeKind
from tests.mocks.edge_input4 import FakeEdgeInput4


@pytest.fixture(autouse=True)
def _virtual_bus(monkeypatch):
    monkeypatch.setattr(CANopenManager, "CLIENT_INTERFACE", "virtual")
    monkeypatch.setattr(CANopenManager, "COLLISION_LISTEN_SECONDS", 0.05)
    monkeypatch.setattr(CANopenManager, "CLASSIFY_SDO_TIMEOUT", 0.2)
    monkeypatch.setattr(CANopenManager, "LSS_RESPONSE_TIMEOUT", 0.3)
    monkeypatch.setattr(CANopenManager, "SWEEP_LISTEN_SECONDS", 0.1)
    monkeypatch.setattr(CANopenManager, "SCAN_SETTLE_SECONDS", 0.1)
    monkeypatch.setattr(CANopenManager, "LSS_INTERVAL", 3600.0)


@pytest.fixture
def channel() -> str:
    return f"test-{uuid.uuid4().hex}"


async def start(channel: str, mode: str = "master") -> CANopenManager:
    manager = MagicMock()
    manager.config_helper.network_info = {"mac": ""}
    mgr = CANopenManager(
        manager=manager,
        config={"enabled": True, "channel": channel, "node_id": 1, "mode": mode, "auto_setup": False,
                "restart_on_error": False},
    )
    assert await mgr.start()
    return mgr


@pytest.fixture
async def master(channel):
    mgr = await start(channel)
    yield mgr
    await mgr.stop()


def test_next_free_id_skips_occupied_and_starts_at_2():
    assert CANopenManager._next_free_id({1, 2, 4}) == 3
    assert CANopenManager._next_free_id(set()) == 2
    assert CANopenManager._next_free_id(set(range(1, 128))) is None


async def test_occupied_ids_include_own_scanner_and_recent_nodes(master):
    master._on_heartbeat(9, "OPERATIONAL")
    master._client.network.scanner.nodes.append(20)
    assert {1, 9, 20} <= master._occupied_ids()


async def test_assign_skips_node_ids_in_use(master, channel):
    other = FakeEdgeInput4(channel, serial=0x99, node_id=2).start()
    fake = FakeEdgeInput4(channel, serial=0x11).start()
    try:
        other.send_heartbeat()
        await asyncio.sleep(0.1)
        events = await master.assign_waiting_modules()
        assert events[0]["event"] == "assigned"
        assert events[0]["serial"] == "00000011"
        assert events[0]["node_id"] == 3
        assert list(master.lss_history)[-1] == events[0]
    finally:
        fake.stop()
        other.stop()


async def test_no_free_id_recorded(master, channel, monkeypatch):
    monkeypatch.setattr(CANopenManager, "_next_free_id", staticmethod(lambda occupied: None))
    fake = FakeEdgeInput4(channel, serial=0x1).start()
    try:
        events = await master.assign_waiting_modules()
        assert [e["event"] for e in events] == ["no_free_id"]
        assert fake.node_id == 0xFF
    finally:
        fake.stop()


async def test_history_capped_at_20(master):
    for i in range(25):
        master._record("assigned", serial=f"{i:08x}", node_id=2)
    assert len(master.lss_history) == 20
    assert master.lss_history[0]["serial"] == f"{5:08x}"


async def test_foreign_waiting_recorded_once(master, channel):
    fake = FakeEdgeInput4(channel, serial=0x1, vendor=0x597).start()
    try:
        await master.assign_waiting_modules()
        await master.assign_waiting_modules()
        assert [e["event"] for e in master.lss_history] == ["foreign_waiting"]
        assert fake.node_id == 0xFF
    finally:
        fake.stop()


async def test_scan_bus_concurrent_raises(master):
    first = asyncio.create_task(master.scan_bus())
    await asyncio.sleep(0)
    with pytest.raises(RuntimeError, match="scan in progress"):
        await master.scan_bus()
    result = await first
    assert set(result) == {"nodes", "history"}


async def test_lss_loop_not_started_on_slave(channel):
    slave = await start(channel, mode="slave")
    fake = FakeEdgeInput4(channel, serial=0x1).start()
    try:
        assert slave._lss_task is None
        await asyncio.sleep(0.2)
        assert fake.node_id == 0xFF
    finally:
        fake.stop()
        await slave.stop()


async def test_end_to_end_module_gets_id_and_is_classified(master, channel):
    fake = FakeEdgeInput4(channel, serial=0x10).start()
    try:
        await master.assign_waiting_modules()
        async with asyncio.timeout(1):
            while fake.node_id != 2:
                await asyncio.sleep(0.01)
        fake.send_boot_up()  # what the firmware does after its listening window
        async with asyncio.timeout(2):
            while not (2 in master.nodes and master.nodes[2].kind is NodeKind.EDGE_INPUT4):
                await asyncio.sleep(0.01)
    finally:
        fake.stop()


async def test_background_loop_assigns(channel, monkeypatch):
    monkeypatch.setattr(CANopenManager, "LSS_INTERVAL", 0.1)
    fake = FakeEdgeInput4(channel, serial=0x42).start()
    mgr = await start(channel)
    try:
        async with asyncio.timeout(5):
            while fake.node_id == 0xFF:
                await asyncio.sleep(0.05)
        assert fake.node_id == 2
    finally:
        await mgr.stop()
        fake.stop()

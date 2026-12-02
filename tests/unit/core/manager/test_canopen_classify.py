"""The master tells Blacks, Edge Input 4 modules and other nodes apart.

Runs the real manager and client on a python-can virtual bus. Module TPDO1
(input states) and Black TPDO1 (output state) share a COB-ID, and every
heartbeat used to become a controllable remote Black - so nothing a node sends
is interpreted until 0x1018 says what the node is.
"""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import MagicMock

import can
import pytest

from boneio.core.manager.canopen import CANopenManager
from boneio.hardware.can.client import CANopenClient
from boneio.hardware.can.node import NodeKind, OutputStateMessage
from tests.mocks.edge_input4 import FakeEdgeInput4

try:
    import canopen
except ImportError:
    import canopen_asyncio as canopen  # type: ignore[no-redef]


@pytest.fixture(autouse=True)
def _virtual_bus(monkeypatch):
    monkeypatch.setattr(CANopenManager, "CLIENT_INTERFACE", "virtual")
    monkeypatch.setattr(CANopenManager, "SWEEP_LISTEN_SECONDS", 0.05)
    monkeypatch.setattr(CANopenManager, "LSS_RESPONSE_TIMEOUT", 0.05)
    monkeypatch.setattr(CANopenManager, "COLLISION_LISTEN_SECONDS", 0.1)
    monkeypatch.setattr(CANopenManager, "CLASSIFY_SDO_TIMEOUT", 0.2)


@pytest.fixture
def channel() -> str:
    return f"test-{uuid.uuid4().hex}"


@pytest.fixture
async def master(channel):
    mgr = await start_manager(channel)
    yield mgr
    await mgr.stop()


async def start_manager(channel: str, mode: str = "master", node_id: int = 1) -> CANopenManager:
    manager = MagicMock()
    manager.config_helper.network_info = {"mac": "aa:bb:cc:00:00:01"}
    mgr = CANopenManager(
        manager=manager,
        config={"enabled": True, "channel": channel, "node_id": node_id, "mode": mode, "auto_setup": False,
                "restart_on_error": False},
    )
    assert await mgr.start()
    return mgr


async def wait_for(predicate, timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


class SdoCounter:
    """Counts identity (0x1018) SDO reads on the bus, as another node would see them."""

    def __init__(self, channel: str) -> None:
        self.bus = can.Bus(interface="virtual", channel=channel)
        self.requests: list[int] = []
        self.notifier = can.Notifier(self.bus, [self._on], timeout=0.05)

    def _on(self, msg: can.Message) -> None:
        if 0x601 <= msg.arbitration_id <= 0x67F and bytes(msg.data[1:3]) == b"\x18\x10":
            self.requests.append(msg.arbitration_id - 0x600)

    def close(self) -> None:
        self.notifier.stop()
        self.bus.shutdown()


async def test_module_classified_with_identity_and_states(master, channel):
    fake = FakeEdgeInput4(channel, serial=0xA83C6B64, node_id=3).start()
    fake.set_input(2, 1)
    try:
        fake.send_heartbeat()
        await wait_for(lambda: 3 in master.nodes and master.nodes[3].kind is NodeKind.EDGE_INPUT4)
        node = master.nodes[3]
        assert node.serial == "a83c6b64"
        assert node.vendor == 0
        assert node.fw_version == "0.1"
        assert node.heartbeat_ms == 1000
        assert node.input_states == [0, 1, 0, 0]
        master._manager.remote_devices.add_device.assert_not_called()
    finally:
        fake.stop()


async def test_black_classified_by_blk1(master, channel):
    other = CANopenClient(channel=channel, node_id=7, interface="virtual")
    assert await other.connect()
    try:
        await other.send_heartbeat()
        await wait_for(lambda: 7 in master.nodes and master.nodes[7].kind is NodeKind.BLACK)
        device = master._manager.remote_devices.add_device.call_args[0][0]
        assert device.id == "can_7"
    finally:
        await other.disconnect()


async def test_node_without_1018_is_foreign(master, channel):
    net = canopen.Network()
    net.connect(interface="virtual", channel=channel)
    net.add_node(canopen.LocalNode(9, canopen.ObjectDictionary()))
    try:
        net.send_message(0x709, b"\x05")
        await wait_for(lambda: 9 in master.nodes and master.nodes[9].kind is NodeKind.FOREIGN)
        master._manager.remote_devices.add_device.assert_not_called()
    finally:
        net.disconnect()


async def test_other_product_is_foreign(master, channel):
    fake = FakeEdgeInput4(channel, serial=1, node_id=4, product=0x12345678).start()
    try:
        fake.send_heartbeat()
        await wait_for(lambda: 4 in master.nodes and master.nodes[4].kind is NodeKind.FOREIGN)
    finally:
        fake.stop()


async def test_vendor_other_than_known_is_foreign(master, channel):
    fake = FakeEdgeInput4(channel, serial=1, node_id=4, vendor=0x597).start()
    try:
        fake.send_heartbeat()
        await wait_for(lambda: 4 in master.nodes and master.nodes[4].kind is NodeKind.FOREIGN)
    finally:
        fake.stop()


async def test_silent_sdo_is_unknown_then_retried_with_backoff(master, channel):
    fake = FakeEdgeInput4(channel, serial=1, node_id=6, sdo=False).start()
    counter = SdoCounter(channel)
    try:
        fake.send_heartbeat()
        await wait_for(lambda: counter.requests.count(6) >= 1)
        await asyncio.sleep(0.5)  # the attempt times out
        assert master.nodes[6].kind is NodeKind.UNKNOWN
        asked = counter.requests.count(6)
        fake.send_heartbeat()
        await asyncio.sleep(0.3)
        assert counter.requests.count(6) == asked  # backoff: not again before 2 s
    finally:
        counter.close()
        fake.stop()


async def test_module_tpdo1_not_parsed_as_output_state(master, channel):
    received = []
    master.add_output_state_callback(lambda *a: received.append(a))
    fake = FakeEdgeInput4(channel, serial=2, node_id=3).start()
    try:
        fake.send_heartbeat()
        await wait_for(lambda: 3 in master.nodes and master.nodes[3].kind is NodeKind.EDGE_INPUT4)
        fake.send_state([1, 0, 0, 0])
        await asyncio.sleep(0.1)
        assert received == []
    finally:
        fake.stop()


async def test_unclassified_node_tpdo1_is_ignored(master):
    master._on_heartbeat(8, "OPERATIONAL")
    received = []
    master.add_output_state_callback(lambda *a: received.append(a))
    master._on_pdo(0x188, OutputStateMessage(output_index=0, state=1).to_bytes())
    assert received == []


async def test_boot_up_triggers_reclassification(master, channel):
    fake = FakeEdgeInput4(channel, serial=2, node_id=3).start()
    counter = SdoCounter(channel)
    try:
        fake.send_heartbeat()
        await wait_for(lambda: 3 in master.nodes and master.nodes[3].kind is NodeKind.EDGE_INPUT4)
        asked = counter.requests.count(3)
        fake.send_boot_up()
        await wait_for(lambda: counter.requests.count(3) > asked)
        await wait_for(lambda: master.nodes[3].kind is NodeKind.EDGE_INPUT4)
    finally:
        counter.close()
        fake.stop()


async def test_module_identified_callback(master, channel):
    seen = []
    master.on_module_identified.append(seen.append)
    fake = FakeEdgeInput4(channel, serial=0xA83C6B64, node_id=3).start()
    try:
        fake.send_heartbeat()
        await wait_for(lambda: len(seen) == 1)
        assert seen[0].node_id == 3
    finally:
        fake.stop()


async def test_slave_does_not_classify(channel):
    slave = await start_manager(channel, mode="slave", node_id=11)
    fake = FakeEdgeInput4(channel, serial=2, node_id=3).start()
    counter = SdoCounter(channel)
    try:
        fake.send_heartbeat()
        await wait_for(lambda: 3 in slave.nodes)
        await asyncio.sleep(0.3)
        assert counter.requests == []
        assert slave.nodes[3].kind is NodeKind.UNKNOWN
    finally:
        counter.close()
        fake.stop()
        await slave.stop()

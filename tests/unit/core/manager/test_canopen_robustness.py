"""What a real bus and a real house do to the CAN master.

Each test reproduces one way it went wrong: a state frame that names all four
inputs, a Black's output frame read as a module's inputs, a reload that
forgets other Blacks, a module that sends no heartbeat, a module left
selected by LSS, a module that is gone while the controller was off, a stop
in the middle of a SDO read, the clock jumping, a frame received twice, and
LSS answers nobody reads.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import uuid
from unittest.mock import MagicMock

import pytest

from boneio.components.input.remote.can import CANInput
from boneio.core.manager import canopen as canopen_module
from boneio.core.manager.canopen import CANopenManager
from boneio.core.remote.can import EdgeInput4Device
from boneio.hardware.can.client import CANopenClient
from boneio.hardware.can.lss import LssScanner
from boneio.hardware.can.node import EDGE_INPUT4_PRODUCT, NodeKind, OutputStateMessage
from tests.mocks.edge_input4 import FakeEdgeInput4

SERIAL = 0xA83C6B64


@pytest.fixture(autouse=True)
def _virtual_bus(monkeypatch):
    monkeypatch.setattr(CANopenManager, "CLIENT_INTERFACE", "virtual")
    monkeypatch.setattr(CANopenManager, "COLLISION_LISTEN_SECONDS", 0.05)
    monkeypatch.setattr(CANopenManager, "CLASSIFY_SDO_TIMEOUT", 0.2)
    monkeypatch.setattr(CANopenManager, "SWEEP_LISTEN_SECONDS", 0.1)
    monkeypatch.setattr(CANopenManager, "LSS_RESPONSE_TIMEOUT", 0.05)
    monkeypatch.setattr(CANopenManager, "LSS_INTERVAL", 3600.0)


@pytest.fixture
def channel() -> str:
    return f"test-{uuid.uuid4().hex}"


async def wait_for(predicate, timeout: float = 3.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


class Rig:
    """Master with one configured module whose inputs 1-4 are binary sensors."""

    def __init__(self, channel: str) -> None:
        self.device = EdgeInput4Device(id="ein4_hall", name="Hall", serial=SERIAL)
        self.events: list = []
        bus = MagicMock()
        bus.trigger_event.side_effect = self.events.append
        for n in "1234":
            inp = CANInput(device_id="ein4_hall", sensor_id=n, id=f"hall_{n}", name=f"Hall {n}", event_bus=bus,
                           actions={}, mode="binary_sensor")
            self.device.register_input_callback(n, inp.on_state, inp.on_event, mode="binary_sensor")
        self.manager = MagicMock()
        self.manager.config_helper.network_info = {"mac": ""}
        self.manager.config_helper.topic_prefix = "boneio"
        self.manager.remote_devices.get_all_devices.return_value = {"ein4_hall": self.device}
        self.mgr = CANopenManager(manager=self.manager, config={
            "enabled": True, "channel": channel, "node_id": 1, "mode": "master", "auto_setup": False,
            "restart_on_error": False})

    def actions(self) -> list:
        return [(e.entity_id, e.click_type) for e in self.events if not e.publish_only]


@pytest.fixture
async def rig(channel):
    r = Rig(channel)
    assert await r.mgr.start()
    yield r
    await r.mgr.stop()


# C1 ------------------------------------------------------------------------


async def test_unchanged_input_runs_no_actions_when_another_changes(rig, channel):
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=3).start()
    fake.event_masks = [0, 0, 0, 0]
    fake.set_input(3, 1)  # active when Black starts
    try:
        fake.send_heartbeat()
        await wait_for(lambda: rig.device.node_id == 3 and rig.events)
        fake.send_state([1, 0, 1, 0])  # only input 1 changed
        await wait_for(lambda: rig.actions())
        await asyncio.sleep(0.1)
        assert rig.actions() == [("hall_1", "pressed")]
    finally:
        fake.stop()


async def test_state_after_module_restart_runs_no_actions_for_unchanged_inputs(rig, channel):
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=3).start()
    fake.event_masks = [0, 0, 0, 0]
    fake.set_input(2, 1)
    try:
        fake.send_heartbeat()
        await wait_for(lambda: rig.device.node_id == 3 and rig.events)
        fake.send_boot_up()
        fake.send_state()  # the module sends TPDO1 right after start
        await asyncio.sleep(0.3)
        assert rig.actions() == []
    finally:
        fake.stop()


# I1 ------------------------------------------------------------------------


async def test_black_output_frame_is_not_read_as_module_inputs(rig, channel):
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=3).start()
    fake.event_masks = [0, 0, 0, 0]
    try:
        fake.send_heartbeat()
        await wait_for(lambda: rig.device.node_id == 3 and rig.events)
        # A slave Black started on node 3 and sends its output state (8 bytes).
        fake._send(0x183, OutputStateMessage(output_index=1, state=1).to_bytes())
        await asyncio.sleep(0.2)
        assert rig.actions() == []
    finally:
        fake.stop()


async def test_module_frame_is_not_read_as_black_output(rig, channel):
    received = []
    rig.mgr.add_output_state_callback(lambda *a: received.append(a))
    rig.mgr._on_heartbeat(5, "OPERATIONAL")
    rig.mgr.nodes[5].kind = NodeKind.BLACK
    rig.mgr._on_pdo(0x185, bytes([1, 0, 0, 0]))  # a module's 4-byte state on a former Black's id
    assert received == []


async def test_black_announces_boot_up(channel):
    seen = []
    other = CANopenClient(channel=channel, node_id=9, interface="virtual")
    assert await other.connect()
    other.add_heartbeat_callback(lambda n, s: seen.append((n, s)))
    r = Rig(channel)
    try:
        assert await r.mgr.start()
        await wait_for(lambda: (1, "BOOT-UP") in seen)
    finally:
        await r.mgr.stop()
        await other.disconnect()


# I2 ------------------------------------------------------------------------


async def test_blacks_come_back_after_a_remote_devices_reload(rig):
    devices: dict = {}
    rd = rig.manager.remote_devices
    rd.add_device.side_effect = lambda d: devices.__setitem__(d.id, d)
    rd.get_device.side_effect = devices.get
    rig.mgr._on_heartbeat(7, "OPERATIONAL")
    rig.mgr._set_kind(rig.mgr.nodes[7], NodeKind.BLACK)
    assert "can_7" in devices
    devices.clear()  # what a reload of remote_devices does
    rig.mgr._on_heartbeat(7, "OPERATIONAL")
    assert "can_7" in devices


# I3 ------------------------------------------------------------------------


async def test_module_without_heartbeat_is_found_by_the_sweep(channel):
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=4).start()
    fake.heartbeat_ms = 0
    r = Rig(channel)
    try:
        assert await r.mgr.start()
        await wait_for(lambda: 4 in r.mgr.nodes and r.mgr.nodes[4].kind is NodeKind.EDGE_INPUT4)
        assert r.device.node_id == 4
    finally:
        await r.mgr.stop()
        fake.stop()


# I4 ------------------------------------------------------------------------


async def test_a_module_left_selected_is_found_again(channel):
    client = CANopenClient(channel=channel, node_id=1, interface="virtual")
    assert await client.connect()
    scanner = LssScanner(client.network, response_timeout=0.1)
    fake = FakeEdgeInput4(channel, serial=0x5).start()
    fake.lss_configuration = True  # an earlier scan selected it, its last answer was lost
    try:
        found = await asyncio.to_thread(scanner.scan_known, 0, EDGE_INPUT4_PRODUCT)
        assert found is not None and found[3] == 0x5
    finally:
        scanner.close()
        fake.stop()
        await client.disconnect()


# I5 ------------------------------------------------------------------------


async def test_configured_module_not_on_the_bus_is_published_offline(rig, monkeypatch):
    monkeypatch.setattr(CANopenManager, "MODULE_GRACE_SECONDS", 0.0)
    rig.mgr._check_module_availability(rig.mgr._now() + 1)
    published = [(c.kwargs["topic"], c.kwargs["payload"]) for c in rig.manager.message_bus.send_message.call_args_list]
    assert ("boneio/can/a83c6b64/state", "offline") in published


async def test_not_published_offline_during_the_start_grace(rig):
    rig.mgr._check_module_availability(rig.mgr._now())
    assert rig.manager.message_bus.send_message.call_args_list == []


# I6 ------------------------------------------------------------------------


async def test_stop_during_recognition_leaves_no_errors(channel, caplog):
    caplog.set_level(logging.ERROR)
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=3, sdo=False).start()
    r = Rig(channel)
    try:
        assert await r.mgr.start()
        fake.send_heartbeat()
        await asyncio.sleep(0.05)  # recognition waiting for an answer
        await r.mgr.stop()
        await asyncio.sleep(0.3)
        gc.collect()
        await asyncio.sleep(0)
        assert [rec.getMessage() for rec in caplog.records if rec.levelno >= logging.ERROR] == []
    finally:
        fake.stop()


# M1 (graded important: a BeagleBone has no RTC) ----------------------------


async def test_clock_jump_does_not_flap_availability(rig, channel, monkeypatch):
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=3).start()
    try:
        fake.send_heartbeat()
        await wait_for(lambda: rig.device.is_online)
        real = canopen_module.time.time
        monkeypatch.setattr(canopen_module.time, "time", lambda: real() + 3 * 365 * 86400)  # NTP after boot
        rig.mgr._check_module_availability(rig.mgr._now())
        assert rig.device.is_online
    finally:
        fake.stop()


# M2 (graded important: a toggle run twice undoes itself) -------------------


async def test_frame_received_twice_runs_once(channel):
    device = EdgeInput4Device(id="ein4_hall", name="Hall", serial=SERIAL)
    events: list = []
    bus = MagicMock()
    bus.trigger_event.side_effect = events.append
    inp = CANInput(device_id="ein4_hall", sensor_id="1", id="hall_1", name="Hall 1", event_bus=bus, actions={},
                   mode="event")
    device.register_input_callback("1", inp.on_state, inp.on_event)
    manager = MagicMock()
    manager.remote_devices.get_all_devices.return_value = {"ein4_hall": device}
    mgr = CANopenManager(manager=manager, config={"enabled": True, "node_id": 1, "mode": "master"})
    mgr._on_heartbeat(3, "OPERATIONAL")
    node = mgr.nodes[3]
    node.kind, node.serial = NodeKind.EDGE_INPUT4, "a83c6b64"
    mgr._on_pdo(0x283, bytes([1, 3, 7]))
    mgr._on_pdo(0x283, bytes([1, 3, 7]))  # the same frame again
    await asyncio.sleep(0.05)
    assert [e.click_type for e in events] == ["single"]
    assert node.lost_events == 0


# M3 (graded important: a slow leak on a controller that runs for months) ---


async def test_lss_answers_do_not_pile_up(channel):
    client = CANopenClient(channel=channel, node_id=1, interface="virtual")
    assert await client.connect()
    scanner = LssScanner(client.network, response_timeout=0.05)
    fake = FakeEdgeInput4(channel, serial=0x1, vendor=0x597).start()  # someone else's, always waiting
    try:
        for _ in range(3):
            await asyncio.to_thread(scanner.anyone_waiting)
        assert client.network.lss.responses.qsize() == 0
    finally:
        scanner.close()
        fake.stop()
        await client.disconnect()


def test_silent_node_is_warned_once_and_offline(caplog):
    """A node gone from the bus logged a warning every second for good, and stayed online."""
    caplog.set_level(logging.WARNING)
    mgr = CANopenManager(manager=None, config={"enabled": True, "node_id": 1, "mode": "master"})
    node = mgr._ensure_node(2)
    node.update_heartbeat(1000.0, canopen_module.NMTState.OPERATIONAL)
    node.last_seen = 100.0
    for second in range(106, 130):
        mgr._check_node_timeouts(float(second))
    assert caplog.text.count("Node 2 timed out") == 1
    assert not node.is_online
    assert mgr.nodes_view()[0]["online"] is False
    node.update_heartbeat(1030.0, canopen_module.NMTState.OPERATIONAL)  # back
    node.last_seen = 130.0
    assert node.is_online
    mgr._check_node_timeouts(140.0)
    assert caplog.text.count("Node 2 timed out") == 2


def test_a_silent_black_is_warned_about_once(caplog):
    """A Black gone from the bus was logged twice: timed out, and went silent."""
    caplog.set_level(logging.WARNING)
    manager = MagicMock()
    manager.remote_devices.get_all_devices.return_value = {}
    mgr = CANopenManager(manager=manager, config={"enabled": True, "node_id": 1, "mode": "master"})
    node = mgr._ensure_node(2)
    node.update_heartbeat(1000.0, canopen_module.NMTState.OPERATIONAL)
    node.kind, node.serial, node.heartbeat_ms = NodeKind.BLACK, "cc123456", 1000
    node.reported_online = True
    node.last_seen = 100.0
    for second in range(106, 130):
        mgr._check_node_timeouts(float(second))
        mgr._check_module_availability(float(second))
    assert caplog.text.count("went silent") == 1
    assert "timed out" not in caplog.text
    assert not node.is_online


def test_node_without_heartbeat_does_not_time_out(caplog):
    """A node found by the SDO sweep sends no heartbeat; it has none to stop."""
    caplog.set_level(logging.WARNING)
    mgr = CANopenManager(manager=None, config={"enabled": True, "node_id": 1, "mode": "master"})
    node = mgr._ensure_node(5)
    node.last_seen = 100.0
    mgr._check_node_timeouts(200.0)
    assert not node.timed_out
    assert "timed out" not in caplog.text


async def test_sweep_leaves_no_answer_in_a_nodes_sdo_queue(rig, channel, caplog):
    """The module answers the sweep; that answer greeted its next SDO with a warning."""
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=3).start()
    # Already in the rig's modes: the master writes none, so no write of its
    # (under the bus lock) answers the read below, which goes around that lock.
    fake.event_masks = [0, 0, 0, 0]
    try:
        fake.send_heartbeat()
        await wait_for(lambda: rig.device.node_id == 3)
        caplog.clear()
        caplog.set_level(logging.WARNING)
        await rig.mgr.sweep_sdo()
        assert await rig.mgr._client.sdo_upload(3, 0x1018, 4) == SERIAL.to_bytes(4, "little")
        assert "unexpected messages" not in caplog.text
    finally:
        fake.stop()


# The interface went down under the receive thread ----------------------------


def kill_receiving(mgr: CANopenManager) -> None:
    """What ENETDOWN does: python-can's receive thread ends and keeps the error."""
    notifier = mgr._client.network.notifier
    notifier.stop()
    notifier.exception = OSError(100, "Network is down")


async def test_a_controller_hears_the_bus_again_once_the_interface_is_back(rig, channel, monkeypatch):
    from boneio.hardware.can import interface

    kill_receiving(rig.mgr)
    assert not rig.mgr._client.receiving
    fake = FakeEdgeInput4(channel, serial=SERIAL, node_id=3).start()
    fake.event_masks = [0, 0, 0, 0]
    try:
        monkeypatch.setattr(interface, "interface_is_up", lambda channel: False)
        await rig.mgr._keep_receiving(0.0)
        assert not rig.mgr._client.receiving  # still down: nothing to open yet

        monkeypatch.setattr(interface, "interface_is_up", lambda channel: True)
        await rig.mgr._keep_receiving(rig.mgr.RECEIVE_RETRY_SECONDS)
        assert rig.mgr._client.receiving
        fake.send_heartbeat()
        await wait_for(lambda: rig.device.node_id == 3)
    finally:
        fake.stop()


async def test_an_interface_left_down_is_brought_up_with_auto_setup(rig, monkeypatch):
    from boneio.hardware.can import interface

    brought_up = []

    async def setup(channel, bitrate):
        brought_up.append(channel)
        return True

    monkeypatch.setattr(interface, "interface_is_up", lambda channel: False)
    monkeypatch.setattr(interface, "setup_can_interface", setup)
    kill_receiving(rig.mgr)
    rig.mgr._auto_setup = False
    await rig.mgr._keep_receiving(0.0)
    assert brought_up == [] and not rig.mgr._client.receiving
    rig.mgr._auto_setup = True
    await rig.mgr._keep_receiving(rig.mgr.RECEIVE_RETRY_SECONDS)
    assert brought_up == [rig.mgr._channel] and rig.mgr._client.receiving


async def test_bus_state_is_asked_of_ip_only_once_carrier_is_gone(rig, monkeypatch):
    from boneio.hardware.can import interface

    carrier = {"up": True}
    asked, restarted = [], []

    async def state(channel):
        asked.append(channel)
        return "BUS-OFF"

    async def restart(channel, bitrate):
        restarted.append(channel)
        return True

    monkeypatch.setattr(interface, "carrier_is_up", lambda channel: carrier["up"])
    monkeypatch.setattr(interface, "get_can_state", state)
    monkeypatch.setattr(interface, "restart_can_interface", restart)
    rig.mgr._restart_on_error = True

    async def one_round() -> None:
        task = asyncio.create_task(rig.mgr._monitor_loop())
        await asyncio.sleep(0.1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    await one_round()
    assert asked == [] and restarted == []
    carrier["up"] = False
    await one_round()
    assert asked == [rig.mgr._channel] and restarted == [rig.mgr._channel]


async def test_heartbeat_bridges_a_busy_loop_but_does_not_hide_a_hang(monkeypatch, caplog):
    import threading
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    interval = 0.06
    monkeypatch.setattr(canopen_module, "HEARTBEAT_INTERVAL", interval)
    manager = CANopenManager()
    sent = threading.Event()
    calls = []

    def transmit(state):
        calls.append(state)
        sent.set()

    manager._client = SimpleNamespace(
        receiving=True, send_heartbeat=AsyncMock(), send_heartbeat_now=transmit
    )
    manager._running = True
    manager._heartbeat_task = asyncio.create_task(manager._heartbeat_loop())
    try:
        await asyncio.sleep(0)
        # Block this loop deliberately. A healthy CAN adapter can still send,
        # but after two ticks the sender must wait for the loop to run again.
        assert sent.wait(0.5)
        threading.Event().wait(interval * 3)
        assert 1 <= len(calls) <= 2
        sent.clear()
        assert not sent.wait(interval * 2)
        assert caplog.text.count("HB timing loop-stalled") == 1
        assert "loop_age=" in caplog.text and "receiving=True" in caplog.text
        await wait_for(sent.is_set)
    finally:
        await manager._stop_heartbeat()
    sent.clear()
    await asyncio.sleep(interval * 2)
    assert not sent.is_set()


async def test_heartbeat_uses_loop_if_worker_cannot_start(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    def unavailable(**kwargs):
        return SimpleNamespace(start=MagicMock(side_effect=RuntimeError("no threads")))

    monkeypatch.setattr(canopen_module, "threading", SimpleNamespace(Thread=unavailable, Event=MagicMock, get_ident=lambda: 1))
    monkeypatch.setattr(canopen_module, "HEARTBEAT_INTERVAL", 0.01)
    manager = CANopenManager()
    send = AsyncMock()
    manager._client = SimpleNamespace(send_heartbeat=send)
    manager._running = True
    manager._heartbeat_task = asyncio.create_task(manager._heartbeat_loop())
    try:
        await wait_for(lambda: send.await_count >= 2)
    finally:
        await manager._stop_heartbeat()


async def test_slow_carrier_read_does_not_block_controller_loop(rig, monkeypatch):
    import threading

    from boneio.hardware.can import interface

    loop = asyncio.get_running_loop()
    reading = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()

    def carrier(channel):
        loop.call_soon_threadsafe(reading.set)
        release.wait(timeout=2)
        finished.set()
        return True

    monkeypatch.setattr(interface, "carrier_is_up", carrier)
    rig.mgr._restart_on_error = True
    task = asyncio.create_task(rig.mgr._monitor_loop())
    try:
        await asyncio.wait_for(reading.wait(), 1)
        assert not finished.is_set()
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

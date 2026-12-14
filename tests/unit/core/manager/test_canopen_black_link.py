"""Black to Black over CAN: a slave runs output commands only from its master.

CAN has no authentication; anything on the bus can send RPDO 0x200+id with
any sender byte. ``master_node_id`` keeps a slave from acting on a mistaken
sender (a second master, a misconfigured node), not from an attack - see
docs/CAN.md. Without it a slave runs no commands at all: closed by default.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import can
import pytest
from pydantic import ValidationError

from boneio.core.config.models.sensors import Can
from boneio.core.manager import canopen as canopen_module
from boneio.core.manager.canopen import CANopenManager
from boneio.hardware.can.node import NodeKind, OutputStateMessage


def make_slave(master_node_id: int | None = None, node_id: int = 11) -> CANopenManager:
    config = {"enabled": True, "channel": "vcan0", "node_id": node_id, "mode": "slave"}
    if master_node_id is not None:
        config["master_node_id"] = master_node_id
    mgr = CANopenManager(manager=MagicMock(), config=config)
    mgr._execute_local_output_command = AsyncMock()
    return mgr


def rpdo(output: int, state: int, sender: int) -> bytes:
    return bytes([output, state, 0, sender, 0, 0, 0, 0])


async def settle() -> None:
    await asyncio.sleep(0)
    await asyncio.sleep(0)


async def test_rpdo_ignored_without_master_node_id(caplog):
    caplog.set_level(logging.WARNING)
    mgr = make_slave()
    mgr._on_pdo(0x20B, rpdo(0, 1, sender=10))
    mgr._on_pdo(0x20B, rpdo(1, 1, sender=10))
    await settle()
    mgr._execute_local_output_command.assert_not_called()
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1  # at most one a minute
    assert "master_node_id: 10" in warnings[0]


async def test_rpdo_warning_repeats_after_a_minute(caplog, monkeypatch):
    caplog.set_level(logging.WARNING)
    now = [1000.0]
    monkeypatch.setattr(canopen_module.time, "monotonic", lambda: now[0])
    mgr = make_slave()
    mgr._on_pdo(0x20B, rpdo(0, 1, sender=10))
    now[0] += 61
    mgr._on_pdo(0x20B, rpdo(0, 1, sender=10))
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 2


async def test_rpdo_from_master_runs():
    mgr = make_slave(master_node_id=10)
    mgr._on_pdo(0x20B, rpdo(2, 1, sender=10))
    await settle()
    mgr._execute_local_output_command.assert_awaited_once_with(2, 1, 0)


async def test_rpdo_from_other_sender_refused(caplog):
    caplog.set_level(logging.WARNING)
    mgr = make_slave(master_node_id=10)
    mgr._on_pdo(0x20B, rpdo(2, 1, sender=12))
    await settle()
    mgr._execute_local_output_command.assert_not_called()
    assert "12" in caplog.text


def _control_off(mgr: CANopenManager) -> None:
    mgr._manager.config_helper.cached_section.return_value = {"boneio_black": {"control": False}}


async def test_the_master_is_refused_while_the_table_turns_control_off(caplog):
    caplog.set_level(logging.WARNING)
    mgr = make_slave(master_node_id=10)
    mgr._execute_local_cover_command = AsyncMock()
    _control_off(mgr)
    mgr._on_pdo(0x20B, rpdo(2, 1, sender=10))
    mgr._on_pdo(0x30B, bytes([0, 1, 0, 10]))
    await settle()
    mgr._execute_local_output_command.assert_not_called()
    mgr._execute_local_cover_command.assert_not_called()
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "Client permissions" in warnings[0]  # at most one a minute

    mgr._manager.config_helper.cached_section.return_value = None
    mgr._on_pdo(0x20B, rpdo(2, 1, sender=10))
    await settle()
    mgr._execute_local_output_command.assert_awaited_once_with(2, 1, 0)


async def test_a_cover_command_from_the_master_runs_by_default():
    mgr = make_slave(master_node_id=10)
    mgr._execute_local_cover_command = AsyncMock()
    mgr._on_pdo(0x30B, bytes([0, 1, 0, 10]))
    await settle()
    mgr._execute_local_cover_command.assert_awaited_once()


def test_can_model_master_node_id_range():
    assert Can(enabled=True, mode="slave", master_node_id=10).master_node_id == 10
    for bad in (0, 128):
        with pytest.raises(ValidationError):
            Can(enabled=True, mode="slave", master_node_id=bad)


# ---------------------------------------------------------------- slave TPDO


@pytest.fixture
def channel() -> str:
    return f"test-{uuid.uuid4().hex}"


class Listener:
    def __init__(self, channel: str) -> None:
        self.bus = can.Bus(interface="virtual", channel=channel)
        self.frames: list[tuple[int, bytes]] = []
        self.notifier = can.Notifier(self.bus, [lambda m: self.frames.append((m.arbitration_id, bytes(m.data)))],
                                     timeout=0.05)

    def tpdo(self, node_id: int) -> list[bytes]:
        return [d for cob, d in self.frames if cob == 0x180 + node_id]

    def close(self) -> None:
        self.notifier.stop()
        self.bus.shutdown()


def slave_with_outputs(channel: str) -> CANopenManager:
    manager = MagicMock()
    manager.config_helper.network_info = {"mac": ""}
    manager.config_helper.device_type = "32x10A"
    manager.config_helper.version = "1.1"
    # Listed in the configuration in another order than on the board: the
    # CAN index is the board's (OUT_01 is 0), so commands keep their relay
    # when outputs are added or moved. "spare" is on no board terminal.
    outputs = {
        "out_b": SimpleNamespace(state="ON"),
        "out_a": SimpleNamespace(state="OFF"),
        "spare": SimpleNamespace(state="ON"),
    }
    terminals = {"out_a": "out_01", "out_b": "out_03", "spare": ""}
    manager.outputs.get_all_outputs.return_value = outputs
    manager.outputs.boneio_output.side_effect = terminals.__getitem__
    return CANopenManager(
        manager=manager,
        config={"enabled": True, "channel": channel, "node_id": 11, "mode": "slave", "auto_setup": False,
                "restart_on_error": False, "master_node_id": 10},
    )


@pytest.fixture(autouse=True)
def _virtual_bus(monkeypatch):
    monkeypatch.setattr(CANopenManager, "CLIENT_INTERFACE", "virtual")
    monkeypatch.setattr(CANopenManager, "SWEEP_LISTEN_SECONDS", 0.05)
    monkeypatch.setattr(CANopenManager, "LSS_RESPONSE_TIMEOUT", 0.05)
    monkeypatch.setattr(CANopenManager, "COLLISION_LISTEN_SECONDS", 0.05)


async def test_slave_sends_all_states_on_start(channel):
    listener = Listener(channel)
    mgr = slave_with_outputs(channel)
    try:
        assert await mgr.start()
        await asyncio.sleep(0.2)
        assert sorted(listener.tpdo(11)) == sorted([
            OutputStateMessage(output_index=0, state=0).to_bytes(),
            OutputStateMessage(output_index=2, state=1).to_bytes(),
        ])
    finally:
        await mgr.stop()
        listener.close()


async def test_slave_sends_tpdo_on_output_event(channel):
    mgr = slave_with_outputs(channel)
    try:
        assert await mgr.start()
        listener = Listener(channel)
        calls = mgr._manager.event_bus.add_event_listener.call_args_list
        call = next(c for c in calls if c.kwargs["listener_id"] == "can_output_state")
        assert call.kwargs["event_type"] == "output"
        target = call.kwargs["target"]
        result = target(SimpleNamespace(event_type="output", entity_id="out_b", state=SimpleNamespace(state="OFF")))
        if asyncio.iscoroutine(result):
            await result
        await asyncio.sleep(0.2)
        assert listener.tpdo(11) == [OutputStateMessage(output_index=2, state=0).to_bytes()]
        listener.close()
    finally:
        await mgr.stop()
    mgr._manager.event_bus.remove_event_listener.assert_any_call(listener_id="can_output_state")


async def test_slave_runs_a_command_on_the_boards_output():
    mgr = slave_with_outputs("unused")
    out_a = mgr._manager.outputs.get_all_outputs.return_value["out_a"]
    out_a.async_turn_on = AsyncMock()
    await mgr._execute_local_output_command(0, 1)
    out_a.async_turn_on.assert_awaited_once()


async def test_slave_toggles_its_output_on_a_toggle_command():
    mgr = slave_with_outputs("unused")
    out_a = mgr._manager.outputs.get_all_outputs.return_value["out_a"]
    out_a.async_toggle, out_a.async_turn_off = AsyncMock(), AsyncMock()
    await mgr._execute_local_output_command(0, 2)
    out_a.async_toggle.assert_awaited_once()
    out_a.async_turn_off.assert_not_awaited()


@pytest.mark.parametrize("output_type", ["cover", "none"])
async def test_a_cover_relay_is_not_switched_over_can(output_type):
    mgr = slave_with_outputs("unused")
    out_a = mgr._manager.outputs.get_all_outputs.return_value["out_a"]
    out_a.output_type = output_type
    out_a.async_turn_on = AsyncMock()
    await mgr._execute_local_output_command(0, 1)
    out_a.async_turn_on.assert_not_awaited()


async def test_the_toggle_code_reaches_the_slave():
    mgr = make_slave(master_node_id=10)
    mgr._on_pdo(0x200 + 11, rpdo(0, 2, 10))
    await settle()
    mgr._execute_local_output_command.assert_awaited_once_with(0, 2, 0)


def bare(channel: str, node_id: int, mode: str) -> CANopenManager:
    return CANopenManager(
        manager=None,
        config={"enabled": True, "channel": channel, "node_id": node_id, "mode": mode, "auto_setup": False,
                "restart_on_error": False},
    )


async def test_the_master_puts_toggle_on_the_wire(channel):
    mgr = bare(channel, 1, "master")
    try:
        assert await mgr.start()
        listener = Listener(channel)
        assert await mgr.send_command_to_node(target_node_id=5, output_index=3, state=2)
        await asyncio.sleep(0.2)
        assert [d[:2] for cob, d in listener.frames if cob == 0x205] == [bytes([3, 2])]
        listener.close()
    finally:
        await mgr.stop()


async def test_a_second_master_is_noticed_and_its_own_scan_is_not(channel):
    a, b, slave = bare(channel, 1, "master"), bare(channel, 2, "master"), bare(channel, 3, "slave")
    try:
        assert await a.start() and await slave.start()
        await a.assign_waiting_modules()  # its own LSS requests
        await asyncio.sleep(0.2)
        assert not a.other_master

        assert await b.start()
        await b.assign_waiting_modules()
        await asyncio.sleep(0.2)
        assert a.other_master and a.to_dict()["other_master"]
        assert [e["event"] for e in a.lss_history].count("other_master") == 1
        assert not slave.other_master  # a slave expects a master
    finally:
        for mgr in (a, b, slave):
            await mgr.stop()


async def _wait_black(master: CANopenManager, node_id: int) -> None:
    async with asyncio.timeout(5):
        while not (node_id in master.nodes and master.nodes[node_id].kind is NodeKind.BLACK):
            await asyncio.sleep(0.02)


async def test_the_master_sees_another_blacks_version_and_can_revision(channel, monkeypatch):
    from boneio.hardware.can import client as client_module
    from boneio.version import __version__

    master, same, older = bare(channel, 1, "master"), bare(channel, 3, "slave"), bare(channel, 4, "slave")
    try:
        assert await master.start() and await same.start()
        monkeypatch.setattr(client_module, "BLACK_REVISION", 1)  # a Black from before this revision
        assert await older.start()
        await _wait_black(master, 3)
        await _wait_black(master, 4)
        view = {n["node_id"]: n for n in master.nodes_view()}
        assert (view[3]["fw_version"], view[3]["revision"], view[3]["mismatch"]) == (__version__, 2, None)
        assert (view[4]["revision"], view[4]["mismatch"]) == (1, "revision")
    finally:
        for mgr in (master, same, older):
            await mgr.stop()


def test_without_a_board_the_slave_numbers_outputs_as_configured():
    mgr = slave_with_outputs("unused")
    mgr._manager.config_helper.device_type = None  # pins given by hand
    assert {i: oid for i, (oid, _) in mgr._can_outputs().items()} == {0: "out_b", 1: "out_a", 2: "spare"}


def test_a_dimmed_led_never_goes_over_can_as_off():
    led = SimpleNamespace(output_type="led", brightness=100)  # on (above 1), below 1/255 of the range
    assert CANopenManager._brightness(led) == 1
    led.brightness = 1  # off, as PWMOutput.is_active reads it
    assert CANopenManager._brightness(led) == 0

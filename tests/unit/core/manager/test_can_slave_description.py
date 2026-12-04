"""A slave Black tells the master what it has: outputs, covers, inputs.

On a python-can virtual bus, a slave and a master CANopenManager as they
run: the slave describes itself in its object dictionary, the master reads it
when it recognises the slave and again when the slave says it changed.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from boneio.const import INPUT_SENSOR
from boneio.core.manager.canopen import CANopenManager
from boneio.hardware.can.description import (
    DESCRIPTION,
    DescribedCover,
    DescribedInput,
    DescribedOutput,
    SlaveDescription,
)
from boneio.hardware.can.node import NodeKind

SLAVE_SERIAL = "cc123456"  # low 32 bits of the slave's MAC


async def wait_for(predicate, timeout: float = 3.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


@pytest.fixture
def channel() -> str:
    return f"test-{uuid.uuid4().hex}"


@pytest.fixture(autouse=True)
def _virtual_bus(monkeypatch):
    monkeypatch.setattr(CANopenManager, "CLIENT_INTERFACE", "virtual")
    monkeypatch.setattr(CANopenManager, "COLLISION_LISTEN_SECONDS", 0.05)
    monkeypatch.setattr(CANopenManager, "CLASSIFY_SDO_TIMEOUT", 0.3)
    monkeypatch.setattr(CANopenManager, "SWEEP_LISTEN_SECONDS", 0.05)
    monkeypatch.setattr(CANopenManager, "LSS_INTERVAL", 3600.0)


def output(name, terminal, output_type="switch", state="OFF"):
    return SimpleNamespace(name=name, boneio_output=terminal, output_type=output_type, state=state)


def make_slave(channel: str) -> CANopenManager:
    """Relay board 1.1: a light on OUT_01, a pump on OUT_03, a cover on OUT_05/OUT_06."""
    outputs = {
        "pump": output("Pompa", "out_03", state="ON"),
        "hall": output("Światło hol", "out_01", "light"),
        "blind_up": output("blind up", "out_05", "cover"),
        "blind_down": output("blind down", "out_06", "cover"),
    }
    for output_id, out in outputs.items():
        out.id = output_id
    inputs = [
        SimpleNamespace(id="hall_button", name="Przycisk hol", boneio_input="in_05", input_type="input",
                        device_class=None, is_active=False),
        SimpleNamespace(id="door", name="Drzwi", boneio_input="in_07", input_type=INPUT_SENSOR,
                        device_class="door", is_active=True),
        SimpleNamespace(id="by_pin", name="By pin", boneio_input="", input_type=INPUT_SENSOR,
                        device_class=None, is_active=False),
    ]
    blind = SimpleNamespace(name="Roleta salon", device_class="shutter", _open_relay=outputs["blind_up"],
                            position=40, current_operation="idle")
    manager = MagicMock()
    manager.config_helper.network_info = {"mac": "aa:bb:cc:12:34:56"}
    manager.config_helper.device_type = "32x10A"
    manager.config_helper.version = "1.1"
    manager.outputs.get_all_outputs.return_value = outputs
    manager.outputs.boneio_output.side_effect = lambda oid: outputs[oid].boneio_output
    manager.covers.get_all_covers.return_value = {"salon_blind": blind}
    manager.inputs.get_inputs_list.return_value = inputs
    manager.inputs.get_all_inputs.return_value = {i.id: i for i in inputs}
    return CANopenManager(
        manager=manager,
        config={"enabled": True, "channel": channel, "node_id": 11, "mode": "slave", "auto_setup": False,
                "restart_on_error": False, "master_node_id": 1},
    )


def make_master(channel: str) -> CANopenManager:
    manager = MagicMock()
    manager.config_helper.network_info = {"mac": ""}
    manager.remote_devices.get_all_devices.return_value = {}
    return CANopenManager(
        manager=manager,
        config={"enabled": True, "channel": channel, "node_id": 1, "mode": "master", "auto_setup": False,
                "restart_on_error": False},
    )


EXPECTED = SlaveDescription(
    own_network=False,
    outputs=(DescribedOutput(0, "hall", "Światło hol", "light"), DescribedOutput(2, "pump", "Pompa", "switch")),
    covers=(DescribedCover(4, "salon_blind", "Roleta salon", "shutter", False),),
    inputs=(
        DescribedInput(5, "hall_button", "Przycisk hol", "event", None),
        DescribedInput(7, "door", "Drzwi", "binary_sensor", "door"),
    ),
)


async def test_the_master_reads_what_the_slave_has_and_rereads_it_when_it_changes(channel):
    slave, master = make_slave(channel), make_master(channel)
    try:
        assert await slave.start()
        assert await master.start()
        await wait_for(lambda: 11 in master.nodes and master.nodes[11].kind is NodeKind.BLACK)
        node = master.nodes[11]
        # Cover relays are the cover's, not outputs; an input given by pin has no IN number.
        assert node.description == EXPECTED
        assert node.outputs == {0: 0, 2: 1}
        master._manager.state_manager.save_attribute.assert_called_with(
            "can_description", SLAVE_SERIAL, EXPECTED.to_dict()
        )

        # The slave's configuration reloaded: it says so (TPDO4) and the master reads it again.
        slave._manager.outputs.get_all_outputs.return_value["hall"].name = "Światło kuchnia"
        slave._update_description()
        await wait_for(lambda: node.description.outputs[0].name == "Światło kuchnia")
        assert node.description_crc == slave._description_crc
    finally:
        await master.stop()
        await slave.stop()


async def test_an_unchanged_description_is_not_sent_again(channel):
    slave = make_slave(channel)
    try:
        assert await slave.start()
        slave._client.send_pdo = MagicMock()
        slave._update_description()
        slave._client.send_pdo.assert_not_called()
    finally:
        await slave.stop()


async def test_a_black_from_before_descriptions_still_works(channel):
    slave, master = make_slave(channel), make_master(channel)
    try:
        assert await slave.start()
        od = slave._client._local_node.object_dictionary
        del od.indices[DESCRIPTION]  # as on a Black of an older version
        assert await master.start()
        await wait_for(lambda: 11 in master.nodes and master.nodes[11].kind is NodeKind.BLACK)
        assert master.nodes[11].description is None
        assert master.nodes[11].input_states[6] == 1  # what it did before still does
    finally:
        await master.stop()
        await slave.stop()


def test_a_description_survives_the_state_file():
    assert SlaveDescription.from_dict(EXPECTED.to_dict()) == EXPECTED
    assert SlaveDescription.from_bytes(EXPECTED.to_bytes()) == EXPECTED


@pytest.mark.parametrize("raw", [b"", b"not json", b'{"v": 2}', b"[1, 2]", b'{"v": 1, "o": [[1]]}'])
def test_what_is_not_a_description_is_refused(raw):
    with pytest.raises(ValueError):
        SlaveDescription.from_bytes(raw)


async def test_a_cover_command_goes_through_the_cover_with_its_value():
    slave = make_slave("unused")
    blind = slave._manager.covers.get_all_covers.return_value["salon_blind"]
    blind.set_tilt, blind.tilt_position, blind.stop = AsyncMock(), 10, AsyncMock()
    await slave._execute_local_cover_command(4, 8, 30)  # TILT 30
    blind.set_tilt.assert_awaited_once_with(tilt_position=30)
    await slave._execute_local_cover_command(4, 0, 0)  # STOP, no value
    blind.stop.assert_awaited_once_with()
    await slave._execute_local_cover_command(5, 0, 0)  # no cover on that number: nothing
    assert slave._cover_frame(4, blind) == bytes([4, 0, 40, 10])


async def test_a_description_that_cannot_be_built_is_logged_once(channel, caplog):
    slave = make_slave(channel)
    try:
        assert await slave.start()
        slave._manager.covers.get_all_covers.side_effect = RuntimeError("covers reloading")
        for _ in range(3):
            slave._update_description()
        assert caplog.text.count("Could not describe this slave") == 1
    finally:
        await slave.stop()


def test_an_unchanged_description_does_not_rewrite_the_state_file():
    """The state file is on the SD card; a master reads the description at every recognition."""
    master = make_master("unused")
    node = master._ensure_node(11)
    node.serial, node.description = SLAVE_SERIAL, EXPECTED
    master._manager.state_manager.get.return_value = EXPECTED.to_dict()
    master._keep_description(node)
    master._manager.state_manager.save_attribute.assert_not_called()


async def test_a_cover_that_cannot_say_where_it_is_does_not_keep_can_down(channel, caplog):
    slave = make_slave(channel)
    covers = slave._manager.covers.get_all_covers.return_value

    class Lost(SimpleNamespace):
        @property
        def position(self):
            raise RuntimeError("position not restored yet")

    covers["salon_blind"] = Lost(**{k: v for k, v in vars(covers["salon_blind"]).items() if k != "position"})
    try:
        assert await slave.start()
        assert "Could not send the covers' states over CAN" in caplog.text
    finally:
        await slave.stop()

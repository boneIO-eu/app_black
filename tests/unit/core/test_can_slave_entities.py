"""A slave Black without a network: its outputs in Home Assistant through the master.

The master as runner.py builds it (real Manager and remote devices), the
slave a CANopenManager with outputs, both on a python-can virtual bus.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from boneio.core.manager.can_slave_ha import entity_key
from boneio.hardware.can.node import NodeKind
from tests.unit.core.manager.test_can_slave_description import EXPECTED, SLAVE_SERIAL, make_slave
from tests.unit.core.test_startup_can_module import _master, channel, wait_for  # noqa: F401

DEVICE = {"id": "salon", "name": "Salon Black", "protocol": "can", "device_type": "boneio_black",
          "can": {"serial": SLAVE_SERIAL}}


class StateFile:
    def __init__(self, stored=None):
        self.stored = stored or {}

    def get(self, attr_type, attr, default_value=None):
        return self.stored.get(attr_type, {}).get(attr, default_value)

    def save_attribute(self, attr_type, attribute, value):
        self.stored.setdefault(attr_type, {})[attribute] = value


def master(monkeypatch, channel, state=None):
    manager, _ = _master(monkeypatch, channel, [DEVICE], [])
    helper = manager.config_helper
    helper.ha_discovery = True
    helper.ha_discovery_prefix = "homeassistant"
    helper.serial_number = "master1"
    helper.cmd_topic_prefix = "boneio/test/cmd/"
    manager._state_manager = state or StateFile()
    return manager


def sent(manager) -> dict[str, object]:
    """Last payload per topic the master published."""
    return {c.kwargs["topic"]: c.kwargs["payload"] for c in manager.message_bus.send_message.call_args_list}


def discovery(manager, ha_type: str, output_id: str) -> str:
    return f"homeassistant/{ha_type}/master1/{entity_key('salon', output_id)}/config"


async def started(manager, slave) -> None:
    assert await slave.start()
    await manager.start_canopen()
    await wait_for(lambda: 11 in manager.canopen.nodes and manager.canopen.nodes[11].kind is NodeKind.BLACK)
    await manager.remote_devices.initialize(delay_seconds=0.0)
    await manager.register_remote_inputs()


async def test_a_slaves_outputs_are_entities_on_the_master_and_work_both_ways(monkeypatch, channel):
    manager, slave = master(monkeypatch, channel), make_slave(channel)
    outputs = slave._manager.outputs.get_all_outputs.return_value
    for out in outputs.values():
        out.async_turn_on, out.async_turn_off, out.async_toggle = AsyncMock(), AsyncMock(), AsyncMock()
    try:
        await started(manager, slave)
        msgs = sent(manager)

        light = msgs[discovery(manager, "light", "hall")]
        assert light["name"] == "Światło hol"
        assert light["command_topic"] == "boneio/test/cmd/can_output/can_salon_hall/set"
        assert light["state_topic"] == "boneio/test/can_output/can_salon_hall"
        assert light["device"]["identifiers"] == [f"boneio/test_can_{SLAVE_SERIAL}"]
        assert light["device"]["name"] == "Salon Black"
        assert {"topic": f"boneio/test/can/{SLAVE_SERIAL}/state"} in light["availability"]
        assert msgs[discovery(manager, "switch", "pump")]["name"] == "Pompa"
        # Listed once, by the device it is configured as, not again as can_11.
        assert manager.remote_devices.get_all_available_devices()["can_11"].outputs == []
        # Its cover relays are not outputs of their own.
        assert not [t for t in msgs if "blind" in t]
        # States the master read from the slave, there from the start.
        assert json.loads(msgs["boneio/test/can_output/can_salon_pump"]) == {"state": "ON"}
        assert json.loads(msgs["boneio/test/can_output/can_salon_hall"]) == {"state": "OFF"}

        # Home Assistant switches the light: the slave's own output.
        await manager.receive_message("boneio/test/cmd/can_output/can_salon_hall/set", "ON")
        await wait_for(lambda: outputs["hall"].async_turn_on.await_count == 1)

        # An action on the master, by the slave's output id.
        assert await manager.remote_devices.control_output(device_id="salon", output_id="pump", action="TOGGLE")
        await wait_for(lambda: outputs["pump"].async_toggle.await_count == 1)

        # The slave reports the change: the entity follows.
        await slave.send_output_state(0, 1)
        await wait_for(lambda: sent(manager).get("boneio/test/can_output/can_salon_hall") == '{"state": "ON"}')

        # An output removed on the slave goes from Home Assistant.
        del outputs["pump"]
        slave._update_description()
        await wait_for(lambda: discovery(manager, "switch", "pump") in sent(manager)
                       and sent(manager)[discovery(manager, "switch", "pump")] is None)
    finally:
        await slave.stop()
        if manager.canopen is not None:
            await manager.canopen.stop()


async def test_a_slave_off_at_start_keeps_its_entities(monkeypatch, channel):
    """Removed by the discovery cleanup and published again later, an entity loses its settings in HA."""
    manager = master(monkeypatch, channel, StateFile({"can_description": {SLAVE_SERIAL: EXPECTED.to_dict()}}))
    try:
        await manager.start_canopen()
        await manager.remote_devices.initialize(delay_seconds=0.0)
        await manager.register_remote_inputs()
        assert sent(manager)[discovery(manager, "light", "hall")]["name"] == "Światło hol"
        manager.config_helper.add_autodiscovery_msg.assert_any_call(
            topic=discovery(manager, "light", "hall"), ha_type="light", payload=sent(manager)[discovery(manager, "light", "hall")]
        )
        # Nothing to switch while it is away.
        assert not await manager.remote_devices.control_output(device_id="salon", output_id="hall", action="ON")
    finally:
        if manager.canopen is not None:
            await manager.canopen.stop()


async def test_a_slave_with_its_own_network_gets_no_entities_here(monkeypatch, channel):
    manager, slave = master(monkeypatch, channel), make_slave(channel)
    slave._config["own_network"] = True
    try:
        await started(manager, slave)
        assert manager.canopen.nodes[11].description.own_network
        assert not [t for t in sent(manager) if t.startswith("homeassistant/")]
        # Actions still reach its outputs.
        device = manager.remote_devices.get_device("salon")
        assert [o["id"] for o in device.outputs] == ["hall", "pump"]
    finally:
        await slave.stop()
        if manager.canopen is not None:
            await manager.canopen.stop()


@pytest.mark.parametrize("ids", [("salon", "hall light"), ("sa.lon", "hall/1")])
def test_an_entity_key_is_a_valid_discovery_id(ids):
    assert all(c.isalnum() or c in "_-" for c in entity_key(*ids))

"""A remote input's action on a remote output survives a reload.

Actions are parsed when their input is registered, and an output action
finds its target then. So on a reload the remote outputs have to be back
before the remote inputs are registered again, or every action of a remote
input on a remote output is dropped ("not found. Omitting.") until restart.
"""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

mock_gpiod = MagicMock()
sys.modules.setdefault("gpiod", mock_gpiod)
sys.modules.setdefault("gpiod.line", mock_gpiod.line)

from boneio.core.manager.manager import Manager  # noqa: E402

CONFIG = {
    "remote_outputs": [{"id": "slave_out_01", "name": "Slave OUT_01", "remote_source": "can",
                        "device_id": "can_5", "output_id": "0"}],
    "remote_inputs": [{"id": "korytarz_przycisk_1", "device_id": "ein4", "input_id": "1",
                       "actions": {"single": [{"action": "output", "boneio_output": "slave_out_01",
                                               "action_output": "TOGGLE"}]}}],
}


def _manager() -> tuple[Manager, dict]:
    manager = Manager.__new__(Manager)
    manager.sun = None
    manager.canopen = None
    manager._event_bus = MagicMock()
    manager._message_bus = MagicMock()
    manager._topic_prefix = "boneio"
    manager._config_helper = MagicMock()
    manager._config_helper.get_config.return_value = CONFIG
    outputs: dict = {}
    covers: dict = {}
    manager.outputs = SimpleNamespace(_outputs=outputs, get_output=outputs.get,
                                      get_output_group=lambda _i: None, _interlock_manager=MagicMock())
    manager.covers = SimpleNamespace(_covers=covers, get_cover=covers.get)
    manager.remote_devices = MagicMock()
    manager.remote_devices.get_device.return_value = None
    manager.remote_devices.reload = AsyncMock()
    registered: dict = {}

    def register_remote_inputs(_devices, inputs_config):
        # As RemoteInputRegistrar does: the actions are parsed on registration.
        for entry in inputs_config:
            registered[entry["id"]] = manager.parse_actions(entry["id"], entry["actions"])

    manager.inputs = MagicMock()
    manager.inputs._remote_registrar.stop = AsyncMock()
    manager.inputs._remote_registrar.start = AsyncMock()
    manager.inputs.unregister_remote_inputs.side_effect = registered.clear
    manager.inputs.register_remote_inputs.side_effect = register_remote_inputs
    return manager, registered


async def test_remote_input_action_on_remote_output_survives_a_remote_devices_reload() -> None:
    manager, registered = _manager()
    manager.register_remote_outputs()
    await manager.register_remote_inputs()

    await manager._reload_remote_devices()

    (action,) = registered["korytarz_przycisk_1"]["single"]
    output = manager.outputs.get_output("slave_out_01")
    output.async_toggle = AsyncMock()
    await manager._execute_single_action(action, 0)
    output.async_toggle.assert_awaited_once()


async def test_a_reload_of_several_sections_brings_the_targets_back_first() -> None:
    manager = Manager.__new__(Manager)
    manager._reload_lock = asyncio.Lock()
    manager._config_helper = MagicMock()
    for name in ("outputs", "covers", "inputs", "modbus", "sensors", "irrigation", "display", "usage_history"):
        setattr(manager, name, MagicMock())
    manager._publish_discovery_for_sections = AsyncMock()
    order: list[str] = []

    def record(section):
        async def reload() -> None:
            order.append(section)
        return reload

    manager._reload_remote_inputs = record("remote_inputs")
    manager._reload_remote_outputs = record("remote_outputs")
    manager._reload_schedule = record("schedule")
    manager._reload_virtual_switches = record("virtual_switch")

    result = await manager.reload_config(
        reload_sections=["remote_inputs", "schedule", "virtual_switch", "remote_outputs"])

    assert result["status"] == "success"
    assert order.index("remote_outputs") < order.index("remote_inputs")
    assert order.index("virtual_switch") < order.index("schedule")


async def test_an_input_action_on_a_remote_output_survives_a_remote_outputs_reload() -> None:
    """Parsed actions name their target; the object is looked up when they run.

    A remote_outputs reload makes new output objects (the panel saves a new
    entry each time a Zigbee entity is picked), and nothing re-parses the
    other sections: an action that kept the old object would drive nothing.
    """
    manager, _ = _manager()
    manager._run_remote_output = AsyncMock()
    manager.register_remote_outputs()
    parsed = manager.parse_actions("in_01", {"single": [
        {"action": "output", "boneio_output": "slave_out_01", "action_output": "TOGGLE"},
        {"action": "output", "boneio_output": "slave_out_01", "action_output": "ON", "brightness": 50},
    ]})
    before = manager.outputs.get_output("slave_out_01")

    await manager._reload_remote_outputs()

    after = manager.outputs.get_output("slave_out_01")
    assert after is not before
    after.async_toggle = AsyncMock()
    toggle, command = parsed["single"]
    await manager._execute_single_action(toggle, 0)
    after.async_toggle.assert_awaited_once()
    await manager._execute_single_action(command, 1)
    manager._run_remote_output.assert_awaited_once()
    assert manager._run_remote_output.await_args.args[:2] == (after.device_id, after.output_id_on_device)

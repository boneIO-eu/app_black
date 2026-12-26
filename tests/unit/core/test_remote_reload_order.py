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

from boneio.components.group.output_group import OutputGroup  # noqa: E402
from boneio.components.template.gate_cover import BoneIOGateCover  # noqa: E402
from boneio.components.template.thermostat import BoneIOThermostat  # noqa: E402
from boneio.core.manager.manager import Manager  # noqa: E402
from boneio.core.manager.outputs import OutputManager  # noqa: E402
from boneio.core.manager.templates import TemplateManager  # noqa: E402
from boneio.core.remote.esphome import ESPHomeRemoteDevice  # noqa: E402
from boneio.integration.interlock import SoftwareInterlockManager  # noqa: E402

CONFIG = {
    "remote_devices": [{"id": "can_5", "name": "Slave", "protocol": "can", "can": {"serial": "00c0ffee"}}],
    "remote_outputs": [{"id": "slave_out_01", "name": "Slave OUT_01", "remote_source": "can",
                        "device_id": "can_5", "output_id": "0"}],
    "remote_inputs": [{"id": "korytarz_przycisk_1", "remote_source": "can", "device_id": "ein4", "input_id": "1",
                       "actions": {"single": [{"action": "output", "boneio_output": "slave_out_01",
                                               "action_output": "TOGGLE"}]}}],
}


def _manager() -> tuple[Manager, dict]:
    manager = Manager.__new__(Manager)
    manager._pending_delayed_actions = {}
    manager._reload_reasons = {}
    manager.sun = None
    manager.canopen = None
    manager._event_bus = MagicMock()
    manager._message_bus = MagicMock()
    manager._topic_prefix = "boneio"
    manager._config_helper = MagicMock()
    manager._config_helper.get_config.return_value = CONFIG
    manager.outputs = OutputManager.__new__(OutputManager)
    manager.outputs._manager = manager
    manager.outputs._outputs = {}
    manager.outputs._configured_output_groups = {}
    manager.outputs._interlock_manager = MagicMock()
    covers: dict = {}
    manager.covers = SimpleNamespace(_covers=covers, get_cover=covers.get, get_controllable=covers.get, refresh_cover_groups=lambda: [])
    manager.remote_devices = MagicMock(follow_covers=AsyncMock())
    manager.remote_devices.get_device.return_value = None
    manager.remote_devices.reload = AsyncMock()
    manager.remote_devices._warm_backends = AsyncMock()
    registered: dict = {}

    def register_remote_inputs(_devices, inputs_config, _errors):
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
    manager._pending_delayed_actions = {}
    manager._reload_reasons = {}
    manager._hardware_errors = []
    manager._reload_lock = asyncio.Lock()
    manager._config_helper = MagicMock()
    for name in ("outputs", "covers", "inputs", "modbus", "sensors", "irrigation", "display", "usage_history", "templates"):
        setattr(manager, name, MagicMock())
    manager.templates.alarms_without.return_value = []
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


async def test_a_thermostat_and_a_gate_follow_a_remote_output_across_a_remote_devices_reload() -> None:
    """Templates take their output objects at setup; a reload must leave them on the current ones."""
    manager, _ = _manager()
    manager.register_remote_outputs()
    before = manager.outputs.get_output("slave_out_01")
    thermostat = BoneIOThermostat.__new__(BoneIOThermostat)
    thermostat._id = "termostat"
    thermostat._output = before
    gate = BoneIOGateCover.__new__(BoneIOGateCover)
    gate._id = "brama"
    gate._pulse_output = before
    gate._open_output = gate._close_output = gate._stop_output = None
    manager.templates = TemplateManager.__new__(TemplateManager)
    manager.templates._manager = manager
    manager.templates._thermostats = SimpleNamespace(items=[thermostat])
    manager.templates._gates = SimpleNamespace(items=[gate])
    manager.templates._alarms = SimpleNamespace(items=[])

    await manager._reload_remote_devices()

    current = manager.outputs.get_output("slave_out_01")
    assert current is not before
    assert thermostat._output is current
    assert gate._pulse_output is current
    assert gate._open_output is None


async def test_a_reloaded_remote_output_leaves_no_stale_copy_in_its_interlock_group() -> None:
    """The old object's state is frozen once it is unregistered; left in the group it would block."""
    manager, _ = _manager()
    manager.outputs._interlock_manager = SoftwareInterlockManager()
    manager._config_helper.get_config.return_value = {
        "remote_devices": CONFIG["remote_devices"], "remote_outputs": [{**CONFIG["remote_outputs"][0], "interlock_group": "brama"}]}
    manager.register_remote_outputs()
    manager.outputs.get_output("slave_out_01")._state = "ON"

    await manager._reload_remote_outputs()

    current = manager.outputs.get_output("slave_out_01")
    assert manager.outputs._interlock_manager.groups["brama"] == {current}
    assert current.check_interlock()


async def test_an_output_group_follows_a_remote_output_across_a_remote_outputs_reload() -> None:
    """A group built by an output reload can hold a remote output; it must hold the current one."""
    manager, _ = _manager()
    manager.register_remote_outputs()
    before = manager.outputs.get_output("slave_out_01")
    local = SimpleNamespace(id="out_02")
    group = OutputGroup.__new__(OutputGroup)
    group._id = "grupa"
    group._group_members = [before, local]
    manager.outputs._outputs["out_02"] = local
    manager.outputs._configured_output_groups["grupa"] = group

    await manager._reload_remote_outputs()

    current = manager.outputs.get_output("slave_out_01")
    assert current is not before
    assert group.group_members == [current, local]


async def test_a_remote_and_a_local_output_stay_interlocked_across_an_output_reload() -> None:
    """Saving the output section rebuilds the interlock groups; remote members must be back in them."""
    manager, _ = _manager()
    outputs = manager.outputs
    outputs._interlock_manager = SoftwareInterlockManager()
    outputs._ha_topics = set()
    outputs._mcp = {"mcp1": MagicMock()}
    outputs.grouped_outputs_by_expander = {"mcp1": {}}
    manager._state_manager = MagicMock()
    manager.publish_ha_discovery = MagicMock()
    manager._loop = MagicMock(create_task=lambda coro: coro.close())
    manager._config_helper.get_config.return_value = {
        "remote_devices": CONFIG["remote_devices"], "remote_outputs": [{**CONFIG["remote_outputs"][0], "interlock_group": "brama"}]}
    manager.register_remote_outputs()

    outputs._initialize_outputs(relay_pins=[{"id": "zamek", "kind": "mcp", "mcp_id": "mcp1", "pin": 3,
                                             "output_type": "switch", "interlock_group": "brama"}],
                                reload_config=True)

    local, remote = outputs.get_output("zamek"), outputs.get_output("slave_out_01")
    local._state = "ON"
    assert not remote.check_interlock()
    local._state, remote._state = "OFF", "ON"
    assert not local.check_interlock()


class _Relay:
    """A local interlock member: hashable, as the interlock keeps them in sets."""

    def __init__(self, output_id: str, state: str = "OFF"):
        self.id = output_id
        self.state = state


def _interlocked(manager) -> _Relay:
    manager.outputs._interlock_manager = SoftwareInterlockManager()
    manager._config_helper.get_config.return_value = {
        "remote_devices": CONFIG["remote_devices"], "remote_outputs": [{**CONFIG["remote_outputs"][0], "interlock_group": "brama"}]}
    manager.register_remote_outputs()
    local = _Relay("zamek")
    manager.outputs._interlock_manager.register(local, ["brama"])
    return local


async def test_a_can_output_that_is_on_keeps_its_interlock_during_and_after_a_remote_devices_reload() -> None:
    """A CAN output has no state cache: the new object starts from the old one, never blind."""
    manager, _ = _manager()
    local = _interlocked(manager)
    manager.outputs.get_output("slave_out_01")._state = "ON"
    interlock = manager.outputs._interlock_manager
    during: list[bool] = []
    manager.remote_devices.reload.side_effect = lambda _cfg: during.append(interlock.can_turn_on(local, ["brama"]))

    await manager._reload_remote_devices()

    assert during == [False]
    assert manager.outputs.get_output("slave_out_01").state == "ON"
    assert not interlock.can_turn_on(local, ["brama"])


async def test_a_can_output_that_is_on_keeps_its_interlock_after_a_remote_outputs_reload() -> None:
    manager, _ = _manager()
    local = _interlocked(manager)
    manager.outputs.get_output("slave_out_01")._state = "ON"

    await manager._reload_remote_outputs()

    assert not manager.outputs._interlock_manager.can_turn_on(local, ["brama"])


async def test_an_owed_off_under_way_at_a_reload_leaves_the_new_output_off() -> None:
    """A slave on CAN says whether it is on the bus, but not here what its outputs do."""
    manager, _ = _manager()
    answer, sent = asyncio.Event(), []

    async def control_output(output_id, action, message_bus=None) -> bool:
        sent.append(action)
        await answer.wait()
        return True

    manager.remote_devices.get_device.return_value = SimpleNamespace(
        control_output=control_output, register_availability_callback=lambda _output_id, tell: tell(True))
    manager.register_remote_outputs()
    before = manager.outputs.get_output("slave_out_01")
    before._state, before._forced_off = "ON", True
    before.on_device_availability_change(True)
    await asyncio.sleep(0)
    assert sent == ["OFF"]

    await manager._reload_remote_outputs()
    await asyncio.sleep(0)
    answer.set()
    await asyncio.sleep(0.01)

    output = manager.outputs.get_output("slave_out_01")
    assert output is not before and output.state == "OFF" and not output._forced_off


async def test_a_removed_remote_output_still_held_refuses_to_turn_on(caplog) -> None:
    """Out of remote_outputs it is out of its interlock group too, so it must not switch on."""
    manager, _ = _manager()
    _interlocked(manager)
    old = manager.outputs.get_output("slave_out_01")
    old._device_manager = MagicMock(control_output=AsyncMock(return_value=True))
    thermostat = BoneIOThermostat.__new__(BoneIOThermostat)
    thermostat._id = "termostat"
    thermostat._output = old
    manager.templates = TemplateManager.__new__(TemplateManager)
    manager.templates._manager = manager
    manager.templates._thermostats = SimpleNamespace(items=[thermostat])
    manager.templates._gates = SimpleNamespace(items=[])
    manager.templates._alarms = SimpleNamespace(items=[])
    manager._config_helper.get_config.return_value = {}

    await manager._reload_remote_outputs()

    assert thermostat._output is old
    assert "Thermostat 'termostat' uses output 'slave_out_01'" in caplog.text
    assert old not in manager.outputs._interlock_manager.groups["brama"]
    assert await old.async_turn_on() is False
    await old.async_toggle()
    old._device_manager.control_output.assert_not_awaited()
    await old.async_turn_off()
    old._device_manager.control_output.assert_awaited_once()


ESP_ENTRY = {"id": "pompa", "name": "Pompa", "remote_source": "esphome_api", "device_id": "esp",
             "output_id": "pompa", "interlock_group": "brama", "enforce_interlock": True}


def _esphome(manager) -> tuple[ESPHomeRemoteDevice, _Relay]:
    """An ESPHome output that forces itself off when it comes on beside an ON interlock member."""
    device = ESPHomeRemoteDevice(id="esp", name="ESP", host="esp.local")
    device.control_output = AsyncMock(return_value=True)
    manager.remote_devices.get_device.return_value = device
    manager.outputs._interlock_manager = SoftwareInterlockManager()
    manager._config_helper.get_config.return_value = {"remote_outputs": [ESP_ENTRY]}
    manager.register_remote_outputs()
    local = _Relay("zamek", state="ON")
    manager.outputs._interlock_manager.register(local, ["brama"])
    return device, local


async def _device_reports_on(device: ESPHomeRemoteDevice) -> None:
    callback = device._output_callbacks.get("pompa")
    if callback is not None:
        callback(True)
    await asyncio.sleep(0.15)  # the forced OFF waits 0.1 s for the state to settle


async def test_a_removed_esphome_output_with_enforce_interlock_leaves_its_device_alone() -> None:
    """Gone from remote_outputs, it neither hears its device nor switches it off."""
    manager, _ = _manager()
    device, _ = _esphome(manager)
    old = manager.outputs.get_output("pompa")
    manager._config_helper.get_config.return_value = {}

    await manager._reload_remote_outputs()

    assert "pompa" not in device._output_callbacks
    await _device_reports_on(device)
    old.on_remote_state_change(True)
    await asyncio.sleep(0.15)
    device.control_output.assert_not_awaited()


async def test_a_kept_esphome_output_still_enforces_its_interlock_after_a_reload() -> None:
    manager, _ = _manager()
    device, _ = _esphome(manager)

    await manager._reload_remote_outputs()

    current = manager.outputs.get_output("pompa")
    assert device._output_callbacks["pompa"] == current.on_remote_state_change
    await _device_reports_on(device)
    device.control_output.assert_awaited_once()
    assert device.control_output.await_args.kwargs["action"] == "OFF"


async def test_an_entry_id_with_spaces_and_accents_is_found_by_an_action_naming_it() -> None:
    """An entry keeps its id as written (its MQTT topics and HA entity are
    named by it), and an action naming it finds it under that id."""
    manager, _ = _manager()
    entry = {**CONFIG["remote_outputs"][0], "id": "Gniazdko łazienka", "name": "Gniazdko łazienka"}
    manager._config_helper.get_config.return_value = {**CONFIG, "remote_outputs": [entry]}
    manager.register_remote_outputs()
    parsed = manager.parse_actions("in_01", {"single": [
        {"action": "output", "boneio_output": "Gniazdko łazienka", "action_output": "TOGGLE"},
    ]})

    (action,) = parsed["single"]
    output = manager.outputs.get_output(action["pin"])
    assert output is not None and output is manager.outputs.get_output("Gniazdko łazienka")
    from boneio.webui.action_validation import target_check
    assert target_check(manager)(("output", "Gniazdko łazienka"))
    output.async_toggle = AsyncMock()
    await manager._execute_single_action(action, 0)
    output.async_toggle.assert_awaited_once()


def test_a_momentary_time_without_a_unit_reads_the_same_at_start_and_after_a_hot_reload() -> None:
    """At start the model reads a bare number as milliseconds; a hot reload
    hands the raw value over, and it must read the same."""
    from boneio.core.config.models.remote_outputs import RemoteOutput

    base = CONFIG["remote_outputs"][0]
    at_start = RemoteOutput.model_validate({**base, "momentary_turn_on": 500}).momentary_turn_on
    for raw in (500, "500", at_start):
        manager, _ = _manager()
        manager._config_helper.get_config.return_value = {
            **CONFIG, "remote_outputs": [{**base, "momentary_turn_on": raw}]}
        manager.register_remote_outputs()
        output = manager.outputs.get_output("slave_out_01")
        assert output._momentary_turn_on.total_milliseconds == at_start.total_milliseconds == 500, raw


def test_one_entry_that_cannot_be_built_does_not_drop_the_others(caplog) -> None:
    manager, _ = _manager()
    base = CONFIG["remote_outputs"][0]
    manager._config_helper.get_config.return_value = {**CONFIG, "remote_outputs": [
        {**base, "id": "bad", "momentary_turn_on": "soon"},
        {**base, "id": "good", "output_id": "1"},
    ]}
    manager.register_remote_outputs()
    assert manager.outputs.get_output("good") is not None
    assert manager.outputs.get_output("bad") is None
    assert "bad" in caplog.text


def test_an_output_group_finds_a_member_by_its_id_as_written_or_by_its_name() -> None:
    """A remote entry keeps its id as written; a local output named only by
    its name is under the name without accents and spaces. A group finds both."""
    outputs = OutputManager.__new__(OutputManager)
    outputs._manager = MagicMock()
    outputs._configured_output_groups = {}
    remote = SimpleNamespace(id="Gniazdko łazienka", output_type="switch")
    local = SimpleNamespace(id="Lampakuchnia", output_type="switch")
    outputs._outputs = {"Gniazdko łazienka": remote, "Lampakuchnia": local}
    outputs._outputs_group = [{"id": "grupa", "outputs": ["Gniazdko łazienka", "Lampa kuchnia"]}]
    built = {}
    outputs._create_output_group = lambda **kw: built.setdefault(
        "group", SimpleNamespace(output_type="switch", group_members=kw["members"], **kw))
    outputs._publish_discovery = MagicMock()
    outputs._delayed_send_state = MagicMock()

    outputs._configure_output_groups()

    assert built["group"].members == [remote, local]


async def test_a_reload_without_sections_includes_cover_groups() -> None:
    manager = Manager.__new__(Manager)
    manager._pending_delayed_actions = {}
    manager._reload_reasons = {}
    manager._hardware_errors = []
    manager._reload_lock = asyncio.Lock()
    manager._config_helper = MagicMock()
    for name in ("outputs", "covers", "inputs", "modbus", "sensors", "irrigation", "display", "usage_history", "templates"):
        setattr(manager, name, MagicMock())
    manager.templates.alarms_without.return_value = []
    manager._publish_discovery_for_sections = AsyncMock()
    result = await manager.reload_config()
    assert "cover_group" in result["reloaded_sections"]
    manager.covers.reload_cover_groups.assert_called_once()

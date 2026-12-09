"""An output action on a remote output carries every command remote_output has.

The output action reaches an entry of ``remote_outputs`` the way
``remote_output`` reaches the device directly: light fields, brightness
commands and colour/preset cycles go to ``RemoteDeviceManager`` with the
entry's device and output id. ON/OFF/TOGGLE without light fields go through
the output object, so interlock and momentary still apply.
"""

from __future__ import annotations

import sys
from unittest.mock import AsyncMock, MagicMock

mock_gpiod = MagicMock()
sys.modules.setdefault("gpiod", mock_gpiod)
sys.modules.setdefault("gpiod.line", mock_gpiod.line)

from pydantic import TypeAdapter  # noqa: E402

from boneio.components.output.remote import RemoteOutputBase  # noqa: E402
from boneio.core.config.models.inputs import Action  # noqa: E402
from boneio.core.manager.manager import Manager  # noqa: E402
from boneio.core.manager.remote import RemoteDeviceManager  # noqa: E402
from boneio.core.remote.base import RemoteDeviceProtocol  # noqa: E402
from boneio.core.remote.mqtt import MQTTRemoteDevice  # noqa: E402
from boneio.webui.action_validation import clean_action_fields  # noqa: E402


def _remote_output(device_id: str = "dev", output_id: str = "light_1") -> RemoteOutputBase:
    return RemoteOutputBase(
        id="lamp", name="Lamp", device_id=device_id, output_id=output_id,
        remote_source="esphome_api", event_bus=MagicMock(), message_bus=MagicMock(),
        output_type="light",
    )


def _manager(output, remote_devices) -> Manager:
    manager = Manager.__new__(Manager)
    manager.sun = None
    manager.outputs = MagicMock()
    manager.outputs.get_output.side_effect = lambda i: output if i == output.id else None
    manager.outputs.get_output_group.return_value = None
    manager.remote_devices = remote_devices
    return manager


def _esphome_manager() -> tuple[RemoteDeviceManager, MagicMock]:
    device = MagicMock()
    device.protocol = RemoteDeviceProtocol.ESPHOME_API
    device.has_light.return_value = True
    device.control_light = AsyncMock(return_value=True)
    mgr = RemoteDeviceManager(message_bus=MagicMock(), own_serial="blk_test")
    mgr._initialized = True
    mgr._devices["dev"] = device
    return mgr, device


async def _run(manager: Manager, action: dict, times: int = 1) -> list[dict]:
    parsed = manager.parse_actions("in_01", {"single": [action]})["single"]
    for _ in range(times):
        for idx, definition in enumerate(parsed):
            await manager._execute_single_action(definition, idx)
    return parsed


async def test_output_action_on_remote_output_passes_light_fields() -> None:
    remote_devices = MagicMock()
    remote_devices.control_output = AsyncMock(return_value=True)
    manager = _manager(_remote_output(), remote_devices)

    await _run(manager, {"action": "output", "boneio_output": "lamp", "action_output": "SET_BRIGHTNESS",
                         "brightness": 128, "transition": "500ms"})

    remote_devices.control_output.assert_awaited_once()
    kwargs = remote_devices.control_output.call_args.kwargs
    assert (kwargs["device_id"], kwargs["output_id"], kwargs["action"]) == ("dev", "light_1", "SET_BRIGHTNESS")
    assert kwargs["brightness"] == 128
    assert kwargs["transition"] == 0.5


async def test_output_action_cycle_color_on_remote_output() -> None:
    colors = [[255, 0, 0], [0, 255, 0]]

    legacy_mgr, legacy_device = _esphome_manager()
    legacy = _manager(_remote_output(), legacy_mgr)
    await _run(legacy, {"action": "remote_output", "remote_device": "dev", "output_id": "light_1",
                        "action_output": "CYCLE_COLOR", "colors": colors}, times=3)

    mgr, device = _esphome_manager()
    manager = _manager(_remote_output(), mgr)
    await _run(manager, {"action": "output", "boneio_output": "lamp", "action_output": "CYCLE_COLOR",
                         "colors": colors}, times=3)

    def sent(dev: MagicMock) -> list:
        return [(c.kwargs["light_id"], c.kwargs["action"], c.kwargs["rgb"]) for c in dev.control_light.call_args_list]

    assert sent(device) == [("light_1", "ON", (255, 0, 0)), ("light_1", "ON", (0, 255, 0)),
                            ("light_1", "ON", (255, 0, 0))]
    assert sent(device) == sent(legacy_device)
    assert set(mgr._cycle_state) == set(legacy_mgr._cycle_state)


async def test_output_action_cycle_preset_on_remote_output() -> None:
    mgr, device = _esphome_manager()
    manager = _manager(_remote_output(), mgr)

    await _run(manager, {"action": "output", "boneio_output": "lamp", "action_output": "cycle_preset",
                         "presets": ["Rainbow", "Strobe"]}, times=2)

    assert [c.kwargs["effect"] for c in device.control_light.call_args_list] == ["Rainbow", "Strobe"]


async def test_output_action_on_off_toggle_without_light_fields_go_through_the_object() -> None:
    remote_devices = MagicMock()
    remote_devices.control_output = AsyncMock(return_value=True)
    output = _remote_output()
    output.async_turn_on = AsyncMock()
    output.async_toggle = AsyncMock()
    manager = _manager(output, remote_devices)

    await _run(manager, {"action": "output", "boneio_output": "lamp", "action_output": "ON"})
    await _run(manager, {"action": "output", "boneio_output": "lamp", "action_output": "TOGGLE"})

    output.async_turn_on.assert_awaited_once()
    output.async_toggle.assert_awaited_once()
    remote_devices.control_output.assert_not_called()


def test_output_action_model_accepts_transition() -> None:
    TypeAdapter(Action).validate_python({"action": "output", "boneio_output": "x", "transition": 1})


def test_saving_an_output_action_keeps_light_fields() -> None:
    action = {"action": "output", "boneio_output": "lamp", "action_output": "SET_BRIGHTNESS",
              "brightness": 128, "transition": "1s", "colors": [[1, 2, 3]]}
    assert clean_action_fields(action) == []
    assert action["brightness"] == 128 and action["transition"] == "1s"


async def test_remote_toggle_without_state_reporting_sends_toggle() -> None:
    message_bus = MagicMock()
    output = RemoteOutputBase(
        id="blk_out", name="Out", device_id="blk000000", output_id="OUT_20", remote_source="mqtt",
        event_bus=MagicMock(), message_bus=message_bus,
    )
    output._device_manager = MQTTRemoteDevice(id="blk000000", name="Remote")
    event_bus = output._event_bus

    await output.async_toggle()
    assert output.state == "ON"
    await output.async_toggle()
    assert output.state == "OFF"

    assert [c.kwargs["payload"] for c in message_bus.send_message.call_args_list] == ["TOGGLE", "TOGGLE"]
    # The guessed state is published, so the panel and HA follow the toggle.
    assert [c.args[0].state.state for c in event_bus.trigger_event.call_args_list] == ["ON", "OFF"]


async def test_remote_toggle_with_state_reporting_sends_on_off() -> None:
    output = _remote_output()
    device = MagicMock()
    device.control_output = AsyncMock(return_value=True)
    output._device_manager = device

    await output.async_toggle()
    await output.async_toggle()

    assert [c.kwargs["action"] for c in device.control_output.call_args_list] == ["ON", "OFF"]


async def test_output_action_local_output_unchanged() -> None:
    local = MagicMock(spec=["id", "async_turn_on", "async_turn_off", "async_toggle"])
    local.id = "out_01"
    local.async_turn_on = AsyncMock()
    local.async_turn_off = AsyncMock()
    local.async_toggle = AsyncMock()
    remote_devices = MagicMock()
    manager = _manager(local, remote_devices)

    for command in ("ON", "OFF", "TOGGLE"):
        await _run(manager, {"action": "output", "boneio_output": "out_01", "action_output": command})
    # A light field on a local output is ignored, as before.
    await _run(manager, {"action": "output", "boneio_output": "out_01", "action_output": "ON", "brightness": 9})

    assert local.async_turn_on.await_count == 2
    local.async_turn_off.assert_awaited_once()
    local.async_toggle.assert_awaited_once()
    remote_devices.control_output.assert_not_called()


def test_brightness_command_on_local_output_is_omitted_with_warning(caplog) -> None:
    local = MagicMock(spec=["id", "async_turn_on", "async_turn_off", "async_toggle"])
    local.id = "out_01"
    manager = _manager(local, MagicMock())

    parsed = manager.parse_actions("in_01", {"single": [
        {"action": "output", "boneio_output": "out_01", "action_output": "BRIGHTNESS_UP"},
    ]})["single"]

    assert parsed == []
    assert "BRIGHTNESS_UP" in caplog.text and "out_01" in caplog.text


def _mqtt_output(message_bus: MagicMock, **kwargs) -> RemoteOutputBase:
    output = RemoteOutputBase(
        id="blk_out", name="Out", device_id="blk000000", output_id="OUT_20", remote_source="mqtt",
        event_bus=MagicMock(), message_bus=message_bus, **kwargs,
    )
    output._device_manager = MQTTRemoteDevice(id="blk000000", name="Remote")
    return output


async def test_interlocked_remote_toggle_without_state_reporting_goes_through_turn_on() -> None:
    message_bus = MagicMock()
    interlock = MagicMock()
    interlock.can_turn_on.return_value = True
    output = _mqtt_output(message_bus, interlock_manager=interlock, interlock_groups=["gate"])

    await output.async_toggle()

    interlock.can_turn_on.assert_called_once()
    assert [c.kwargs["payload"] for c in message_bus.send_message.call_args_list] == ["ON"]


async def test_momentary_remote_toggle_without_state_reporting_goes_through_turn_on() -> None:
    from boneio.core.utils.timeperiod import TimePeriod

    message_bus = MagicMock()
    output = _mqtt_output(message_bus, momentary_turn_on=TimePeriod(seconds=5))
    output._execute_momentary_turn = MagicMock()

    await output.async_toggle()

    output._execute_momentary_turn.assert_called_once_with("ON")
    assert [c.kwargs["payload"] for c in message_bus.send_message.call_args_list] == ["ON"]


async def test_transition_longer_than_repeat_interval_is_clamped() -> None:
    remote_devices = MagicMock()
    remote_devices.control_output = AsyncMock(return_value=True)
    manager = _manager(_remote_output(), remote_devices)

    parsed = await _run(manager, {"action": "output", "boneio_output": "lamp", "action_output": "BRIGHTNESS_UP",
                                  "transition": "2s", "repeat": True, "repeat_interval": "800ms"})
    await _run(manager, {"action": "remote_output", "remote_device": "dev", "output_id": "light_1",
                         "action_output": "BRIGHTNESS_UP", "transition": "2s", "repeat": True,
                         "repeat_interval": "800ms"})

    assert parsed[0]["repeat_interval"] == 800
    assert [c.kwargs["transition"] for c in remote_devices.control_output.call_args_list] == [0.8, 0.8]


def _interlocked_light_manager() -> tuple[Manager, MagicMock, RemoteOutputBase, MagicMock]:
    from boneio.integration.interlock import SoftwareInterlockManager

    interlock = SoftwareInterlockManager()
    light = RemoteOutputBase(
        id="lamp", name="Lamp", device_id="dev", output_id="light_1", remote_source="esphome_api",
        event_bus=MagicMock(), message_bus=MagicMock(), output_type="light",
        interlock_manager=interlock, interlock_groups=["g"],
    )
    sibling = MagicMock()
    sibling.state = "ON"
    interlock.register(light, ["g"])
    interlock.register(sibling, ["g"])
    remote_devices = MagicMock()
    remote_devices.control_output = AsyncMock(return_value=True)
    remote_devices.cycle_color = AsyncMock(return_value=True)
    return _manager(light, remote_devices), remote_devices, light, sibling


async def test_light_command_on_interlocked_remote_output_is_blocked_by_sibling() -> None:
    manager, remote_devices, _, _ = _interlocked_light_manager()

    for command in ("ON", "TOGGLE", "SET_BRIGHTNESS", "BRIGHTNESS_UP", "BRIGHTNESS_UP_CYCLE"):
        await _run(manager, {"action": "output", "boneio_output": "lamp", "action_output": command,
                             "brightness": 128})
    await _run(manager, {"action": "output", "boneio_output": "lamp", "action_output": "CYCLE_COLOR",
                         "colors": [[1, 2, 3]]})

    remote_devices.control_output.assert_not_called()
    remote_devices.cycle_color.assert_not_called()


async def test_light_command_that_cannot_turn_on_passes_interlock() -> None:
    manager, remote_devices, light, sibling = _interlocked_light_manager()

    await _run(manager, {"action": "output", "boneio_output": "lamp", "action_output": "BRIGHTNESS_DOWN",
                         "brightness_step": 10})
    await _run(manager, {"action": "output", "boneio_output": "lamp", "action_output": "OFF",
                         "transition": "1s"})
    light._state = "ON"  # a toggle of a lit light turns it off
    await _run(manager, {"action": "output", "boneio_output": "lamp", "action_output": "TOGGLE",
                         "transition": "1s"})
    sibling.state = "OFF"
    light._state = "OFF"
    await _run(manager, {"action": "output", "boneio_output": "lamp", "action_output": "ON",
                         "brightness": 128})

    assert [c.kwargs["action"] for c in remote_devices.control_output.call_args_list] == [
        "BRIGHTNESS_DOWN", "OFF", "TOGGLE", "ON"]

"""Remote outputs and covers exist before any action that may target them is parsed.

An ``output`` or ``cover`` action finds its target when it is parsed, and
inputs and virtual switches parse theirs while the manager is built. An entry
of ``remote_outputs`` registered after them was not found, so every such
action was dropped at start-up with "not found. Omitting.".

This builds the real ``Manager`` with every other subsystem stubbed, so the
construction order itself is what is under test.
"""

from __future__ import annotations

import inspect
from unittest.mock import MagicMock

from boneio.components.cover.remote import RemoteCoverOutput
from boneio.components.output.remote import RemoteOutputBase
from boneio.core.manager import manager as manager_module
from boneio.core.manager.manager import Manager
from boneio.core.manager.remote import RemoteDeviceManager
from boneio.core.manager.virtual_switches import VirtualSwitchManager
from boneio.core.remote.controller_store import ControllerStore, PairedController


class StateManager:
    def get(self, attr_type, attr, default_value=None):
        return default_value

    def save_attribute(self, attr_type, attribute, value):
        pass


def test_remote_outputs_are_registered_before_any_action_is_parsed(monkeypatch):
    seen: list[tuple[str, bool]] = []

    class Inputs:
        failed_at_start: dict = {}

        def __init__(self, manager, **_kwargs):
            manager.parse_actions("IN_01", {"single": []})

    for name, value in vars(manager_module).items():
        if (
            inspect.isclass(value)
            and value.__module__.startswith("boneio")
            and value not in (Manager, VirtualSwitchManager, RemoteOutputBase, RemoteCoverOutput)
            and not issubclass(value, BaseException)
        ):
            monkeypatch.setattr(manager_module, name, MagicMock(name=name))
    monkeypatch.setattr(manager_module, "InputManager", Inputs)
    monkeypatch.setattr(Manager, "register_remote_outputs", lambda self: setattr(self, "_registered", True))
    parse = Manager.parse_actions
    monkeypatch.setattr(
        Manager, "parse_actions",
        lambda self, pin, actions: seen.append((pin, getattr(self, "_registered", False))) or parse(self, pin, actions),
    )

    config_helper = MagicMock()
    config_helper.topic_prefix = "boneio/test"
    Manager(
        message_bus=MagicMock(),
        event_bus=MagicMock(),
        state_manager=StateManager(),
        config_helper=config_helper,
        config_file_path="/nonexistent/config.yaml",
        virtual_switch=[{"id": "away", "name": "Away",
                         "actions": {"on_turn_on": [{"action": "output", "boneio_output": "lamp"}]}}],
    )

    assert seen == [("away", True), ("IN_01", True)]


def test_output_groups_are_built_after_the_remote_outputs_they_may_hold(monkeypatch):
    order: list[str] = []
    for name, value in vars(manager_module).items():
        if (
            inspect.isclass(value)
            and value.__module__.startswith("boneio")
            and value not in (Manager, RemoteOutputBase, RemoteCoverOutput)
            and not issubclass(value, BaseException)
        ):
            monkeypatch.setattr(manager_module, name, MagicMock(name=name))
    outputs = MagicMock(name="outputs")
    outputs._configure_output_groups.side_effect = lambda _errors: order.append("groups")
    monkeypatch.setattr(manager_module, "OutputManager", MagicMock(return_value=outputs))
    monkeypatch.setattr(Manager, "register_remote_outputs", lambda self: order.append("remote"))

    config_helper = MagicMock()
    config_helper.topic_prefix = "boneio/test"
    Manager(
        message_bus=MagicMock(),
        event_bus=MagicMock(),
        state_manager=StateManager(),
        config_helper=config_helper,
        config_file_path="/nonexistent/config.yaml",
    )

    assert order == ["remote", "groups"]


def test_a_remote_output_an_output_reload_drops_for_a_local_id_stops_following_its_device():
    """A local output added under a remote entry's id wins on an output
    reload; the remote one is dropped as it is at startup, and like any
    removed remote output it refuses to turn on and leaves its device."""
    from boneio.core.manager.outputs import OutputManager
    from boneio.core.remote.zigbee2mqtt import Zigbee2MQTTDevice

    outputs = OutputManager.__new__(OutputManager)
    outputs._manager = MagicMock()
    outputs._interlock_manager = MagicMock()
    outputs.grouped_outputs_by_expander = {}
    remote = RemoteOutputBase.__new__(RemoteOutputBase)
    remote.unregistered = False
    remote._output_id = "0xa/state"
    remote._output_type = "switch"
    remote._interlock_groups = []
    remote._remote_devices_ref = MagicMock()
    device = MagicMock(spec=Zigbee2MQTTDevice)
    remote._device_manager = device
    outputs._outputs = {"lampa": remote}
    local = MagicMock(output_type="none", adjustable_duration_enabled=False)
    outputs._configure_relay = MagicMock(return_value=local)
    outputs._delayed_send_state = MagicMock()

    outputs._initialize_outputs([{"id": "lampa", "boneio_output": "out_01"}], reload_config=True)

    assert outputs._outputs["lampa"] is local
    assert remote.unregistered is True and remote._remote_devices_ref is None
    device.unregister_output_callback.assert_called_once_with("0xa/state", remote.on_remote_state_change)
    device.unregister_availability_callback.assert_called_once_with("0xa/state", remote.on_device_availability_change)


def test_the_pairings_of_other_controllers_are_kept_beside_the_configuration(monkeypatch, tmp_path):
    for name, value in vars(manager_module).items():
        if (
            inspect.isclass(value)
            and value.__module__.startswith("boneio")
            and value not in (Manager, RemoteDeviceManager, ControllerStore)
            and not issubclass(value, BaseException)
        ):
            monkeypatch.setattr(manager_module, name, MagicMock(name=name))
    config_helper = MagicMock()
    config_helper.topic_prefix = "boneio/test"
    config_helper.get_config.return_value = {}
    manager = Manager(
        message_bus=MagicMock(),
        event_bus=MagicMock(),
        state_manager=StateManager(),
        config_helper=config_helper,
        config_file_path=str(tmp_path / "config.yaml"),
    )
    key = {"id": "k", "secret": "s", "created_at": "", "expires_at": ""}
    manager.remote_devices.controllers.put(PairedController("blk_a", "pinned", None, key, {}))
    assert ControllerStore(tmp_path / "controllers.json").get("blk_a").key == key

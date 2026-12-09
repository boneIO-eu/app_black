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
from boneio.core.manager.virtual_switches import VirtualSwitchManager


class StateManager:
    def get(self, attr_type, attr, default_value=None):
        return default_value

    def save_attribute(self, attr_type, attribute, value):
        pass


def test_remote_outputs_are_registered_before_any_action_is_parsed(monkeypatch):
    seen: list[tuple[str, bool]] = []

    class Inputs:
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
    outputs._configure_output_groups.side_effect = lambda: order.append("groups")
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

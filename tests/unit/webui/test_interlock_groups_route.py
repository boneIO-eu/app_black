"""The interlock groups the output editor offers: the running ones and the file's, read off the event loop."""

from __future__ import annotations

import threading
from types import SimpleNamespace

from boneio.webui.routes import config_discovery


def _state(groups: list[str]) -> SimpleNamespace:
    interlocks = SimpleNamespace(get_all_groups=lambda: groups)
    manager = SimpleNamespace(outputs=SimpleNamespace(_interlock_manager=interlocks))
    return SimpleNamespace(manager=manager, yaml_config_file="/config/config.yaml")


async def test_groups_merge_the_running_ones_with_the_file(monkeypatch):
    loop_thread = threading.get_ident()
    seen: dict[str, int] = {}

    def load(config_file):
        seen["thread"] = threading.get_ident()
        assert config_file == "/config/config.yaml"
        return {
            "output": [{"interlock_group": ["blinds", ""]}, {"interlock_group": "gate"}, {}],
            "remote_outputs": [{"interlock_group": "pump"}],
        }

    monkeypatch.setattr(config_discovery, "_get_app_state", lambda: _state(["running"]))
    monkeypatch.setattr(config_discovery, "load_config_from_file", load)

    assert await config_discovery.get_interlock_groups() == {"groups": ["blinds", "gate", "pump", "running"]}
    # A full validation after a save takes seconds on a BeagleBone: never on the loop.
    assert seen["thread"] != loop_thread


async def test_a_file_that_does_not_load_leaves_the_running_groups(monkeypatch):
    def load(config_file):
        raise ValueError("broken")

    monkeypatch.setattr(config_discovery, "_get_app_state", lambda: _state(["running"]))
    monkeypatch.setattr(config_discovery, "load_config_from_file", load)

    assert await config_discovery.get_interlock_groups() == {"groups": ["running"]}

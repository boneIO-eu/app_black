"""The config routes must mask secrets and take the mask back (F-03)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from boneio.core.config.secret_masking import MASK
from boneio.core.config.yaml_util import load_yaml_file
from boneio.webui.routes import config_core


@pytest.fixture
def config_state(tmp_path):
    """Point the config routes at a throwaway config with a real password."""
    config_file = tmp_path / "config.yaml"
    config_file.write_text("web:\n  port: 8090\n", encoding="utf-8")

    stored = {
        "mqtt": {"host": "localhost", "username": "boneio", "password": "boneio123"},
        "web": {"port": 8090},
    }

    state = MagicMock()
    state.yaml_config_file = str(config_file)
    state.manager.config_helper.get_config.return_value = stored
    config_core.set_app_state(state)

    config_core._config_cache["data"] = stored
    state.manager.config_helper.get_config.return_value = config_core._config_cache["data"]
    yield stored
    config_core._config_cache["data"] = None
    config_core._config_cache["stamp"] = None


@pytest.mark.asyncio
async def test_get_config_masks_the_mqtt_password(config_state):
    """The pentest read this value straight out of the response."""
    body = await config_core.get_parsed_config()
    assert body["config"]["mqtt"]["password"] == MASK


@pytest.mark.asyncio
async def test_get_config_leaves_the_cache_intact(config_state):
    """The cache is shared with the rest of the process, which needs the real
    value — masking it in place would lose it."""
    await config_core.get_parsed_config()
    assert config_core._config_cache["data"]["mqtt"]["password"] == "boneio123"
    assert config_state["mqtt"]["password"] == "boneio123"


@pytest.mark.asyncio
async def test_get_config_keeps_non_secrets(config_state):
    body = await config_core.get_parsed_config()
    assert body["config"]["mqtt"]["host"] == "localhost"
    assert body["config"]["mqtt"]["username"] == "boneio"


@pytest.fixture
def device(tmp_path):
    """A controller whose config the routes read from the file, as when nothing is cached."""
    state = MagicMock()
    state.yaml_config_file = str(tmp_path / "config.yaml")
    state.manager.config_helper.get_config.side_effect = RuntimeError("not loaded")
    state.manager.config_helper.config_in_memory = False
    state.manager.reload_config = AsyncMock(return_value={"status": "success"})
    config_core.set_app_state(state)
    config_core._config_cache["data"] = None
    config_core._config_cache["stamp"] = None
    yield tmp_path
    config_core._config_cache["data"] = None
    config_core._config_cache["stamp"] = None


@pytest.mark.parametrize("stored", ["password: boneio123", "password: !secret mqtt_pass"])
@pytest.mark.asyncio
async def test_a_save_after_the_cache_was_emptied_keeps_the_masked_password(device, stored):
    """Something else saved between the panel reading the section and writing it back."""
    config_file = device / "config.yaml"
    config_file.write_text(
        "web:\n  port: 8090\nmqtt:\n  host: localhost\n  username: boneio\n  " + stored
        + "\n  ha_discovery:\n    enabled: true\n", encoding="utf-8")
    (device / "secrets.yaml").write_text("mqtt_pass: boneio123\n", encoding="utf-8")

    shown = (await config_core.get_parsed_config())["config"]["mqtt"]
    assert shown["password"] == MASK
    config_core.invalidate_config_cache()
    assert config_core._config_cache["data"] is None
    await config_core.update_section_content("mqtt", {**shown, "ha_discovery": {"enabled": False}})

    written = config_file.read_text(encoding="utf-8") + (device / "secrets.yaml").read_text(encoding="utf-8")
    assert MASK not in written
    saved = load_yaml_file(str(config_file))["mqtt"]
    assert saved["password"] == "boneio123"
    assert saved["ha_discovery"] == {"enabled": False}
    if "!secret" in stored:
        assert "password: !secret mqtt_pass" in config_file.read_text(encoding="utf-8")

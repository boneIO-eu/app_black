"""Renaming an area re-announces the entities that carry one, and nothing else."""

from __future__ import annotations

import sys
from datetime import datetime
from types import SimpleNamespace
from functools import partial
from unittest.mock import AsyncMock, MagicMock

mock_gpiod = MagicMock()
sys.modules.setdefault("gpiod", mock_gpiod)
sys.modules.setdefault("gpiod.line", mock_gpiod.line)

from boneio.core.config.config_helper import ConfigHelper
from boneio.core.manager.manager import Manager
from boneio.core.manager.outputs import OutputManager
from boneio.modbus.coordinator import ModbusCoordinator

_AREA_CARRIERS = ("outputs", "inputs", "covers", "sensors", "templates", "irrigation", "modbus")


def _reloads(fake) -> None:
    """The parts of a manager that run a section's reload and keep what failed."""
    fake._reload_reasons = {}
    fake._reload_section = partial(Manager._reload_section, fake)
    fake._with_left_out = partial(Manager._with_left_out, fake)
    fake._reasons_by_section = Manager._reasons_by_section


async def test_reloading_areas_reannounces():
    fake = MagicMock()
    fake.refresh_area_discovery = AsyncMock()
    fake._publish_discovery_for_sections = AsyncMock()
    fake._config_helper.reload_config.return_value = {"areas": [{"id": "salon", "name": "Salon 2"}]}

    _reloads(fake)
    result = await Manager._reload_config_locked(fake, ["areas"])

    assert result["status"] == "success"
    fake.refresh_area_discovery.assert_awaited_once()


async def test_refreshing_areas_reannounces_only_what_carries_an_area():
    fake = MagicMock()
    for name in (*_AREA_CARRIERS, "update_manager", "security_alert", "display"):
        getattr(fake, name).send_ha_autodiscovery = AsyncMock()

    await Manager.refresh_area_discovery(fake)

    for name in _AREA_CARRIERS:
        getattr(fake, name).send_ha_autodiscovery.assert_awaited_once()
    fake.virtual_switches.publish_discovery.assert_called_once()
    for name in ("update_manager", "security_alert", "display"):
        getattr(fake, name).send_ha_autodiscovery.assert_not_awaited()


async def test_startup_discovery_leaves_modbus_to_its_coordinators():
    fake = MagicMock()
    for name in ("outputs", "inputs", "covers", "sensors", "modbus", "display", "update_manager",
                 "security_alert", "supply_monitor", "overheat_monitor", "templates", "irrigation"):
        getattr(fake, name).send_ha_autodiscovery = AsyncMock()

    await Manager.send_all_ha_autodiscovery(fake)

    fake.modbus.send_ha_autodiscovery.assert_not_awaited()


async def test_a_renamed_area_reaches_the_device_name():
    helper = ConfigHelper(name="black", serial_override="blk0001")
    helper.set_areas([{"id": "salon", "name": "Salon"}])
    manager = SimpleNamespace(_config_helper=helper, publish_ha_discovery=MagicMock())
    outputs = OutputManager.__new__(OutputManager)
    outputs._manager = manager
    outputs._ha_topics = set()
    outputs._outputs = {
        "out1": SimpleNamespace(output_type="switch", name="Out 1", area="salon", adjustable_duration_enabled=False),
    }
    outputs._configured_output_groups = {}

    helper.set_areas([{"id": "salon", "name": "Salon 2"}])
    await outputs.send_ha_autodiscovery()

    published = {c.kwargs["id"]: c.kwargs["payload"] for c in manager.publish_ha_discovery.call_args_list}
    assert published["out1"]["device"]["name"] == "black - Salon 2"


async def test_modbus_resends_only_what_it_has_announced():
    c = SimpleNamespace(_discovery_sent=False, _send_discovery_for_all_registers=MagicMock(return_value="t"))
    await ModbusCoordinator.send_ha_autodiscovery(c)
    c._send_discovery_for_all_registers.assert_not_called()

    c._discovery_sent = datetime(2026, 12, 11)
    await ModbusCoordinator.send_ha_autodiscovery(c)
    assert c._discovery_sent == "t"


async def test_reloading_the_client_permissions_is_a_quiet_no_op(caplog):
    fake = MagicMock()
    fake._publish_discovery_for_sections = AsyncMock()
    fake._config_helper.reload_config.return_value = {}

    _reloads(fake)
    result = await Manager._reload_config_locked(fake, ["client_permissions"])

    assert result["reloaded_sections"] == ["client_permissions"]
    assert "Unknown reload section" not in caplog.text

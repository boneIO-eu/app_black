"""Automations run whether or not the broker is there when the controller starts."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from boneio.core.manager.manager import Manager
from boneio.runner import start_automations_if_offline


def _manager() -> SimpleNamespace:
    return SimpleNamespace(start_automations=AsyncMock(), resend_states=AsyncMock())


async def test_automations_start_when_the_broker_is_not_there():
    manager = _manager()
    assert await start_automations_if_offline(manager, SimpleNamespace(state=False)) is True
    manager.start_automations.assert_awaited_once()
    manager.resend_states.assert_awaited_once()


async def test_a_connected_broker_already_started_them():
    manager = _manager()
    assert await start_automations_if_offline(manager, SimpleNamespace(state=True)) is False
    manager.start_automations.assert_not_awaited()
    manager.resend_states.assert_not_awaited()


async def test_starting_automations_starts_templates_then_irrigation():
    fake = MagicMock()
    fake.templates.start = AsyncMock()
    fake.irrigation.reconnect = AsyncMock()
    await Manager.start_automations(fake)
    fake.templates.start.assert_awaited_once()
    fake.irrigation.reconnect.assert_awaited_once()

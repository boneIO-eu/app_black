"""The panel's cover buttons and sliders on a cover of another device: the device gets the command."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from boneio.components.cover.remote import RemoteCoverOutput
from boneio.core.manager.manager import Manager
from boneio.models.actions import CoverAction, CoverPosition, CoverTilt
from boneio.webui.routes import covers as routes


@pytest.fixture
def manager():
    cover = RemoteCoverOutput(id="far_blind", name="Far", device_id="dev", cover_id="blind",
                              remote_source="esphome_api", event_bus=MagicMock(), kind="venetian")
    manager = Manager.__new__(Manager)
    manager._pending_tilt_restores = {}
    manager.covers = SimpleNamespace(get_controllable={"far_blind": cover}.get)
    manager.remote_devices = SimpleNamespace(control_cover=AsyncMock(return_value=True))
    return manager


@pytest.mark.parametrize("action", ["open", "close", "stop", "toggle"])
async def test_a_button_reaches_the_device(manager, action):
    await routes.cover_action("far_blind", CoverAction(action=action), manager)
    manager.remote_devices.control_cover.assert_awaited_once_with(
        device_id="dev", cover_id="blind", action=action.upper())


async def test_the_sliders_reach_the_device(manager):
    await routes.set_cover_position("far_blind", CoverPosition(position=35), manager)
    await routes.set_cover_tilt("far_blind", CoverTilt(tilt=60), manager)
    sent = [call.kwargs for call in manager.remote_devices.control_cover.await_args_list]
    assert sent == [
        {"device_id": "dev", "cover_id": "blind", "action": "SET_POSITION", "position": 35},
        {"device_id": "dev", "cover_id": "blind", "action": "TILT", "tilt_position": 60},
    ]

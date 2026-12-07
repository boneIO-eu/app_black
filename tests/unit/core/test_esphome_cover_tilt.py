"""Tilt commands a boneIO action sends to an ESPHome cover."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from boneio.core.remote import esphome
from boneio.core.remote.esphome import ESPHomeRemoteDevice


def _device(tilt: float | None = 0.5) -> ESPHomeRemoteDevice:
    device = ESPHomeRemoteDevice(id="esp", name="ESP", host="esp.local")
    device._client = MagicMock()
    device.connect = AsyncMock(return_value=True)  # type: ignore[method-assign]
    device._get_entity_key = MagicMock(return_value=7)  # type: ignore[method-assign]
    device._get_entity_device_id = MagicMock(return_value=0)  # type: ignore[method-assign]
    device._cover_states["blind"] = {"tilt": tilt, "current_operation": 0}
    return device


@pytest.fixture(autouse=True)
def _api_available():
    with patch.object(esphome, "ESPHOME_API_AVAILABLE", True):
        yield


@pytest.mark.parametrize(("action", "tilt"), [("TILT_OPEN", 1.0), ("tilt_close", 0.0)])
async def test_tilt_open_and_close_turn_the_slats_all_the_way(action, tilt):
    device = _device()
    assert await device.control_cover("blind", action)
    device._client.cover_command.assert_called_once_with(7, tilt=tilt, device_id=0)

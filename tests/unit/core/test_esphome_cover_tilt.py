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


@pytest.mark.parametrize(("action", "step", "tilt"), [
    ("TILT_STEP_OPEN", None, 0.6), ("TILT_STEP_CLOSE", 20, 0.3), ("TILT_STEP_OPEN", 80, 1.0),
])
async def test_a_tilt_step_turns_the_slats_from_where_they_are(action, step, tilt):
    device = _device(tilt=0.5)
    assert await device.control_cover("blind", action, tilt_step=step)
    (key,), kwargs = device._client.cover_command.call_args
    assert kwargs["tilt"] == pytest.approx(tilt)


async def test_a_tilt_step_waits_for_the_cover_to_report_its_tilt():
    device = _device(tilt=None)
    assert not await device.control_cover("blind", "TILT_STEP_OPEN")
    device._client.cover_command.assert_not_called()


@pytest.mark.parametrize(("kwargs", "value"), [({}, 10), ({"tilt_step": 15}, 15)])
def test_a_tilt_step_goes_over_can_with_its_step(kwargs, value):
    from boneio.core.remote.can import cover_command
    from boneio.hardware.can.client import COVER_COMMANDS

    node = MagicMock(description=None)
    assert cover_command(node, "3", "tilt_step_close", **kwargs) == (3, COVER_COMMANDS.index("TILT_STEP_CLOSE"), value)

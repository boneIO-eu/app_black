"""A cover action on a remote cover sends what remote_cover sends.

The cover action reaches an entry of ``remote_outputs`` with ``output_type:
cover`` the way ``remote_cover`` reaches the device directly: the command,
its filtered ``data`` and ``restore_tilt`` go to ``RemoteDeviceManager`` with
the entry's device and cover id. A local cover still runs its own method.
"""

from __future__ import annotations

import asyncio
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

mock_gpiod = MagicMock()
sys.modules.setdefault("gpiod", mock_gpiod)
sys.modules.setdefault("gpiod.line", mock_gpiod.line)

from boneio.components.cover.remote import RemoteCoverOutput  # noqa: E402
from boneio.core.manager.manager import Manager  # noqa: E402


def _remote_cover() -> RemoteCoverOutput:
    return RemoteCoverOutput(id="blind", name="Blind", device_id="esp", cover_id="cover_1",
                             remote_source="esphome_api", event_bus=MagicMock())


def _manager(cover) -> tuple[Manager, MagicMock]:
    remote_devices = MagicMock()
    remote_devices.control_cover = AsyncMock(return_value=True)
    remote_devices.get_cover_state.return_value = {"tilt": 0.4}
    manager = Manager.__new__(Manager)
    manager.sun = None
    manager.covers = MagicMock()
    manager.covers.get_cover.side_effect = lambda i: cover if i == "blind" else None
    manager.remote_devices = remote_devices
    manager._pending_tilt_restores = {}
    manager._restore_remote_tilt = AsyncMock()
    return manager, remote_devices


async def _run(manager: Manager, action: dict) -> None:
    for idx, definition in enumerate(manager.parse_actions("in_01", {"single": [action]})["single"]):
        await manager._execute_single_action(definition, idx)
    await asyncio.sleep(0)


@pytest.mark.parametrize(("command", "data"), [
    ("OPEN", {}), ("CLOSE", {}), ("STOP", {}), ("TOGGLE", {}),
    ("SET_POSITION", {"position": 40}),
    ("OPEN", {"position": 40}),  # left behind in data: filtered out for OPEN
])
async def test_cover_action_on_remote_cover_sends_what_remote_cover_sends(command: str, data: dict) -> None:
    legacy, legacy_devices = _manager(_remote_cover())
    await _run(legacy, {"action": "remote_cover", "remote_device": "esp", "cover_id": "cover_1",
                        "action_cover": command, "data": data})

    manager, remote_devices = _manager(_remote_cover())
    await _run(manager, {"action": "cover", "boneio_cover": "blind", "action_cover": command, "data": data})

    remote_devices.control_cover.assert_awaited_once()
    assert remote_devices.control_cover.call_args == legacy_devices.control_cover.call_args
    assert remote_devices.control_cover.call_args.kwargs["device_id"] == "esp"
    assert remote_devices.control_cover.call_args.kwargs["cover_id"] == "cover_1"


async def test_cover_action_on_remote_cover_restores_tilt() -> None:
    manager, remote_devices = _manager(_remote_cover())

    await _run(manager, {"action": "cover", "boneio_cover": "blind", "action_cover": "CLOSE", "restore_tilt": True})

    remote_devices.get_cover_state.assert_called_once_with("esp", "cover_1")
    manager._restore_remote_tilt.assert_called_once_with("esp", "cover_1", 40)


async def test_cover_action_on_local_cover_runs_its_method() -> None:
    cover = MagicMock()
    cover.open = AsyncMock()
    manager, remote_devices = _manager(cover)

    await _run(manager, {"action": "cover", "boneio_cover": "blind", "action_cover": "OPEN"})

    cover.open.assert_awaited_once_with()
    remote_devices.control_cover.assert_not_called()

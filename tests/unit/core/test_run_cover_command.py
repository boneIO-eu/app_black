"""``Manager.run_cover_command``: one way to run a cover command, local or remote."""

from __future__ import annotations

import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

mock_gpiod = MagicMock()
sys.modules.setdefault("gpiod", mock_gpiod)
sys.modules.setdefault("gpiod.line", mock_gpiod.line)

from boneio.components.cover.remote import RemoteCoverOutput  # noqa: E402
from boneio.core.manager.manager import Manager  # noqa: E402


def _manager() -> Manager:
    manager = Manager.__new__(Manager)
    manager.remote_devices = MagicMock()
    manager.remote_devices.control_cover = AsyncMock(return_value=True)
    manager.remote_devices.get_cover_state.return_value = {"tilt": 0.4}
    manager._pending_tilt_restores = {}
    manager._restore_remote_tilt = AsyncMock()
    return manager


def _remote() -> RemoteCoverOutput:
    return RemoteCoverOutput(id="blind", name="Blind", device_id="esp", cover_id="c1",
                             remote_source="esphome_api", event_bus=MagicMock())


async def test_local_set_position_filters_data() -> None:
    cover = MagicMock(is_group=False)
    cover.set_cover_position = AsyncMock()
    await _manager().run_cover_command(cover, "SET_POSITION", {"position": 50, "tilt_position": 3}, False)
    cover.set_cover_position.assert_awaited_once_with(position=50)


async def test_local_flags_cleared_after_error() -> None:
    cover = MagicMock(is_group=False)
    cover.open = AsyncMock(side_effect=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        await _manager().run_cover_command(cover, "OPEN", {}, True)
    assert cover._from_action is False
    assert cover._action_tilt_restore is False


async def test_local_none_leaves_flags_untouched() -> None:
    seen: list = []

    class Cover:
        is_group = False

        async def open(self) -> None:
            seen.append(self.__dict__.copy())

    cover = Cover()
    await _manager().run_cover_command(cover, "OPEN", {}, None)
    assert seen == [{}]
    assert "_from_action" not in cover.__dict__


@pytest.mark.parametrize("restore", [True, False])
async def test_local_flags_set_during_action_call(restore: bool) -> None:
    seen: list = []

    class Cover:
        is_group = False

        async def open(self) -> None:
            seen.append(self.__dict__.copy())

    cover = Cover()
    await _manager().run_cover_command(cover, "OPEN", {}, restore)
    assert seen == [{"_from_action": True, "_action_tilt_restore": restore}]
    assert cover._from_action is False


async def test_remote_goes_to_control_cover() -> None:
    manager = _manager()
    await manager.run_cover_command(_remote(), "OPEN", {"position": 40}, None)
    manager.remote_devices.control_cover.assert_awaited_once_with(
        device_id="esp", cover_id="c1", action="OPEN")
    manager.remote_devices.get_cover_state.assert_not_called()


async def test_remote_restore_tilt_flag_passed() -> None:
    manager = _manager()
    await manager.run_cover_command(_remote(), "CLOSE", {}, True)
    manager.remote_devices.get_cover_state.assert_called_once_with("esp", "c1")
    manager._restore_remote_tilt.assert_called_once_with("esp", "c1", 40)


async def test_unknown_action_is_ignored() -> None:
    manager = _manager()
    cover = MagicMock(is_group=False)
    await manager.run_cover_command(cover, "NOPE", {}, False)
    await manager.run_cover_command(_remote(), "NOPE", {}, False)
    manager.remote_devices.control_cover.assert_not_called()


@pytest.mark.parametrize("restore", [False, None])
async def test_group_delegates_to_run(restore) -> None:
    group = MagicMock(is_group=True)
    group.run = AsyncMock()
    await _manager().run_cover_command(group, "CLOSE", {}, restore)
    group.run.assert_awaited_once_with("CLOSE", {}, restore)


@pytest.mark.parametrize("restore", [True, False])
async def test_input_action_passes_restore_tilt_to_local_cover(restore: bool) -> None:
    seen: list = []

    class Cover:
        is_group = False
        name = "Blind"

        async def close(self) -> None:
            seen.append(self.__dict__.copy())

    cover = Cover()
    manager = _manager()
    manager.sun = None
    manager.covers = MagicMock()
    manager.covers.get_controllable.side_effect = lambda i: cover if i == "blind" else None
    action = {"action": "cover", "boneio_cover": "blind", "action_cover": "CLOSE", "restore_tilt": restore}
    for idx, definition in enumerate(manager.parse_actions("in_01", {"single": [action]})["single"]):
        await manager._execute_single_action(definition, idx)
    assert seen == [{"_from_action": True, "_action_tilt_restore": restore}]

"""A restart of boneIO does not bring down a CAN interface that is already as it should be."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from boneio.hardware.can import interface


def _link(*, flags=("NOARP", "UP", "LOWER_UP", "ECHO"), state="ERROR-ACTIVE", bitrate=125000, tx=0, rx=0) -> dict:
    return {
        "ifname": "can0",
        "flags": list(flags),
        "linkinfo": {
            "info_kind": "can",
            "info_data": {
                "state": state,
                "berr_counter": {"tx": tx, "rx": rx},
                "bittiming": {"bitrate": bitrate},
            },
        },
    }


@pytest.fixture
def bring_up(monkeypatch):
    """The privileged bring-up, recorded instead of run."""
    monkeypatch.setattr(interface, "interface_exists", lambda channel: True)
    helper = AsyncMock(return_value=(True, ""))
    monkeypatch.setattr(interface, "_helper_or_none", helper)
    return helper


async def test_a_healthy_interface_at_the_same_bitrate_is_left_alone(monkeypatch, bring_up):
    monkeypatch.setattr(interface, "_link_details", AsyncMock(return_value=_link()))

    assert await interface.setup_can_interface("can0", 125000) is True

    bring_up.assert_not_awaited()


@pytest.mark.parametrize(
    "link",
    [
        _link(flags=("NOARP", "ECHO")),  # down
        _link(flags=("NOARP", "UP", "ECHO")),  # up, no carrier: bus-off
        _link(state="ERROR-PASSIVE"),
        _link(state="BUS-OFF"),
        _link(bitrate=250000),
        _link(tx=8),
        _link(rx=1),
        {"ifname": "can0", "flags": ["UP", "LOWER_UP"]},  # not what ip says about a CAN interface
    ],
)
async def test_anything_else_gets_the_full_bring_up(monkeypatch, bring_up, link):
    monkeypatch.setattr(interface, "_link_details", AsyncMock(return_value=link))

    assert await interface.setup_can_interface("can0", 125000) is True

    bring_up.assert_awaited_once_with("can-up", "can0", "125000")


async def test_an_ip_command_that_fails_gets_the_full_bring_up(monkeypatch, bring_up):
    monkeypatch.setattr(interface, "_link_details", AsyncMock(side_effect=OSError("no ip")))

    assert await interface.setup_can_interface("can0", 125000) is True

    bring_up.assert_awaited_once_with("can-up", "can0", "125000")


@pytest.mark.parametrize("returncode", [0, 1])
async def test_cold_can_start_uses_one_validated_operation(monkeypatch, tmp_path, returncode):
    from subprocess import CompletedProcess
    from unittest.mock import Mock

    from boneio.core import system_ops

    helper = tmp_path / "boneio-system"
    helper.touch()
    monkeypatch.setattr(system_ops, "HELPER_PATH", str(helper))
    monkeypatch.setattr(system_ops, "_available", None)
    execute = Mock(return_value=CompletedProcess([], returncode, "", ""))
    monkeypatch.setattr(system_ops.subprocess, "run", execute)
    monkeypatch.setattr(interface, "interface_exists", lambda channel: True)
    monkeypatch.setattr(interface, "_link_details", AsyncMock(return_value=_link(flags=())))
    legacy = AsyncMock()
    monkeypatch.setattr(interface, "_run_sudo_ip", legacy)

    assert await interface.setup_can_interface("can0", 125000) is (returncode == 0)
    legacy.assert_not_awaited()
    if returncode == 0:
        assert system_ops.helper_available()
    else:
        assert system_ops._available is None
    assert execute.call_count == 1
    assert execute.call_args.args[0] == ["sudo", "-n", str(helper), "can-up", "can0", "125000"]


async def test_only_a_missing_helper_allows_legacy_can_setup(monkeypatch, tmp_path):
    from boneio.core import system_ops

    helper = tmp_path / "boneio-system"
    monkeypatch.setattr(system_ops, "HELPER_PATH", str(helper))
    assert await interface._helper_or_none("can-up", "can0", "125000") is None
    failed = system_ops.Result(1, "", "timed out")
    helper.touch()
    monkeypatch.setattr(system_ops, "_run", lambda *args: failed)
    assert await interface._helper_or_none("can-up", "can0", "125000") == (False, "timed out")

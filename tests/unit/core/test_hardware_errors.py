"""The hardware errors the panel lists are those of what does not work now, each once."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.unit.core.test_output_auto_off_reload import controller, entry  # noqa: F401

from boneio.core.manager.display import DisplayManager

EXPANDER = {"type": "expander", "id": "mcp9", "message": "Can't connect to mcp"}


@pytest.fixture
def listed(controller):  # noqa: F811
    controller.outputs._manager._hardware_errors = [dict(EXPANDER)]
    return lambda: [(e["type"], e["id"]) for e in controller.outputs._manager._hardware_errors]


async def test_an_output_without_its_expander_is_listed_once_however_often_it_is_reloaded(controller, listed):  # noqa: F811
    controller.start(entry("stairs"), entry("lamp", 1, mcp_id="mcp9"))
    for _ in range(2):
        with pytest.raises(RuntimeError, match="its expander is not available"):
            await controller.reload(entry("stairs"), entry("lamp", 1, mcp_id="mcp9"))
        assert listed() == [("expander", "mcp9"), ("output", "lamp")]


@pytest.mark.parametrize("now", [[entry("lamp", 1)], [entry("stairs")]], ids=["moved", "removed"])
async def test_an_output_that_works_or_is_gone_is_listed_no_more(controller, listed, now):  # noqa: F811
    controller.start(entry("stairs"), entry("lamp", 1, mcp_id="mcp9"))
    assert ("output", "lamp") in listed()
    await controller.reload(*now)
    assert listed() == [("expander", "mcp9")]


async def test_an_output_that_goes_on_as_before_is_not_listed(controller, listed):  # noqa: F811
    controller.start(entry("lamp"))
    with pytest.raises(RuntimeError, match="its expander is not available"):
        await controller.reload(entry("lamp", mcp_id="mcp9"))
    assert controller.outputs.get_output("lamp") is not None
    assert listed() == [("expander", "mcp9")]


@pytest.mark.parametrize(("oled", "left"), [({"enabled": False}, []), (None, []), ({"enabled": True}, ["display"])])
def test_a_display_that_is_turned_off_is_not_listed(oled, left):
    display = DisplayManager.__new__(DisplayManager)
    display._oled = None
    display._manager = SimpleNamespace(
        _hardware_errors=[{"type": "display", "id": "oled"}],
        _config_helper=SimpleNamespace(get_config=lambda: {"oled": oled}),
    )
    try:
        display.reload_oled()
    except ValueError as err:
        assert "is not running" in str(err)
    assert [e["type"] for e in display._manager._hardware_errors] == left

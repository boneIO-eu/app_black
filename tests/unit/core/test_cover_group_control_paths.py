"""Every place that controls a cover also reaches a cover group."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

mock_gpiod = MagicMock()
sys.modules.setdefault("gpiod", mock_gpiod)
sys.modules.setdefault("gpiod.line", mock_gpiod.line)

from boneio.core.manager.manager import Manager  # noqa: E402
from boneio.core.manager.covers import CoverManager  # noqa: E402
from boneio.core.utils.conditions import check_single_condition  # noqa: E402
from boneio.webui.action_validation import target_check, unknown_cover_group_members  # noqa: E402
from boneio.webui.routes import config_core, covers as covers_route  # noqa: E402
from boneio.models.actions import CoverAction, CoverPosition, CoverTilt  # noqa: E402


def _group(**kw):
    group = MagicMock(is_group=True, is_remote=False, kind="venetian", is_open=True, area=None, show_in_ha=False)
    for name in ("open", "close", "stop", "set_cover_position", "set_tilt", "run"):
        setattr(group, name, AsyncMock())
    for key, value in kw.items():
        setattr(group, key, value)
    return group


def _manager(group, cover_id="parter"):
    manager = Manager.__new__(Manager)
    manager.sun = None
    manager.covers = MagicMock()
    manager.covers.get_cover.return_value = None  # a group is never a cover
    manager.covers.get_controllable.side_effect = lambda i: group if i == cover_id else None
    return manager


async def test_panel_set_position_on_group():
    group = _group()
    await covers_route.set_cover_position("parter", CoverPosition(position=50), _manager(group))
    group.set_cover_position.assert_awaited_once_with(50)


async def test_panel_action_and_tilt_on_group():
    group = _group()
    manager = _manager(group)
    await covers_route.cover_action("parter", CoverAction(action="open"), manager)
    await covers_route.set_cover_tilt("parter", CoverTilt(tilt=30), manager)
    group.open.assert_awaited_once_with()
    group.set_tilt.assert_awaited_once_with(30)


async def test_mqtt_pos_on_group():
    group = _group()
    manager = _manager(group)
    manager._config_helper = SimpleNamespace(
        ha_discovery_prefix="ha", receive_boneio_autodiscovery=False, cmd_topic_prefix="boneio/cmd/"
    )
    await manager.receive_message("boneio/cmd/cover/parter/pos", "40")
    group.set_cover_position.assert_awaited_once_with(40)


async def test_input_action_targets_group():
    group = _group()
    manager = _manager(group)
    manager.run_cover_command = AsyncMock()
    definition = {"action": "cover", "boneio_cover": "parter", "action_cover": "TOGGLE"}
    parsed = manager.parse_actions("in_01", {"single": [definition]})["single"]
    assert len(parsed) == 1
    await manager._execute_single_action(parsed[0], 0)
    manager.run_cover_command.assert_awaited_once_with(group, "TOGGLE", {}, False)


def test_action_validation_accepts_group_id():
    group = _group()
    manager = _manager(group)
    exists = target_check(manager)
    assert exists(("cover", "parter"))
    assert not exists(("cover", "nope"))


def test_condition_is_open_on_group():
    group = _group(is_open=True)
    manager = _manager(group)
    assert manager._resolve_entity_state("cover", "parter") is group
    condition = {"type": "state", "entity": "cover", "entity_id": "parter", "state": "is_open"}
    assert check_single_condition(condition, manager._resolve_entity_state, None) is True


def _cover_manager(group):
    manager = MagicMock()
    manager._config_helper.topic_prefix = "boneio"
    covers = CoverManager(manager=manager, cover_config=[])
    covers._groups["parter"] = group
    covers._group_specs["parter"] = (("a", "b"), "Parter", None, None, True)
    return covers


async def test_move_group_to_area_reannounces():
    group = _group()
    covers = _cover_manager(group)
    covers._remove_cover_ha_discovery = MagicMock()
    covers._announce_cover = MagicMock()
    await covers.move_to_area("parter", "salon")
    assert group.area == "salon"
    covers._remove_cover_ha_discovery.assert_called_once_with("parter")
    covers._announce_cover.assert_called_once_with("parter", group)


def test_area_item_finds_group():
    group = _group()
    assert _manager(group)._area_item("cover", "parter") is group


def test_validation_member_with_accents_and_stripped_group_id():
    manager = MagicMock()
    manager.covers.get_cover.side_effect = lambda key: object() if key in {"Zaluzja", "b"} else None
    # Covers are keyed without accents, so the accented id finds its member.
    assert unknown_cover_group_members([{"id": "g", "covers": ["Żaluzja", "b"]}], None, manager) == []
    # A group may not nest, whichever way its id is written.
    data = [{"id": "Żg", "covers": ["b", "Zaluzja"]}, {"id": "h", "covers": ["Zg"]}]
    errors = unknown_cover_group_members(data, None, manager)
    assert any(e.startswith("cover_group[1].covers[0]") for e in errors)
    # And it may not take the id of a cover.
    errors = unknown_cover_group_members([{"id": "Żaluzja", "covers": ["b"]}], None, manager)
    assert any(e.startswith("cover_group[0].id") for e in errors)


async def test_cover_id_equal_to_group_id_refused(monkeypatch):
    helper = SimpleNamespace(
        topic_prefix="boneio/x", ha_discovery_prefix="ha", get_section=lambda s: [{"id": "Parter", "covers": ["a"]}]
    )
    manager = SimpleNamespace(config_helper=helper, covers=MagicMock())
    monkeypatch.setattr(config_core, "_get_app_state", lambda: SimpleNamespace(manager=manager))
    errors = await config_core._section_errors("cover", [{"id": "Parter", "open_relay": "a", "close_relay": "b"}])
    assert any("cover[0].id" in e and "cover group" in e for e in errors)
    # Both are registered without accents, so those collide as well.
    stripped = await config_core._section_errors("cover", [{"id": "Pärter", "open_relay": "a", "close_relay": "b"}])
    assert any("cover group" in e for e in stripped)
    ok = await config_core._section_errors("cover", [{"id": "kuchnia", "open_relay": "a", "close_relay": "b"}])
    assert not any("cover group" in e for e in ok)


def test_area_entry_of_group_is_its_stripped_id():
    from boneio.core.native_api.areas import entry_id

    assert entry_id("cover_group", {"id": "Żaluzje parter", "covers": []}) == "Zaluzjeparter"


def test_native_area_of_a_group_is_saved_in_its_own_section():
    from boneio.webui.routes.native_api import _set_entry_area

    config = {"cover": [{"id": "a"}], "cover_group": [{"id": "Parter", "covers": ["a"]}]}
    assert _set_entry_area("cover", "Parter", "salon", config) == ("cover_group", None)
    assert config["cover_group"][0]["area"] == "salon" and "area" not in config["cover"][0]
    with pytest.raises(ValueError):
        _set_entry_area("cover", "nope", "salon", config)

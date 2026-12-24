"""Save-time check of the members of a cover group."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from boneio.webui.action_validation import unknown_cover_group_members
from boneio.webui.routes import config_core

KNOWN = {"a", "b", "black_x_kuchnia"}


def _manager():
    manager = MagicMock()
    manager.covers.get_cover.side_effect = lambda key: object() if key in KNOWN else None
    return manager


def test_unknown_member_reported():
    errors = unknown_cover_group_members([{"id": "g", "covers": ["a", "zz"]}], None, _manager())
    assert len(errors) == 1 and errors[0].startswith("cover_group[0].covers[1]: ")


def test_remote_member_accepted():
    assert unknown_cover_group_members([{"id": "g", "covers": ["a", "black_x_kuchnia"]}], None, _manager()) == []


def test_group_in_group_rejected():
    data = [{"id": "parter", "covers": ["a", "b"]}, {"id": "g2", "covers": ["parter", "a"]}]
    errors = unknown_cover_group_members(data, None, _manager())
    assert len(errors) == 1 and errors[0].startswith("cover_group[1].covers[0]: ")


def test_group_id_collides_with_cover():
    errors = unknown_cover_group_members([{"id": "a", "covers": ["b", "black_x_kuchnia"]}], None, _manager())
    assert len(errors) == 1 and errors[0].startswith("cover_group[0].id: ")


def test_stored_missing_member_passes():
    stored = [{"id": "g", "covers": ["a", "zz"]}]
    assert unknown_cover_group_members([{"id": "g", "covers": ["a", "zz"]}], stored, _manager()) == []


def test_stored_member_of_another_group_does_not_pass():
    stored = [{"id": "g1", "covers": ["a", "zz"]}]
    errors = unknown_cover_group_members([{"id": "g2", "covers": ["a", "zz"]}], stored, _manager())
    assert len(errors) == 1


@pytest.mark.asyncio
async def test_validate_route_reports_member(tmp_path):
    config_file = tmp_path / "config.yaml"
    config_file.write_text("cover_group: []\n", encoding="utf-8")
    state = MagicMock()
    state.yaml_config_file = str(config_file)
    state.manager = _manager()
    state.manager.reload_config = AsyncMock()
    config_core.set_app_state(state)
    boneio = {"config_version": 7, "name": "test", "version": 1.1, "device_type": "24x16A"}
    config_core._config_cache["data"] = {"boneio": boneio, "cover_group": []}
    state.manager.config_helper.get_config.return_value = config_core._config_cache["data"]
    try:
        result = await config_core.validate_section_content(
            "cover_group", [{"id": "g", "covers": ["a", "zz"]}]
        )
    finally:
        config_core._config_cache["data"] = None
        config_core._config_cache["stamp"] = None
    assert result["valid"] is False
    assert any("covers[1]" in e for e in result["errors"])

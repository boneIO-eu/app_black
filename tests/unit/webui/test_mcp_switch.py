"""The MCP server's switch: off by default, read on every request, never turned on by a failure."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from boneio.core.config import models
from boneio.core.config.sections import ACCESS_SECTIONS, PERSON_ONLY_SECTIONS
from boneio.webui.routes import mcp


def _helper(section, populated=True):
    return SimpleNamespace(cached_section=lambda name: section if name == "mcp" else None, config_in_memory=populated)


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.undo()  # the conftest turned the server on for route tests; this is the real check
    monkeypatch.setattr(mcp, "_last_enabled", False)
    return mcp.mcp_enabled


def test_off_by_default_and_a_person_only_access_section():
    assert models.load("mcp", {}) == {"enabled": False}
    assert "mcp" in ACCESS_SECTIONS and "mcp" in PERSON_ONLY_SECTIONS


def test_only_a_true_turns_it_on(enabled):
    assert enabled(_helper({"enabled": True})) is True
    assert enabled(_helper({"enabled": "yes"})) is False
    assert enabled(_helper(None)) is False


def test_a_failed_reload_keeps_the_last_value_and_starts_off(enabled):
    assert enabled(_helper(None, populated=False)) is False
    enabled(_helper({"enabled": True}))
    assert enabled(_helper(None, populated=False)) is True
    enabled(_helper({"enabled": False}))
    assert enabled(_helper({"enabled": True}, populated=False)) is False


def test_without_a_controller_it_stays_off(enabled):
    assert enabled(None) is False

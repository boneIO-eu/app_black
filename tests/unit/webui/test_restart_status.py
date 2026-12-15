"""The restart status route reports the flag the config routes set.

Settings asks this route on open, so a restart still pending from an earlier
save brings the banner back instead of being forgotten.
"""

from __future__ import annotations

from boneio.core.config.config_helper import ConfigHelper
from boneio.webui.routes import system


async def test_nothing_saved_needs_no_restart(monkeypatch):
    helper = ConfigHelper()
    monkeypatch.setattr(system, "_config_helper_getter", lambda: helper)

    assert await system.get_restart_status() == {"restart_required": False}


async def test_a_section_needing_a_restart_is_reported(monkeypatch):
    helper = ConfigHelper()
    helper.set_restart_required("mqtt")
    monkeypatch.setattr(system, "_config_helper_getter", lambda: helper)

    assert await system.get_restart_status() == {"restart_required": True}


async def test_no_config_helper_yet_reports_no_restart(monkeypatch):
    monkeypatch.setattr(system, "_config_helper_getter", None)

    assert await system.get_restart_status() == {"restart_required": False}


async def test_a_failing_getter_reports_no_restart(monkeypatch):
    def getter():
        raise AttributeError("config_helper")

    monkeypatch.setattr(system, "_config_helper_getter", getter)

    assert await system.get_restart_status() == {"restart_required": False}


def test_a_section_put_back_as_it_runs_needs_no_restart():
    helper = ConfigHelper()
    # Left out of the file, so it runs with its defaults: native API off.
    helper.set_restart_required("native_api", running=None)
    helper.set_restart_required("native_api", running={"enabled": True})  # a second change keeps the first
    assert not helper.back_as_running("native_api", {"enabled": True})
    assert helper.restart_required
    # Off spelled out is the default left out.
    assert helper.back_as_running("native_api", {"enabled": False})
    assert not helper.restart_required and helper.restart_required_sections == []


def test_another_section_still_waiting_keeps_the_restart():
    helper = ConfigHelper()
    helper.set_restart_required("native_api", running={"enabled": False})
    helper.set_restart_required("mqtt")  # not told how it runs: only a restart undoes it
    assert helper.back_as_running("native_api", {"enabled": False})
    assert helper.restart_required and helper.restart_required_sections == ["mqtt"]
    assert not helper.back_as_running("mqtt", None)

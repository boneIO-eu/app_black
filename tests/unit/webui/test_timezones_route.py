"""The timezone list comes from timedatectl once per process; a failure is asked again."""

from __future__ import annotations

import subprocess

import pytest
from fastapi import HTTPException

from boneio.webui.routes import system


@pytest.fixture
def timedatectl(monkeypatch):
    monkeypatch.setattr(system, "_timezones", None)
    calls = []
    answer = {"rc": 0, "out": "Europe/Warsaw\nUTC\n"}

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if answer["rc"]:
            raise subprocess.CalledProcessError(answer["rc"], argv, stderr="no bus")
        return subprocess.CompletedProcess(argv, 0, answer["out"], "")

    monkeypatch.setattr(system.subprocess, "run", fake_run)
    return calls, answer


async def test_the_list_is_read_once(timedatectl):
    calls, _ = timedatectl
    assert await system.list_timezones() == {"timezones": ["Europe/Warsaw", "UTC"]}
    assert await system.list_timezones() == {"timezones": ["Europe/Warsaw", "UTC"]}
    assert len(calls) == 1


async def test_a_failure_is_not_remembered(timedatectl):
    calls, answer = timedatectl
    answer["rc"] = 1
    with pytest.raises(HTTPException):
        await system.list_timezones()
    answer["rc"] = 0
    assert await system.list_timezones() == {"timezones": ["Europe/Warsaw", "UTC"]}
    assert len(calls) == 2


async def test_setting_the_zone_reloads_it_in_this_process(monkeypatch):
    """Schedules and log times follow the new zone without a restart."""
    order = []
    monkeypatch.setattr(system, "_is_known_timezone", lambda tz: True)
    monkeypatch.setattr(
        system.subprocess, "run", lambda argv, **kw: order.append("timedatectl")
    )
    monkeypatch.setattr(system.time, "tzset", lambda: order.append("tzset"))
    monkeypatch.setattr(system, "_invalidate_sun", lambda reason: order.append("sun"))

    await system.set_timezone(system.TimezoneRequest(timezone="Asia/Tokyo"))

    assert order == ["timedatectl", "tzset", "sun"]

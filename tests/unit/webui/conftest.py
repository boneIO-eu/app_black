"""Shared fixtures for the WebUI route tests."""

from __future__ import annotations

import sys

import pytest


@pytest.fixture(autouse=True)
def _fresh_system_state():
    """Start and end every test with the security module's system reads unknown.

    The SSH login and OS update states are cached per process, so one test's
    answer would otherwise be the next one's.
    """

    def forget() -> None:
        security = sys.modules.get("boneio.webui.routes.security")
        if security is not None:
            security._service_password.forget()
            security._os_update.forget()

    forget()
    yield
    forget()


@pytest.fixture(autouse=True)
def _mcp_turned_on(monkeypatch):
    """The MCP server is off by default; route tests that reach it run with it turned on.

    test_mcp_switch.py checks the switch itself, with the real ``mcp_enabled``.
    """
    from boneio.webui.routes import mcp

    monkeypatch.setattr(mcp, "mcp_enabled", lambda helper: True)

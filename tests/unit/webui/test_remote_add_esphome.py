"""An encrypted ESPHome device added through MCP gets a panel link for its key."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import HTTPException

from boneio.webui.routes import config_core, remote_add, remote_devices


def _add(monkeypatch, url):
    async def refuse(_request):
        raise HTTPException(status_code=502, detail="No ESPHome device answered at that address.")

    async def name(_host):
        return "dimmer salon"

    state = MagicMock()
    state.manager.config_helper.configuration_url = url
    monkeypatch.setattr(config_core, "_get_app_state", lambda: state)
    monkeypatch.setattr(remote_devices, "discover_esphome", refuse)
    monkeypatch.setattr(remote_add, "_esphome_name", name)
    body = remote_add.NewDevice(kind="esphome", host="10.0.0.5")
    with pytest.raises(HTTPException) as err:
        asyncio.run(remote_add._entry(body))
    assert err.value.status_code == 422
    return err.value.detail.rsplit(" ", 1)[-1]


def test_the_link_opens_the_device_ready_for_its_key(monkeypatch):
    link = urlsplit(_add(monkeypatch, "https://abc.black.boneio.app:8443"))
    assert (link.scheme, link.netloc, link.path) == ("https", "abc.black.boneio.app:8443", "/settings/remote_devices")
    assert parse_qs(link.query) == {
        "add": ["esphome"], "host": ["10.0.0.5"], "port": ["6053"], "name": ["dimmer salon"],
    }


def test_without_a_panel_address_the_link_is_a_path(monkeypatch):
    assert _add(monkeypatch, None).startswith("/settings/remote_devices?add=esphome&")

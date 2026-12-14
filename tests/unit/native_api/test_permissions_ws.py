"""The client permissions over the socket: ``command``, ``set_area`` and ``rename_area`` answer ``not_permitted``.

A refusal changes nothing: no command is delivered, no file is written, no restore point is made.
"""

from __future__ import annotations

import json

import pytest

from boneio.core.native_api.bus import Client

from .test_areas_ws import _device, _error, _ok, _rename, _set, _unchanged
from .test_areas_ws import api as api  # noqa: F401 - the controller behind the socket
from .test_ws import _open


def _table(native, **home_assistant):
    native._helper.cached_section = lambda name: {"home_assistant": home_assistant}


def _command(nc, entity, command="turn_on", request_id=1):
    with _open(nc) as ws:
        ws.receive_json()
        ws.send_json({"type": "command", "id": request_id, "entity": entity, "command": command})
        return ws.receive_json()


@pytest.mark.parametrize(("name", "command", "field"), [
    ("switch_output", "turn_on", "control"),
    ("cover", "open", "control"),
    ("modbus_number", "set_value", "control"),
    ("alarm", "disarm", "control"),
    ("update", "install", "system"),
    ("modbus_button", "press", "system"),
    ("irrigation_button", "press", "system"),
])
def test_a_command_is_refused_when_its_field_is_off(native_client, name, command, field):
    nc = native_client
    nc.bus.announce(name)
    _table(nc.bus.native, **{field: False})
    answer = _command(nc, nc.bus.entity_id(name), command)
    assert answer == {"type": "result", "id": 1, "ok": False, "error": "not_permitted"}
    nc.bus.manager.receive_message.assert_not_awaited()


def test_control_and_system_are_separate_fields(native_client):
    nc = native_client
    for name in ("switch_output", "update"):
        nc.bus.announce(name)
    _table(nc.bus.native, control=False, system=True)
    assert _command(nc, nc.bus.entity_id("update"), "install")["ok"] is True
    assert _command(nc, nc.bus.entity_id("switch_output"))["error"] == "not_permitted"
    _table(nc.bus.native, control=True, system=False)
    assert _command(nc, nc.bus.entity_id("switch_output"))["ok"] is True
    assert _command(nc, nc.bus.entity_id("update"), "install")["error"] == "not_permitted"


def test_a_command_is_permitted_by_default(native_client):
    nc = native_client
    nc.bus.announce("switch_output")
    assert _command(nc, nc.bus.entity_id("switch_output"))["ok"] is True


def test_an_entity_that_is_not_there_is_still_unknown(native_client):
    _table(native_client.bus.native, control=False)
    assert _command(native_client, "nope")["error"] == "unknown_entity"


def test_an_area_is_set_only_with_areas_on(api):
    _table(api.native, areas=False)
    _error(_set(api, _device("output", "out1"), "Kuchnia"), "not_permitted")
    _error(_set(api, _device("output", "out1"), None), "not_permitted")
    _unchanged(api)
    assert api.ctl.sent == [] and api.reloads == []

    _table(api.native, areas=True)
    _ok(_set(api, _device("output", "out1"), "Kuchnia"))


def test_an_area_is_renamed_only_with_area_names_on(api):
    _table(api.native, area_names=False)
    _error(_rename(api, "Salon", "Pokój"), "not_permitted")
    _unchanged(api)

    _table(api.native, area_names=True)
    _ok(_rename(api, "Salon", "Pokój"), request_id=6)


def test_areas_and_area_names_are_separate_fields(api):
    _table(api.native, areas=False, area_names=True)
    _ok(_rename(api, "Salon", "Pokój"), request_id=6)
    _table(api.native, areas=True, area_names=False)
    _error(_rename(api, "Kuchnia", "Jadalnia"), "not_permitted")


# ------------------------------------------------------- what a client is told


DEFAULT = {"control": True, "system": True, "areas": True, "area_names": True, "names": False}


def test_hello_says_what_the_client_may_do(native_client):
    nc = native_client
    with _open(nc) as ws:
        assert ws.receive_json()["permissions"] == DEFAULT
    _table(nc.bus.native, names=True, control=False)
    with _open(nc) as ws:
        assert ws.receive_json()["permissions"] == {**DEFAULT, "names": True, "control": False}


def test_a_change_reaches_every_client_and_survives_a_subscribe(bus):
    native = bus.native
    watching, waiting = bus.connect(), Client()
    native.clients.add(waiting)
    watching.drain()

    _table(native, names=True)
    native.announce_permissions()

    told = {"type": "permissions", "permissions": {**DEFAULT, "names": True}}
    assert [json.loads(t) for t in watching.drain()] == [told]
    # Not subscribed yet: the message waits, and the snapshot a subscribe makes does not take it away.
    native.subscribe(waiting, None)
    kinds = [json.loads(t)["type"] for t in waiting.drain()]
    assert kinds == ["snapshot", "permissions"]


def test_after_a_reload_only_a_change_is_told(bus):
    native = bus.native
    client = bus.connect()
    client.drain()

    native.announce_permissions(only_if_changed=True)
    assert len(client.drain()) == 1
    native.announce_permissions(only_if_changed=True)
    assert client.drain() == []
    _table(native, names=True)
    native.announce_permissions(only_if_changed=True)
    assert len(client.drain()) == 1


def test_saving_the_table_tells_the_clients_but_a_stale_session_cannot(native_client, monkeypatch):
    from unittest.mock import MagicMock

    from boneio.webui.routes import config_core

    nc = native_client
    monkeypatch.setattr(config_core, "_schedule_debounced_cache_rebuild", lambda config_file: None)
    announced = MagicMock()
    monkeypatch.setattr(nc.bus.native, "announce_permissions", announced)
    stale = _stale_headers()
    saved = {"home_assistant": {"names": True}}

    refused = nc.tc.put("/api/config/client_permissions", json=saved, headers=stale)
    assert refused.status_code == 403 and refused.json()["code"] == "reauth_required"
    announced.assert_not_called()

    assert nc.tc.put("/api/config/client_permissions", json=saved, headers=nc.panel.admin).status_code == 200
    announced.assert_called_once_with(False)
    # The other sections say nothing of it.
    nc.tc.put("/api/config/logger", json={"default": "info"}, headers=nc.panel.admin)
    announced.assert_called_once()


def _stale_headers():
    import time

    from boneio.webui.middleware.auth import REAUTH_WINDOW, create_token

    old = int(time.time() - REAUTH_WINDOW.total_seconds() - 60)
    return {"Authorization": f"Bearer {create_token({'sub': 'pawel', 'role': 'admin', 'auth_time': old})}"}

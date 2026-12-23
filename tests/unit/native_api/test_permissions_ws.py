"""A key's permissions over the socket: ``command``, ``set_area``, ``rename_area`` and ``rename`` answer ``not_permitted``.

A refusal changes nothing: no command is delivered, no file is written, no restore point is made.
"""

from __future__ import annotations

import json

import pytest

from boneio.core.auth.api_keys import ApiKey, KeyScope
from boneio.core.native_api.bus import Client

from .test_areas_ws import _device, _error, _ok, _rename, _set, _unchanged
from .test_areas_ws import api as api  # noqa: F401 - the controller behind the socket
from .test_ws import _open


def _table(nc, **permissions):
    """Set what the integration key of the connection may do."""
    nc.keys.set_permissions(nc.key.id, permissions)


def _command(nc, entity, command="turn_on", request_id=1):
    with _open(nc) as ws:
        ws.receive_json()
        ws.send_json({"type": "command", "id": request_id, "entity": entity, "command": command})
        return ws.receive_json()


@pytest.mark.parametrize(("name", "command", "field"), [
    ("switch_output", "turn_on", "control"),
    ("cover", "open", "control"),
    ("modbus_number", "set_value", "control"),
    ("alarm", "disarm", "alarm"),
    ("update", "install", "system"),
    ("modbus_button", "press", "system"),
    ("irrigation_button", "press", "system"),
])
def test_a_command_is_refused_when_its_field_is_off(native_client, name, command, field):
    nc = native_client
    nc.bus.announce(name)
    _table(nc, **{field: False})
    answer = _command(nc, nc.bus.entity_id(name), command)
    assert answer == {"type": "result", "id": 1, "ok": False, "error": "not_permitted"}
    nc.bus.manager.receive_message.assert_not_awaited()


def test_control_and_system_are_separate_fields(native_client):
    nc = native_client
    for name in ("switch_output", "update"):
        nc.bus.announce(name)
    _table(nc, control=False, system=True)
    assert _command(nc, nc.bus.entity_id("update"), "install")["ok"] is True
    assert _command(nc, nc.bus.entity_id("switch_output"))["error"] == "not_permitted"
    _table(nc, control=True, system=False)
    assert _command(nc, nc.bus.entity_id("switch_output"))["ok"] is True
    assert _command(nc, nc.bus.entity_id("update"), "install")["error"] == "not_permitted"


def test_a_command_is_permitted_by_default(native_client):
    nc = native_client
    nc.bus.announce("switch_output")
    assert _command(nc, nc.bus.entity_id("switch_output"))["ok"] is True


def test_an_entity_that_is_not_there_is_still_unknown(native_client):
    _table(native_client, control=False)
    assert _command(native_client, "nope")["error"] == "unknown_entity"


def test_an_area_is_set_only_with_areas_on(api):
    _table(api.nc, areas=False)
    _error(_set(api, _device("output", "out1"), "Kuchnia"), "not_permitted")
    _error(_set(api, _device("output", "out1"), None), "not_permitted")
    _unchanged(api)
    assert api.ctl.sent == [] and api.reloads == []

    _table(api.nc, areas=True)
    _ok(_set(api, _device("output", "out1"), "Kuchnia"))


def test_an_area_is_renamed_only_with_area_names_on(api):
    _table(api.nc, area_names=False)
    _error(_rename(api, "Salon", "Pokój"), "not_permitted")
    _unchanged(api)

    _table(api.nc, area_names=True)
    _ok(_rename(api, "Salon", "Pokój"), request_id=6)


def test_areas_and_area_names_are_separate_fields(api):
    _table(api.nc, areas=False, area_names=True)
    _ok(_rename(api, "Salon", "Pokój"), request_id=6)
    _table(api.nc, areas=True, area_names=False)
    _error(_rename(api, "Kuchnia", "Jadalnia"), "not_permitted")


def test_a_controller_key_may_not_rename_or_move(api):
    """It has none of these permissions: each is refused, and the socket stays open for the next."""
    device = _device("output", "out1")
    with _open(api.nc, api.nc.secrets[KeyScope.CONTROLLER]) as ws:
        assert ws.receive_json()["permissions"] == {"control": True}
        for request_id, message in enumerate((
            {"type": "set_area", "device": device, "area_name": "Kuchnia"},
            {"type": "rename_area", "area_name": "Salon", "new_name": "Pokój"},
            {"type": "rename", "device": device, "name": "Lampa"},
        )):
            ws.send_json({**message, "id": request_id})
            assert ws.receive_json() == {
                "type": "result", "id": request_id, "ok": False, "error": "not_permitted"}, message["type"]
    _unchanged(api)
    assert api.ctl.sent == [] and api.reloads == []


# ------------------------------------------------------- what a client is told


DEFAULT = {"control": True, "alarm": True, "system": True, "areas": True, "area_names": True, "names": True}


def test_hello_says_what_the_key_may_do(native_client):
    nc = native_client
    with _open(nc) as ws:
        assert ws.receive_json()["permissions"] == DEFAULT
    _table(nc, names=False, control=False)
    with _open(nc) as ws:
        assert ws.receive_json()["permissions"] == {**DEFAULT, "names": False, "control": False}


def test_two_keys_may_do_different_things_over_the_same_controller(native_client):
    nc = native_client
    nc.bus.announce("switch_output")
    other, other_secret = nc.keys.create("other", "pawel", KeyScope.INTEGRATION, 365)
    nc.keys.set_permissions(other.id, {"control": False, "names": False})
    entity = nc.bus.entity_id("switch_output")

    assert _command(nc, entity)["ok"] is True
    with _open(nc, other_secret) as ws:
        assert ws.receive_json()["permissions"] == {**DEFAULT, "control": False, "names": False}
        ws.send_json({"type": "command", "id": 1, "entity": entity, "command": "turn_on"})
        assert ws.receive_json()["error"] == "not_permitted"


def _connect(bus, key):
    client = Client(key_id=key.id)
    bus.native.clients.add(client)
    bus.native.subscribe(client, None)
    client.drain()
    return client


def test_a_change_reaches_only_the_connections_of_that_key_and_survives_a_subscribe(bus):
    native = bus.native
    mine = ApiKey("mine", "mine", "pawel", KeyScope.INTEGRATION, "", "", "")
    theirs = ApiKey("theirs", "theirs", "pawel", KeyScope.INTEGRATION, "", "", "")
    watching, also_mine, other = _connect(bus, mine), _connect(bus, mine), _connect(bus, theirs)
    waiting = Client(key_id="mine")
    native.clients.add(waiting)

    mine.permissions = {**DEFAULT, "names": False}
    native.announce_permissions(mine)

    told = {"type": "permissions", "permissions": {**DEFAULT, "names": False}}
    assert [json.loads(t) for t in watching.drain()] == [told]
    assert [json.loads(t) for t in also_mine.drain()] == [told]
    assert other.drain() == []
    # Not subscribed yet: the message waits, and the snapshot a subscribe makes does not take it away.
    native.subscribe(waiting, None)
    assert [json.loads(t)["type"] for t in waiting.drain()] == ["snapshot", "permissions"]


def test_changing_a_key_over_http_tells_its_connection_and_a_stale_session_cannot(native_client):
    nc = native_client
    with _open(nc) as ws:
        ws.receive_json()
        stale = nc.tc.put(f"/api/api-keys/{nc.key.id}/permissions", json={"permissions": {"names": False}},
                          headers=_stale_headers())
        assert stale.status_code == 403 and stale.json()["code"] == "reauth_required"
        done = nc.tc.put(f"/api/api-keys/{nc.key.id}/permissions", json={"permissions": {"names": False}},
                         headers=nc.panel.admin)
        assert done.status_code == 200
        assert ws.receive_json() == {"type": "permissions", "permissions": {**DEFAULT, "names": False}}


def _stale_headers():
    import time

    from boneio.webui.middleware.auth import REAUTH_WINDOW, create_token

    old = int(time.time() - REAUTH_WINDOW.total_seconds() - 60)
    return {"Authorization": f"Bearer {create_token({'sub': 'pawel', 'role': 'admin', 'auth_time': old})}"}

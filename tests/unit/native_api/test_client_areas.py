"""``client_areas``: a client's own areas, kept per connection and listed for the panel by ``GET /api/native/areas``."""

from __future__ import annotations

from boneio.core.auth.api_keys import KeyScope
from boneio.core.native_api.areas import MAX_CLIENT_AREAS, client_areas
from boneio.webui.routes import native_api as route

from .test_ws import _bearer, _close_code, _open, _subscribe, _wait


def _listed(nc) -> list[dict]:
    return nc.tc.get(route.AREAS_PATH, headers=nc.panel.admin).json()["areas"]


def _send(ws, areas) -> None:
    ws.send_json({"type": "client_areas", "areas": areas})


def test_names_are_cleaned_collapsed_and_bounded():
    assert client_areas([" Salon ", "salon", "Sa lon", "", "x" * 101, "a\nb", "Łazienka", "Lazienka"]) == [
        "Salon", "Łazienka", "Lazienka",
    ]
    assert len(client_areas([f"Pokój {i}" for i in range(MAX_CLIENT_AREAS + 5)])) == MAX_CLIENT_AREAS


def test_hello_says_the_server_takes_client_areas(native_client):
    with _open(native_client) as ws:
        assert ws.receive_json()["accepts"] == ["client_areas"]


def test_a_list_is_kept_replaced_and_forgotten_with_the_connection(native_client):
    nc = native_client
    assert _listed(nc) == []
    with _open(nc) as ws:
        ws.receive_json()
        # Before subscribe, and nothing answers it.
        _send(ws, ["Salon", "Kuchnia"])
        _wait(nc, lambda: [c.areas for c in nc.bus.native.clients] == [["Salon", "Kuchnia"]])
        assert _listed(nc) == [{"name": "Salon", "clients": ["key-integration"]},
                               {"name": "Kuchnia", "clients": ["key-integration"]}]
        _send(ws, ["Gabinet"])
        _subscribe(ws)
        assert _listed(nc) == [{"name": "Gabinet", "clients": ["key-integration"]}]
    _wait(nc, lambda: not nc.bus.native.clients)
    assert _listed(nc) == []


def test_lists_of_several_clients_merge_by_name(native_client):
    nc = native_client
    other, other_secret = nc.keys.create("HA dom", "pawel", KeyScope.INTEGRATION, 365)
    with _open(nc) as first, _open(nc, other_secret) as second:
        first.receive_json()
        second.receive_json()
        _send(first, ["Salon", "Kuchnia"])
        _wait(nc, lambda: any(c.areas for c in nc.bus.native.clients))
        _send(second, ["salon", "Garaż"])
        _wait(nc, lambda: all(c.areas for c in nc.bus.native.clients))
        assert _listed(nc) == [
            {"name": "Salon", "clients": ["key-integration", "HA dom"]},
            {"name": "Kuchnia", "clients": ["key-integration"]},
            {"name": "Garaż", "clients": ["HA dom"]},
        ]


def test_only_a_key_with_areas_on_is_listed_as_it_is_now(native_client):
    nc = native_client
    with _open(nc) as ws:
        ws.receive_json()
        _send(ws, ["Salon"])
        _wait(nc, lambda: any(c.areas for c in nc.bus.native.clients))
        nc.keys.set_permissions(nc.key.id, {"areas": False})
        assert _listed(nc) == []
        nc.keys.set_permissions(nc.key.id, {"areas": True})
        assert _listed(nc) == [{"name": "Salon", "clients": ["key-integration"]}]
        nc.keys.revoke(nc.key.id)
        assert _listed(nc) == []


def test_areas_that_are_not_a_list_of_strings_close_the_socket(native_client):
    for areas in ("Salon", ["Salon", 1], None):
        with _open(native_client) as ws:
            ws.receive_json()
            _send(ws, areas)
            assert _close_code(ws) == 1003


def test_only_an_admin_lists_areas(native_client):
    nc = native_client
    assert nc.tc.get(route.AREAS_PATH).status_code == 401
    assert nc.tc.get(route.AREAS_PATH, headers=nc.panel.viewer).status_code == 403
    for scope, secret in nc.secrets.items():
        assert nc.tc.get(route.AREAS_PATH, headers=_bearer(secret)).status_code == 403, scope


def test_without_a_bus_no_areas_are_served(native_client):
    route.set_native_bus(None)
    assert native_client.tc.get(route.AREAS_PATH, headers=native_client.panel.admin).status_code == 404


def test_the_panel_is_told_when_the_areas_change_or_go(native_client, monkeypatch):
    """Only that they changed, not the names: a viewer's panel gets it too."""
    nc = native_client
    told: list[dict] = []

    class Panel:
        async def broadcast(self, data):
            told.append(data)

    monkeypatch.setattr(route, "_websocket_manager", Panel())
    signal = {"event_type": "client_areas"}
    with _open(nc) as ws:
        ws.receive_json()
        _send(ws, ["Salon"])
        _wait(nc, lambda: told == [signal])
        # The same list again (Home Assistant sends it on every registry change): nothing to tell.
        _send(ws, ["Salon"])
        _send(ws, ["Salon", "Strych"])
        _wait(nc, lambda: len(told) == 2)
    _wait(nc, lambda: len(told) == 3)
    assert told == [signal] * 3

"""The native API's socket on the application init_app builds: who gets in, what they get, and every limit.

The bus is touched only from the application's event loop (``tc.portal``),
as on a controller, where everything runs on one loop.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from unittest.mock import AsyncMock, call

import pytest
from starlette.testclient import WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect

from boneio.core.auth.api_keys import KeyScope
from boneio.core.auth.models import Role
from boneio.core.native_api import bus as bus_module
from boneio.webui.routes import native_api as route

#: Over TLS: the socket refuses a client that is neither on it nor on the loopback.
WS = "wss://testserver" + route.WS_PATH


def _bearer(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


def _open(nc, secret: str | None = None):
    return nc.tc.websocket_connect(WS, headers=_bearer(secret or nc.secret))


def _refused(nc, headers=None, path: str = WS) -> WebSocketDenialResponse:
    with pytest.raises(WebSocketDenialResponse) as err, nc.tc.websocket_connect(path, headers=headers or {}):
        pass
    return err.value


def _close_code(ws, limit: int = 10_000) -> int:
    """Read until the server closes; its close code."""
    for _ in range(limit):
        try:
            ws.receive_json()
        except WebSocketDisconnect as closed:
            return closed.code
    raise AssertionError("the socket stayed open")


def _subscribe(ws, **fields) -> dict:
    ws.send_json({"type": "subscribe", "version": 1, **fields})
    snapshot = ws.receive_json()
    assert snapshot["type"] == "snapshot"
    return snapshot


def _on_loop(nc, fn, *args):
    return nc.tc.portal.call(fn, *args)


def _wait(nc, condition, seconds: float = 2.0) -> None:
    deadline = time.monotonic() + seconds
    while not _on_loop(nc, condition):
        assert time.monotonic() < deadline, "not within the time"
        time.sleep(0.01)


def _socket_tasks() -> list[asyncio.Task]:
    return [t for t in asyncio.all_tasks() if t.get_coro().__name__ in ("_reader", "_sender")]


# ------------------------------------------------------------------ getting in


def test_no_key_or_a_revoked_one_is_401(native_client):
    nc = native_client
    for headers in ({}, {"Authorization": "Basic x"}, _bearer("boneio_pat_nonsense")):
        refused = _refused(nc, headers)
        assert (refused.status_code, refused.json()["code"]) == (401, "api_key_invalid")
    nc.keys.revoke(nc.key.id)
    assert _refused(nc, _bearer(nc.secret)).status_code == 401


def test_a_key_in_the_query_string_is_ignored(native_client):
    nc = native_client
    for name in ("key", "token", "api_key"):
        assert _refused(nc, path=f"{WS}?{name}={nc.secret}").status_code == 401


def test_a_read_propose_or_write_key_is_403(native_client):
    nc = native_client
    for scope in (KeyScope.READ, KeyScope.PROPOSE, KeyScope.WRITE):
        refused = _refused(nc, _bearer(nc.secrets[scope]))
        assert (refused.status_code, refused.json()["code"]) == (403, "forbidden"), scope


def test_a_key_in_a_loop_is_429_at_the_upgrade(native_client):
    from boneio.webui.rate_limit import KEY_MAX_REQUESTS, key_rate_limiter

    nc = native_client
    for _ in range(KEY_MAX_REQUESTS):
        assert key_rate_limiter.hit(nc.key.id)
    refused = _refused(nc, _bearer(nc.secret))
    assert (refused.status_code, refused.json()["code"]) == (429, "rate_limited")
    assert int(refused.headers["Retry-After"]) >= 1


def test_a_new_source_is_reported_like_over_http(native_client):
    nc = native_client
    assert nc.keys.note_source(nc.key, "192.168.1.20", "aiohttp") is None   # its first use
    with _open(nc) as ws:   # from the test client's address
        assert ws.receive_json()["type"] == "hello"
    ((kind, event),) = nc.events
    assert kind == "api_key_new_source" and event["username"] == "pawel"
    assert "testclient" in event["where"] and "192.168.1.20" in event["where"]


def test_a_ninth_client_is_503(native_client, monkeypatch):
    nc = native_client
    monkeypatch.setattr(route, "MAX_CLIENTS", 1)
    with _open(nc) as ws:
        ws.receive_json()
        refused = _refused(nc, _bearer(nc.secret))
        assert (refused.status_code, refused.json()["code"]) == (503, "too_many_clients")
    _wait(nc, lambda: not nc.bus.native.clients)
    with _open(nc) as ws:   # the place is free again
        assert ws.receive_json()["type"] == "hello"


def test_without_a_bus_the_socket_is_not_there(native_client):
    nc = native_client
    route.set_native_bus(None)
    with pytest.raises(WebSocketDisconnect), _open(nc):
        pass


# ------------------------------------------------------------------ talking


def test_hello_then_a_snapshot_after_subscribe(native_client, doc_examples):
    nc = native_client
    nc.bus.announce("switch_output")
    with _open(nc) as ws:
        hello = ws.receive_json()
        assert set(hello) == set(doc_examples["hello"])
        assert (hello["serial"], hello["ready"]) == ("blk_test01", False)
        snapshot = _subscribe(ws)
        assert set(snapshot) == set(doc_examples["snapshot"])
        assert [e["id"] for e in snapshot["entities"]] == [nc.bus.entity_id("switch_output")]


def test_ready_reaches_a_client_that_has_not_subscribed(native_client, doc_examples):
    nc = native_client
    with _open(nc) as ws:
        ws.receive_json()
        _on_loop(nc, nc.bus.native.mark_ready)
        assert ws.receive_json() == doc_examples["ready"]


def test_a_command_gets_a_result_and_the_state_follows(native_client, doc_examples):
    nc = native_client
    nc.bus.announce("switch_output")
    entity = nc.bus.entity_id("switch_output")
    with _open(nc) as ws:
        ws.receive_json()
        _subscribe(ws)
        ws.send_json({"type": "command", "id": "a1", "entity": entity, "command": "toggle"})
        result = ws.receive_json()
        assert result == {"type": "result", "id": "a1", "ok": True}
        assert set(result) == set(doc_examples["result"])
        assert nc.bus.manager.receive_message.await_args_list == [
            call("boneio/blk_test01/cmd/output/out1/set", "TOGGLE")
        ]
        _on_loop(nc, nc.bus.publish, "boneio/blk_test01/output/out1", {"state": "ON"}, True)
        assert ws.receive_json() == {"type": "state", "entity": entity, "state": {"on": True}, "available": True}


def test_a_command_works_before_subscribe(native_client):
    nc = native_client
    nc.bus.announce("switch_output")
    with _open(nc) as ws:
        ws.receive_json()
        ws.send_json({"type": "command", "id": 1, "entity": nc.bus.entity_id("switch_output"), "command": "turn_on"})
        assert ws.receive_json() == {"type": "result", "id": 1, "ok": True}


def test_a_bad_command_gets_its_error_code(native_client, monkeypatch):
    nc = native_client
    for name in ("adc", "modbus_number", "switch_output"):
        nc.bus.announce(name)
    cases = [
        ("nope", "turn_on", None, "unknown_entity"),
        (nc.bus.entity_id("adc"), "turn_on", None, "unsupported_command"),
        (nc.bus.entity_id("modbus_number"), "set_value", {}, "invalid_args"),
        (nc.bus.entity_id("modbus_number"), "set_value", {"value": 99999}, "invalid_args"),
        (nc.bus.entity_id("modbus_number"), "set_value", [1], "invalid_args"),
    ]
    with _open(nc) as ws:
        ws.receive_json()
        for number, (entity, command, args, error) in enumerate(cases):
            message = {"type": "command", "id": number, "entity": entity, "command": command}
            if args is not None:
                message["args"] = args
            ws.send_json(message)
            assert ws.receive_json() == {"type": "result", "id": number, "ok": False, "error": error}
        monkeypatch.setattr(nc.bus.native, "_deliver", AsyncMock(side_effect=RuntimeError("no way through")))
        ws.send_json({"type": "command", "id": 9, "entity": nc.bus.entity_id("switch_output"), "command": "turn_on"})
        assert ws.receive_json() == {"type": "result", "id": 9, "ok": False, "error": "internal"}


@pytest.mark.parametrize("frame", [
    "not json",
    "[1]",
    "[" * 50_000,
    '{"no": "type"}',
    '{"type": "nope"}',
    '{"type": "command", "entity": "x", "command": "toggle"}',
    '{"type": "command", "id": true, "entity": "x", "command": "toggle"}',
    '{"type": "command", "id": [1], "entity": "x", "command": "toggle"}',
    '{"type": "command", "id": 1, "entity": ["x"], "command": "toggle"}',
    '{"type": "command", "id": 1, "entity": "x", "command": null}',
    '{"type": "subscribe", "version": 1, "entities": "boneio_blk_test01_outputout1"}',
    '{"type": "subscribe", "version": 1, "entities": [1]}',
    b'{"type": "subscribe", "version": 1}',
])
def test_garbage_closes_1003(native_client, frame):
    nc = native_client
    with _open(nc) as ws:
        ws.receive_json()
        ws.send_bytes(frame) if isinstance(frame, bytes) else ws.send_text(frame)
        assert _close_code(ws) == 1003
    _wait(nc, lambda: not nc.bus.native.clients)


def test_a_huge_frame_closes_1009(native_client):
    nc = native_client
    with _open(nc) as ws:
        ws.receive_json()
        ws.send_text(json.dumps({"type": "subscribe", "version": 1, "pad": "ż" * route.MAX_MESSAGE}))
        assert _close_code(ws) == 1009


@pytest.mark.parametrize("version", [2, 0, "1", True, None])
def test_an_unsupported_version_closes_4010(native_client, version):
    nc = native_client
    with _open(nc) as ws:
        ws.receive_json()
        ws.send_json({"type": "subscribe"} if version is None else {"type": "subscribe", "version": version})
        assert _close_code(ws) == 4010


def test_two_clients_both_hear_a_state(native_client):
    nc = native_client
    nc.bus.announce("switch_output")
    with _open(nc) as first, _open(nc) as second:
        for ws in (first, second):
            ws.receive_json()
            _subscribe(ws)
        _on_loop(nc, nc.bus.publish, "boneio/blk_test01/output/out1", {"state": "ON"}, True)
        for ws in (first, second):
            assert ws.receive_json()["state"] == {"on": True}


# ------------------------------------------------------------------ the key, later


def test_a_key_revoked_while_connected_closes_4001(native_client, monkeypatch):
    nc = native_client
    monkeypatch.setattr(route, "RECHECK_SECONDS", 0.05)
    with _open(nc) as ws:
        ws.receive_json()
        nc.keys.revoke(nc.key.id)
        started = time.monotonic()
        assert _close_code(ws) == 4001
        assert time.monotonic() - started < 2


def test_a_key_revoked_while_states_flow_closes_4001(native_client, monkeypatch):
    nc = native_client
    monkeypatch.setattr(route, "RECHECK_SECONDS", 0.05)
    nc.bus.announce("switch_output")

    async def flow():
        on = True
        while True:
            nc.bus.publish("boneio/blk_test01/output/out1", {"state": "ON" if on else "OFF"}, True)
            on = not on
            await asyncio.sleep(0.01)   # never a quiet RECHECK_SECONDS

    with _open(nc) as ws:
        ws.receive_json()
        _subscribe(ws)
        flowing = nc.tc.portal.start_task_soon(flow)
        try:
            assert ws.receive_json()["type"] == "state"
            nc.keys.revoke(nc.key.id)
            assert _close_code(ws) == 4001
        finally:
            flowing.cancel()


def test_an_owner_demoted_while_connected_closes_4001(native_client, monkeypatch):
    nc = native_client
    monkeypatch.setattr(route, "RECHECK_SECONDS", 0.05)
    with _open(nc) as ws:
        ws.receive_json()
        nc.users.set_role("pawel", Role.VIEWER)
        assert _close_code(ws) == 4001


def test_a_command_with_a_revoked_key_closes_4001_at_once(native_client):
    nc = native_client
    nc.bus.announce("switch_output")
    with _open(nc) as ws:
        ws.receive_json()
        nc.keys.revoke(nc.key.id)
        ws.send_json({"type": "command", "id": 1, "entity": nc.bus.entity_id("switch_output"), "command": "toggle"})
        assert _close_code(ws) == 4001
    nc.bus.manager.receive_message.assert_not_awaited()


# ------------------------------------------------------------------ too slow, gone, stopping


def test_an_overflowing_client_is_closed_4008(native_client, monkeypatch):
    nc = native_client
    monkeypatch.setattr(bus_module, "MAX_QUEUE", 3)
    nc.bus.announce("event_input")

    def burst():   # at once, so the socket cannot send any of them in between
        for _ in range(10):
            nc.bus.publish("boneio/blk_test01/input/in1", '{"event_type": "single"}')

    with _open(nc) as ws:
        ws.receive_json()
        _subscribe(ws)
        _on_loop(nc, burst)
        assert _close_code(ws) == 4008
    _wait(nc, lambda: not nc.bus.native.clients)


def test_a_send_that_hangs_closes_4008(native_client, monkeypatch):
    from starlette.websockets import WebSocket

    nc = native_client
    monkeypatch.setattr(route, "SEND_TIMEOUT", 0.05)
    send_text = WebSocket.send_text
    sent = []

    async def stuck_after_hello(self, text):
        if sent:
            await asyncio.Event().wait()   # the client stopped reading
        sent.append(text)
        await send_text(self, text)

    monkeypatch.setattr(WebSocket, "send_text", stuck_after_hello)
    with _open(nc) as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_json({"type": "subscribe", "version": 1})
        assert _close_code(ws) == 4008
    _wait(nc, lambda: not nc.bus.native.clients and not _socket_tasks())


def test_shutting_down_closes_1001(native_client):
    nc = native_client
    with _open(nc) as ws:
        ws.receive_json()
        _subscribe(ws)
        _on_loop(nc, nc.bus.native.announce_offline)
        assert _close_code(ws) == 1001


def test_a_client_that_vanishes_leaves_nothing_behind(native_client):
    nc = native_client
    with _open(nc) as ws:
        ws.receive_json()
        _subscribe(ws)
        assert _on_loop(nc, lambda: len(_socket_tasks())) == 2
        ws.send({"type": "websocket.disconnect", "code": 1006})   # no close handshake
        _wait(nc, lambda: not nc.bus.native.clients and not _socket_tasks())


def test_a_connection_cut_mid_command_leaves_nothing_behind_and_the_command_done(native_client):
    nc = native_client
    nc.bus.announce("switch_output")
    started, release, done = asyncio.Event(), asyncio.Event(), []

    async def slow(topic, payload):
        started.set()
        await release.wait()
        done.append(payload)

    nc.bus.manager.receive_message = AsyncMock(side_effect=slow)
    with _open(nc) as ws:
        ws.receive_json()
        ws.send_json({"type": "command", "id": 1, "entity": nc.bus.entity_id("switch_output"), "command": "toggle"})
        _wait(nc, started.is_set)
    # Leaving the block cancels the connection's task, as a server going away does.
    _wait(nc, lambda: not nc.bus.native.clients and not _socket_tasks())
    _on_loop(nc, release.set)
    _wait(nc, lambda: done == ["TOGGLE"])


def test_a_failure_inside_closes_1011_and_leaves_nothing_behind(native_client, monkeypatch, caplog):
    nc = native_client

    def broken(client, entities):
        raise RuntimeError("bug")

    monkeypatch.setattr(nc.bus.native, "subscribe", broken)
    with _open(nc) as ws:
        ws.receive_json()
        ws.send_json({"type": "subscribe", "version": 1})
        assert _close_code(ws) == 1011
    _wait(nc, lambda: not nc.bus.native.clients and not _socket_tasks())
    assert "A native API connection failed" in caplog.text


def test_the_key_is_never_logged(native_client, caplog):
    nc = native_client
    caplog.set_level("DEBUG")
    nc.bus.announce("switch_output")
    with _open(nc) as ws:
        ws.receive_json()
        ws.send_text("not json")
        _close_code(ws)
    _refused(nc, _bearer(nc.secrets[KeyScope.READ]))
    nc.keys.revoke(nc.key.id)
    _refused(nc, _bearer(nc.secret))
    for secret in nc.secrets.values():
        assert secret not in caplog.text


# ------------------------------------------------------------------ who is connected


def test_connected_clients_are_listed_for_an_admin(native_client):
    nc = native_client
    assert nc.tc.get(route.CLIENTS_PATH, headers=nc.panel.admin).json() == {"clients": []}
    before = time.time()
    with _open(nc) as ws, _open(nc) as other:
        ws.receive_json()
        other.receive_json()
        listed = nc.tc.get(route.CLIENTS_PATH, headers=nc.panel.admin).json()["clients"]
    assert [(c["key_id"], c["address"]) for c in listed] == [(nc.key.id, "testclient")] * 2
    for client in listed:
        since = datetime.fromisoformat(client["since"])
        assert since.tzinfo is not None and before - 1 <= since.timestamp() <= time.time()
    _wait(nc, lambda: not nc.bus.native.clients)
    assert nc.tc.get(route.CLIENTS_PATH, headers=nc.panel.admin).json() == {"clients": []}


def test_nobody_else_lists_clients(native_client):
    nc = native_client
    with _open(nc) as ws:
        ws.receive_json()
        assert nc.tc.get(route.CLIENTS_PATH).status_code == 401
        assert nc.tc.get(route.CLIENTS_PATH, headers=nc.panel.viewer).status_code == 403
        for scope, secret in nc.secrets.items():
            assert nc.tc.get(route.CLIENTS_PATH, headers=_bearer(secret)).status_code == 403, scope


def test_without_a_bus_no_clients_are_served(native_client):
    route.set_native_bus(None)
    assert native_client.tc.get(route.CLIENTS_PATH, headers=native_client.panel.admin).status_code == 404


ENTITIES = "/api/entities"


def test_the_entities_route_answers_what_a_client_s_snapshot_holds(native_client):
    nc = native_client
    nc.bus.announce("switch_output")
    nc.bus.announce("cover_tilt")
    with _open(nc) as ws:
        ws.receive_json()
        told = _subscribe(ws)
    switch = nc.bus.entity_id("switch_output")
    assert nc.tc.get(ENTITIES, headers=nc.panel.viewer).json() == told
    one = nc.tc.get(ENTITIES, params={"ids": f"{switch},nope"}, headers=nc.panel.admin).json()
    assert [e["id"] for e in one["entities"]] == [switch]


def test_the_entities_route_is_for_the_panel_and_keys_that_read(native_client, monkeypatch):
    from boneio.webui.routes import mcp

    monkeypatch.setattr(mcp, "mcp_enabled", lambda helper: True)  # off, it closes every key route
    nc = native_client
    assert nc.tc.get(ENTITIES).status_code == 401
    for headers in (nc.panel.admin, nc.panel.viewer):
        assert nc.tc.get(ENTITIES, headers=headers).status_code == 200
    for scope, secret in nc.secrets.items():
        expected = 403 if scope in (KeyScope.INTEGRATION, KeyScope.CONTROLLER) else 200
        assert nc.tc.get(ENTITIES, headers=_bearer(secret)).status_code == expected, scope


@pytest.mark.parametrize("why", ["off", "no bus"])
def test_without_the_api_the_entities_route_says_where_to_turn_it_on(native_client, why):
    nc = native_client
    if why == "off":
        nc.app.state.config_helper.native_api_enabled = False
    else:
        route.set_native_bus(None)
    reply = nc.tc.get(ENTITIES, headers=nc.panel.admin)
    assert reply.status_code == 409
    assert reply.json()["code"] == "native_api_off" and "Settings → Home Assistant" in reply.json()["detail"]

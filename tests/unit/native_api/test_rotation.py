"""A client renews its own key over the socket: the secret comes once, never into a log."""

from __future__ import annotations

import logging

import pytest
from starlette.testclient import WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect

from boneio.core.auth.api_keys import KEY_PREFIX, KeyScope
from boneio.webui import rate_limit
from boneio.webui.routes import native_api as route

from .conftest import load_labelled_examples

WS = "wss://testserver" + route.WS_PATH


def _open(nc, secret: str):
    return nc.tc.websocket_connect(WS, headers={"Authorization": f"Bearer {secret}"})


def _rotate(ws, request_id=7, **extra) -> dict:
    assert ws.receive_json()["type"] == "hello"
    ws.send_json({"type": "rotate_key", "id": request_id, **extra})
    return ws.receive_json()


def _close_code(ws) -> int:
    """Read until the server closes; its close code."""
    for _ in range(10_000):
        try:
            ws.receive_json()
        except WebSocketDisconnect as closed:
            return closed.code
    raise AssertionError("the socket stayed open")


def _renewals(nc) -> dict[str, str]:
    """Each key waiting for its first use -> the key it renews."""
    return {key.id: key.renews for key in nc.keys.list_keys() if key.renews}


def _refused(nc, secret: str) -> int:
    with pytest.raises(WebSocketDenialResponse) as err, _open(nc, secret):
        pass
    return err.value.status_code


def test_rotate_key_answers_the_secret_once_and_never_logs_it(native_client, caplog, monkeypatch):
    nc = native_client
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(route, "RECHECK_SECONDS", 0.05)
    with _open(nc, nc.secret) as ws:
        result = _rotate(ws)
        assert result["ok"] is True and result["id"] == 7
        renewed = result["key"]
        assert renewed["secret"].startswith(KEY_PREFIX)
        # The connection stays on the old key, which still works meanwhile.
        with _open(nc, nc.secret) as again:
            assert again.receive_json()["type"] == "hello"
        with _open(nc, renewed["secret"]) as new:
            assert new.receive_json()["type"] == "hello"
        # Its first use retired the old key, and the old connection with it.
        assert _close_code(ws) == 4001
    assert _refused(nc, nc.secret) == 401
    assert renewed["secret"] not in caplog.text
    assert renewed["secret"] not in nc.keys._path.read_text(encoding="utf-8")
    assert any(renewed["id"] in r.getMessage() for r in caplog.records if r.levelno == logging.INFO)


def test_the_key_renewed_is_the_connections_never_one_named(native_client):
    nc = native_client
    other = nc.keys.create("Other", "pawel", KeyScope.INTEGRATION, 30)[0]
    with _open(nc, nc.secret) as ws:
        result = _rotate(ws, key=other.id, key_id=other.id)
    assert result["ok"] is True
    assert _renewals(nc) == {result["key"]["id"]: nc.key.id}
    assert {k.name for k in nc.keys.list_keys()} >= {nc.key.name, "Other"}
    assert [k.name for k in nc.keys.list_keys()].count("Other") == 1


def test_rotate_key_is_rate_limited(native_client, monkeypatch):
    nc = native_client
    with _open(nc, nc.secret) as ws:
        assert ws.receive_json()["type"] == "hello"
        monkeypatch.setattr(rate_limit.key_rate_limiter, "hit", lambda key_id: False)
        ws.send_json({"type": "rotate_key", "id": "r1"})
        assert ws.receive_json() == {"type": "result", "id": "r1", "ok": False, "error": "rate_limited"}
    assert _renewals(nc) == {}


def test_a_revoked_key_cannot_renew_itself(native_client):
    nc = native_client
    with _open(nc, nc.secret) as ws:
        assert ws.receive_json()["type"] == "hello"
        nc.keys.revoke(nc.key.id)
        ws.send_json({"type": "rotate_key", "id": 1})
        assert _close_code(ws) == 4001
    assert _renewals(nc) == {}


@pytest.mark.parametrize("request_id", [None, 1.5, [1], {"a": 1}])
def test_a_rotate_key_without_a_usable_id_closes_1003(native_client, request_id):
    nc = native_client
    with _open(nc, nc.secret) as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_json({"type": "rotate_key"} if request_id is None else {"type": "rotate_key", "id": request_id})
        assert _close_code(ws) == 1003
    assert _renewals(nc) == {}


def test_renewing_reports_api_key_created(native_client):
    nc = native_client
    with _open(nc, nc.secret) as ws:
        _rotate(ws)
    created = [kw for kind, kw in nc.events if kind == "api_key_created"]
    assert len(created) == 1
    assert created[0]["username"] == "pawel"
    assert created[0]["where"] == f"'{nc.key.name}', renewed over the native API"


def test_a_store_that_cannot_write_answers_internal(native_client, monkeypatch):
    from boneio.core.auth.api_keys import ApiKeyError

    nc = native_client

    def broken(key_id):
        raise ApiKeyError("disk full")

    monkeypatch.setattr(nc.keys, "rotate", broken)
    with _open(nc, nc.secret) as ws:
        assert _rotate(ws) == {"type": "result", "id": 7, "ok": False, "error": "internal"}
    assert not [kind for kind, _ in nc.events if kind == "api_key_created"]


def test_rotate_key_example_matches_the_doc(native_client, doc_examples):
    nc = native_client
    example = doc_examples["rotate_key"]
    answer = load_labelled_examples()["rotate_key-result"]
    with _open(nc, nc.secret) as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_json(example)
        result = ws.receive_json()
    assert set(result) == set(answer) and set(result["key"]) == set(answer["key"])
    assert (result["type"], result["id"], result["ok"]) == (answer["type"], example["id"], answer["ok"])
    assert answer["key"]["secret"].startswith(KEY_PREFIX)

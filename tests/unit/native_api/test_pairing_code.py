"""Pairing with a code: the wire format both sides compute, who may issue, and every way it is refused."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from boneio.core.auth.api_keys import KeyScope
from boneio.core.native_api import pairing_code as pc
from boneio.core.native_api.pairing_code import ALPHABET, PairingCodes, b64, client_answer, controller_proof, unb64
from boneio.webui import rate_limit
from boneio.webui.routes import native_api as route

R = bytes.fromhex("0102030405060708090a")
NONCE = bytes(range(32))
CA = bytes.fromhex("3003020101")
SECRET = "bk_example_secret"


def raw_of(code: str) -> bytes:
    """The code's 10 bytes back from its written form."""
    text = code.removeprefix("HA-").removeprefix("BB-").replace("-", "")
    return sum(ALPHABET.index(c) << (5 * (15 - i)) for i, c in enumerate(text)).to_bytes(10, "big")


@pytest.fixture(autouse=True)
def clean():
    pc.codes._held = None
    rate_limit.pairing_rate_limiter._failures.clear()
    route._forgot_at = float("-inf")
    yield
    pc.codes._held = None
    rate_limit.pairing_rate_limiter._failures.clear()


# ------------------------------------------------------------------ the specification's test vector


def test_the_vector():
    assert pc.format_code(R) == "HA-04106-1050r-3gg28a"
    assert pc._key(R).hex() == "70296cc91aa0239fc2c7e3a5b32064ed0be26e2ccd54fff49fa7d8de317c0b25"
    assert b64(NONCE) == "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
    assert b64(client_answer(R, "pinned", CA, NONCE)) == "ecYtedkb-yvjAnHvp2NfdkTKhU1texXgHNbjYE9hcmQ"
    assert b64(controller_proof(R, "pinned", CA, NONCE, SECRET)) == "7sj6zida4zwsZnIl3mWk5viKEEtk69ml6u39-rxjlvg"
    assert b64(client_answer(R, "hostname", b"", NONCE)) == "L8T0C-7XCWTqPeSNE8EFD0FRZz0sZ3hEp_evbhmcbGc"
    assert b64(controller_proof(R, "hostname", b"", NONCE, SECRET)) == "r1Q9pH6VNumRLFeGD0pNdXah95GF-e3zpTlMeKUvf9s"


def test_unb64_takes_only_unpadded_base64url():
    assert unb64("AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8") == NONCE
    for bad in ("AA==", "a+b", "é", 5, "A"):
        with pytest.raises(ValueError):
            unb64(bad)


# ------------------------------------------------------------------ the holder


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_code_is_good_for_ten_minutes():
    clock = Clock()
    held = PairingCodes(clock)
    code, expires = held.issue("pawel")
    assert datetime.fromisoformat(expires) == datetime.fromtimestamp(1600.0, UTC)
    answer = client_answer(raw_of(code), "pinned", CA, NONCE)
    clock.now = 1599.0
    assert held.verify("pinned", CA, NONCE, answer) is not None
    code, _ = held.issue("pawel")
    clock.now = 2200.0
    assert held.verify("pinned", CA, NONCE, client_answer(raw_of(code), "pinned", CA, NONCE)) is None
    assert not held.active()


def test_a_code_works_once_and_a_wrong_answer_does_not_use_it_up():
    held = PairingCodes()
    code, _ = held.issue("pawel")
    right = client_answer(raw_of(code), "pinned", CA, NONCE)
    assert held.verify("pinned", CA, NONCE, bytes(32)) is None
    assert held.verify("pinned", CA, NONCE, right)[0] == "pawel"
    assert held.verify("pinned", CA, NONCE, right) is None


def test_a_new_code_replaces_the_old():
    held = PairingCodes()
    first, _ = held.issue("pawel")
    second, _ = held.issue("druga")
    assert first != second
    assert held.verify("pinned", CA, NONCE, client_answer(raw_of(first), "pinned", CA, NONCE)) is None
    assert held.verify("pinned", CA, NONCE, client_answer(raw_of(second), "pinned", CA, NONCE))[0] == "druga"


def test_the_code_has_the_written_form():
    import re
    code, _ = PairingCodes().issue("pawel")
    assert re.fullmatch(r"HA-[0-9a-hjkmnp-tv-z]{5}-[0-9a-hjkmnp-tv-z]{5}-[0-9a-hjkmnp-tv-z]{6}", code)


def test_a_controller_code_starts_with_bb():
    held = PairingCodes()
    code, _ = held.issue("pawel", KeyScope.CONTROLLER)
    assert code.startswith("BB-")
    answer = client_answer(raw_of(code), "pinned", CA, NONCE)
    assert held.verify("pinned", CA, NONCE, answer) == ("pawel", raw_of(code), KeyScope.CONTROLLER)


def test_a_kind_no_code_is_for_leaves_the_held_one():
    held = PairingCodes()
    code, _ = held.issue("pawel")
    with pytest.raises(KeyError):
        held.issue("pawel", KeyScope.WRITE)
    answer = client_answer(raw_of(code), "pinned", CA, NONCE)
    assert held.verify("pinned", CA, NONCE, answer) == ("pawel", raw_of(code), KeyScope.INTEGRATION)


# ------------------------------------------------------------------ the routes


def issue(nc, headers=None) -> bytes:
    answer = nc.tc.post(route.PAIRING_CODE_PATH, headers=headers or nc.panel.admin)
    assert answer.status_code == 200, answer.text
    return raw_of(answer.json()["code"])


def pair_body(nc, raw: bytes, name: str = "Home Assistant", trust: str = "pinned", der: bytes | None = None) -> dict:
    if der is None:
        der = x509.load_pem_x509_certificate(nc.tc.get(route.PAIRING_PATH).json()["ca"].encode()).public_bytes(
            serialization.Encoding.DER)
    return {"client_nonce": b64(NONCE), "name": name, "answer": b64(client_answer(raw, trust, der, NONCE))}


def test_an_administrator_issues_a_code(native_client):
    answer = native_client.tc.post(route.PAIRING_CODE_PATH, headers=native_client.panel.admin)
    body = answer.json()
    assert answer.status_code == 200
    assert set(body) == {"code", "expires_at"}
    assert body["code"].startswith("HA-")
    assert datetime.fromisoformat(body["expires_at"]) > datetime.now(UTC)


def test_a_controller_code_makes_a_controller_key(native_client):
    nc = native_client
    issued = nc.tc.post(route.PAIRING_CODE_PATH, headers=nc.panel.admin, json={"scope": "controller"})
    assert issued.status_code == 200, issued.text
    assert issued.json()["code"].startswith("BB-")
    # What the client asks for changes nothing: the kind is the administrator's choice.
    body = pair_body(nc, raw_of(issued.json()["code"]), "Garage") | {"scope": "integration"}
    made = nc.tc.post(route.PAIR_PATH, json=body).json()
    assert made["key"]["scope"] == "controller"
    assert made["key"]["permissions"] == {"control": True}
    assert nc.keys.authenticate(made["secret"]).scope is KeyScope.CONTROLLER
    kind, event = nc.events[-1]
    assert kind == "api_key_created" and "controller" in event["where"]


def test_a_client_cannot_ask_for_another_kind_than_the_code_is_for(native_client):
    nc = native_client
    body = pair_body(nc, issue(nc)) | {"scope": "controller"}
    assert nc.tc.post(route.PAIR_PATH, json=body).json()["key"]["scope"] == "integration"


@pytest.mark.parametrize("sent", [
    {}, {"content": b""}, {"content": b"", "headers": {"content-type": "application/json"}},
    {"json": {}}, {"json": {"scope": "integration"}},
])
def test_a_code_without_a_body_is_for_home_assistant(native_client, sent):
    nc = native_client
    answer = nc.tc.post(route.PAIRING_CODE_PATH, **{**sent, "headers": nc.panel.admin | sent.get("headers", {})})
    assert answer.status_code == 200, answer.text
    assert answer.json()["code"].startswith("HA-")
    made = nc.tc.post(route.PAIR_PATH, json=pair_body(nc, raw_of(answer.json()["code"]))).json()
    assert made["key"]["scope"] == "integration"


@pytest.mark.parametrize("content", [
    b'{"scope": "write"}', b'{"scope": "read"}', b'{"scope": "nope"}', b'{"scope": null}', b'{"scope": 5}',
    b'["controller"]', b"not json",
])
def test_a_code_for_another_kind_is_422_and_keeps_the_held_one(native_client, content):
    nc = native_client
    raw = issue(nc)
    held = pc.codes._held
    answer = nc.tc.post(route.PAIRING_CODE_PATH, content=content,
                        headers=nc.panel.admin | {"content-type": "application/json"})
    assert answer.status_code == 422, answer.text
    assert pc.codes._held == held
    assert nc.tc.post(route.PAIR_PATH, json=pair_body(nc, raw)).status_code == 200


def test_issuing_wants_an_administrator(native_client):
    nc = native_client
    assert nc.tc.post(route.PAIRING_CODE_PATH).status_code == 401
    assert nc.tc.post(route.PAIRING_CODE_PATH, headers=nc.panel.viewer).status_code == 403
    assert nc.tc.post(route.PAIRING_CODE_PATH, headers={"Authorization": f"Bearer {nc.secret}"}).status_code in (401, 403)
    assert not pc.codes.active()


def test_a_new_code_in_the_panel_voids_the_old(native_client):
    nc = native_client
    old = issue(nc)
    issue(nc)
    answer = nc.tc.post(route.PAIR_PATH, json=pair_body(nc, old))
    assert (answer.status_code, answer.json()["code"]) == (401, "wrong_code")


def test_pairing_gives_a_key_and_the_proof(native_client):
    nc = native_client
    raw = issue(nc, nc.panel.admin)
    answer = nc.tc.post(route.PAIR_PATH, json=pair_body(nc, raw, "HA salon"))
    body = answer.json()
    assert answer.status_code == 200, body
    assert set(body) == {"key", "secret", "proof"}
    der = x509.load_pem_x509_certificate(nc.tc.get(route.PAIRING_PATH).json()["ca"].encode()).public_bytes(
        serialization.Encoding.DER)
    assert body["proof"] == b64(controller_proof(raw, "pinned", der, NONCE, body["secret"]))
    assert body["key"]["name"] == "HA salon"
    assert body["key"]["scope"] == "integration"
    assert body["key"]["owner"] == "pawel"
    assert nc.keys.authenticate(body["secret"]) is not None
    assert ("api_key_created", ) == tuple(k for k, _ in nc.events[-1:])
    assert nc.events[-1][1]["username"] == "pawel" and nc.events[-1][1]["client"]


def test_the_key_belongs_to_whoever_issued_the_code(native_client):
    nc = native_client
    from boneio.webui.middleware.auth import issue_token
    other = {"Authorization": f"Bearer {issue_token(nc.users.get_user('druga'))}"}
    raw = issue(nc, other)
    assert nc.tc.post(route.PAIR_PATH, json=pair_body(nc, raw)).json()["key"]["owner"] == "druga"


def test_hostname_trust_binds_an_empty_authority(native_client, monkeypatch):
    from boneio.core.security import certificate as certs
    nc = native_client
    nc.app.state.config_helper.cloud_registration = False
    monkeypatch.setattr(certs, "installed", lambda: object())
    route.forget_pairing()
    raw = issue(nc)
    body = nc.tc.post(route.PAIR_PATH, json=pair_body(nc, raw, trust="hostname", der=b"")).json()
    assert body["proof"] == b64(controller_proof(raw, "hostname", b"", NONCE, body["secret"]))


def test_a_code_is_used_once(native_client):
    nc = native_client
    raw = issue(nc)
    assert nc.tc.post(route.PAIR_PATH, json=pair_body(nc, raw)).status_code == 200
    again = nc.tc.post(route.PAIR_PATH, json=pair_body(nc, raw))
    assert (again.status_code, again.json()["code"]) == (409, "no_pairing_code")


def test_an_answer_for_another_authority_is_refused_and_forgets_the_pairing(native_client, monkeypatch):
    """The intruder's authority was what the client saw: its answer fails here, and no key is made."""
    nc = native_client
    raw = issue(nc)
    forgotten = []
    monkeypatch.setattr(route, "forget_pairing", lambda: forgotten.append(1))
    keys_before = len(nc.keys.list_keys())
    answer = nc.tc.post(route.PAIR_PATH, json=pair_body(nc, raw, der=b"someone else's authority"))
    assert (answer.status_code, answer.json()["code"]) == (401, "wrong_code")
    assert "secret" not in answer.text
    assert len(nc.keys.list_keys()) == keys_before
    assert forgotten == [1]
    assert pc.codes.active()


def test_without_a_code_is_409(native_client):
    nc = native_client
    answer = nc.tc.post(route.PAIR_PATH, json=pair_body(nc, R))
    assert (answer.status_code, answer.json()["code"]) == (409, "no_pairing_code")


def test_the_routes_are_not_there_when_the_api_is_off(native_client):
    nc = native_client
    raw = issue(nc)
    body = pair_body(nc, raw)
    route.set_native_bus(None)
    assert nc.tc.post(route.PAIRING_CODE_PATH, headers=nc.panel.admin).status_code == 404
    assert nc.tc.post(route.PAIR_PATH, json=body).status_code == 404


def test_plain_http_is_refused(native_client):
    nc = native_client
    raw = issue(nc)
    answer = nc.tc.post(f"http://testserver{route.PAIR_PATH}", json=pair_body(nc, raw))
    assert (answer.status_code, answer.json()["code"]) == (403, "https_required")
    assert pc.codes.active()


def test_the_pair_route_needs_no_login(native_client):
    """Exempt from the login: the answer is the route's own, not the middleware's 401."""
    nc = native_client
    assert route.PAIR_PATH in __import__("boneio.webui.middleware.policy", fromlist=["x"])._EXEMPT_PATHS
    assert nc.tc.post(route.PAIR_PATH, json={}).status_code != 401
    assert route.PAIRING_CODE_PATH not in __import__("boneio.webui.middleware.policy", fromlist=["x"])._EXEMPT_PATHS


def test_an_oversized_body_is_refused_before_the_route(native_client):
    """The application caps what a route without a login reads; a pairing body is a few hundred bytes."""
    nc = native_client
    issue(nc)
    answer = nc.tc.post(route.PAIR_PATH, content=b"x" * (65 * 1024), headers={"content-type": "application/json"})
    assert answer.status_code == 413
    assert pc.codes.active()


def test_without_a_code_the_body_is_not_even_read(native_client):
    """No code issued: refused as such, whatever the body holds."""
    answer = native_client.tc.post(route.PAIR_PATH, content=b"not json", headers={"content-type": "application/json"})
    assert (answer.status_code, answer.json()["code"]) == (409, "no_pairing_code")


@pytest.mark.parametrize("name", ["", "   ", "x" * 65, "bad\nname", "tab\tname", "nul\x00", 5, None])
def test_a_bad_name_is_422_and_not_echoed(native_client, name):
    nc = native_client
    raw = issue(nc)
    body = pair_body(nc, raw)
    body["name"] = name
    answer = nc.tc.post(route.PAIR_PATH, json=body)
    assert answer.status_code == 422
    assert answer.json() == {"detail": "invalid_request", "code": "invalid_request"}
    assert pc.codes.active()


def test_a_name_of_sixty_four_is_taken(native_client):
    nc = native_client
    raw = issue(nc)
    assert nc.tc.post(route.PAIR_PATH, json=pair_body(nc, raw, "x" * 64)).status_code == 200


@pytest.mark.parametrize("change", [{"client_nonce": "AA"}, {"answer": "***"}, {"answer": "AA"}])
def test_a_badly_shaped_request_is_422(native_client, change):
    nc = native_client
    body = pair_body(nc, issue(nc)) | change
    assert nc.tc.post(route.PAIR_PATH, json=body).status_code == 422
    assert nc.tc.post(route.PAIR_PATH, content=b"[1]", headers={"content-type": "application/json"}).status_code == 422
    assert nc.tc.post(route.PAIR_PATH, content=b"nope").status_code == 422


def test_wrong_answers_are_slowed_not_locked_out(native_client):
    nc = native_client
    raw = issue(nc)
    wrong = pair_body(nc, raw, der=b"x")
    for _ in range(rate_limit.PAIRING_MAX_ATTEMPTS):
        assert nc.tc.post(route.PAIR_PATH, json=wrong).status_code == 401
    slowed = nc.tc.post(route.PAIR_PATH, json=pair_body(nc, raw))
    assert slowed.status_code == 429
    assert int(slowed.headers["Retry-After"]) >= 1
    assert pc.codes.active()
    rate_limit.pairing_rate_limiter._failures.clear()
    assert nc.tc.post(route.PAIR_PATH, json=pair_body(nc, raw)).status_code == 200


def test_the_code_never_reaches_the_log(native_client, caplog):
    nc = native_client
    caplog.set_level(logging.DEBUG)
    code = nc.tc.post(route.PAIRING_CODE_PATH, headers=nc.panel.admin).json()["code"]
    raw = raw_of(code)
    nc.tc.post(route.PAIR_PATH, json=pair_body(nc, raw, der=b"x"))
    body = nc.tc.post(route.PAIR_PATH, json=pair_body(nc, raw)).json()
    text = caplog.text
    plain = code.removeprefix("HA-").replace("-", "")
    for secret in (code, plain, raw.hex(), b64(raw), pc._key(raw).hex(), body["secret"], body["proof"],
                   pair_body(nc, raw)["answer"]):
        assert secret not in text


def test_wrong_answers_forget_the_pairing_once_a_minute(native_client, monkeypatch):
    nc = native_client
    raw = issue(nc)
    forgotten = []
    monkeypatch.setattr(route, "forget_pairing", lambda: forgotten.append(1))
    now = [1000.0]
    monkeypatch.setattr(route.time, "monotonic", lambda: now[0])
    wrong = pair_body(nc, raw, der=b"x")
    for _ in range(3):
        assert nc.tc.post(route.PAIR_PATH, json=wrong).status_code == 401
    assert forgotten == [1]
    now[0] += route.FORGET_EVERY
    nc.tc.post(route.PAIR_PATH, json=wrong)
    assert forgotten == [1, 1]


def test_two_calls_with_the_same_answer_make_one_key(native_client):
    import threading
    nc = native_client
    body = pair_body(nc, issue(nc))
    before = len(nc.keys.list_keys())
    results = []
    barrier = threading.Barrier(2)

    def call():
        barrier.wait()
        results.append(nc.tc.post(route.PAIR_PATH, json=body).status_code)

    threads = [threading.Thread(target=call) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [200, 409]
    assert len(nc.keys.list_keys()) == before + 1


def test_an_issuer_demoted_meanwhile_gets_no_key_and_the_code_is_spent(native_client):
    from boneio.core.auth.models import Role
    nc = native_client
    from boneio.webui.middleware.auth import issue_token
    other = {"Authorization": f"Bearer {issue_token(nc.users.get_user('druga'))}"}
    body = pair_body(nc, issue(nc, other))
    nc.users.get_user("druga").role = Role.VIEWER
    before = len(nc.keys.list_keys())
    answer = nc.tc.post(route.PAIR_PATH, json=body)
    assert (answer.status_code, answer.json()["code"]) == (409, "no_pairing_code")
    assert len(nc.keys.list_keys()) == before
    assert not pc.codes.active()


def test_a_key_that_cannot_be_written_is_500_and_logs_no_code(native_client, monkeypatch, caplog):
    nc = native_client
    raw = issue(nc)
    body = pair_body(nc, raw)

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(nc.keys, "create", broken)
    answer = nc.tc.post(route.PAIR_PATH, json=body)
    assert (answer.status_code, answer.json()["code"]) == (500, "internal")
    assert "secret" not in answer.text
    assert raw.hex() not in caplog.text and b64(raw) not in caplog.text


def test_issuing_wants_a_recent_password(native_client):
    import time

    from boneio.webui.middleware.auth import REAUTH_WINDOW, create_token
    nc = native_client
    old = int(time.time() - REAUTH_WINDOW.total_seconds() - 60)
    stale = {"Authorization": f"Bearer {create_token({'sub': 'pawel', 'role': 'admin', 'auth_time': old})}"}
    answer = nc.tc.post(route.PAIRING_CODE_PATH, headers=stale)
    assert (answer.status_code, answer.json()["code"]) == (403, "reauth_required")
    assert not pc.codes.active()

"""Pairing: what a client is told before it has any credential, and the native API only over TLS."""

from __future__ import annotations

import asyncio
import base64
import re
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from starlette.datastructures import Headers
from starlette.testclient import WebSocketDenialResponse

from boneio.core.security import certificate as certs
from boneio.core.security.certificate import comparison_code
from boneio.webui import rate_limit
from boneio.webui.routes import native_api as route

from .conftest import make_ca

PAIRING = route.PAIRING_PATH


def test_the_code_is_the_root_fingerprint_in_base32(ca_pem):
    fp = x509.load_pem_x509_certificate(ca_pem).fingerprint(hashes.SHA256())
    assert comparison_code(ca_pem).replace("-", "") == base64.b32encode(fp[:10]).decode()
    assert re.fullmatch(r"[A-Z2-7]{4}(-[A-Z2-7]{4}){3}", comparison_code(ca_pem))


def test_pairing_answers_without_a_login_with_the_ca_and_its_code(native_client, ca_pem):
    answer = native_client.tc.get(PAIRING)
    assert answer.status_code == 200
    assert answer.json() == {"trust": "pinned", "ca": ca_pem.decode(), "code": comparison_code(ca_pem)}


def test_the_answer_names_neither_serial_nor_controller(native_client):
    helper = native_client.bus.native._helper
    answer = native_client.tc.get(PAIRING)
    assert set(answer.json()) == {"trust", "ca", "code"}
    for told in (helper.serial_number, helper.name, "boneIO"):
        assert told not in answer.text


def test_only_the_certificate_goes_out_of_what_the_helper_read(native_client, ca_pem, monkeypatch):
    monkeypatch.setattr(certs, "root_ca", lambda: b"noise from the helper\n" + ca_pem + b"more\n")
    assert native_client.tc.get(PAIRING).json()["ca"] == ca_pem.decode()


def test_an_uploaded_certificate_means_hostname_trust_and_no_code(native_client, monkeypatch):
    native_client.app.state.config_helper.cloud_registration = False
    monkeypatch.setattr(certs, "installed", lambda: object())
    monkeypatch.setattr(certs, "root_ca", lambda: pytest.fail("the authority is not asked for"))
    assert native_client.tc.get(PAIRING).json() == {"trust": "hostname", "ca": None, "code": None}


def test_cloud_registration_keeps_pinning_the_controllers_ca(native_client, monkeypatch):
    native_client.app.state.config_helper.cloud_registration = True
    monkeypatch.setattr(certs, "installed", lambda: object())
    assert native_client.tc.get(PAIRING).json()["trust"] == "pinned"


def test_no_ca_yet_is_503(native_client, monkeypatch):
    monkeypatch.setattr(certs, "root_ca", lambda: None)
    answer = native_client.tc.get(PAIRING)
    assert (answer.status_code, answer.json()["code"]) == (503, "ca_not_ready")


def test_an_authority_that_does_not_parse_is_503(native_client, monkeypatch):
    monkeypatch.setattr(certs, "root_ca", lambda: b"not a certificate")
    assert native_client.tc.get(PAIRING).status_code == 503


def test_a_certificate_that_is_no_authority_gets_no_code(native_client, monkeypatch):
    """A code over a certificate that cannot sign another would have a person confirm nothing."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "not an authority")])
    now = datetime.now(UTC)
    leaf = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    monkeypatch.setattr(certs, "root_ca", lambda: leaf.public_bytes(serialization.Encoding.PEM))
    answer = native_client.tc.get(PAIRING)
    assert (answer.status_code, answer.json()["code"]) == (503, "ca_not_ready")


def test_a_second_certificate_in_the_root_file_never_goes_out(native_client, ca_pem, monkeypatch):
    """The answer is the one certificate the code is computed from, re-encoded, whatever else the file holds."""
    monkeypatch.setattr(certs, "root_ca", lambda: ca_pem + make_ca("another root"))
    told = native_client.tc.get(PAIRING).json()
    assert told == {"trust": "pinned", "ca": ca_pem.decode(), "code": comparison_code(ca_pem)}
    assert told["ca"].count("BEGIN CERTIFICATE") == 1


def _counting(monkeypatch, answer: bytes | None) -> list[int]:
    """root_ca as slow as a helper, counting its calls."""
    calls: list[int] = []

    def read() -> bytes | None:
        calls.append(1)
        time.sleep(0.05)
        return answer

    monkeypatch.setattr(certs, "root_ca", read)
    return calls


@pytest.mark.parametrize(("pem", "status", "ttl"), [(make_ca(), 200, "PAIRING_TTL"), (None, 503, "NOT_READY_TTL")])
async def test_the_helper_is_asked_once_a_minute(monkeypatch, pem, status, ttl):
    """Concurrent askers share one read, later ones take it from memory until it is old."""
    monkeypatch.setattr(certs, "installed", lambda: None)
    monkeypatch.setattr(route, ttl, 0.5)
    route.set_native_bus(None)   # nothing remembered
    calls = _counting(monkeypatch, pem)
    helper = type("Helper", (), {"cloud_registration": False})()

    answers = await asyncio.gather(*(route.pairing_answer(helper) for _ in range(5)))
    for _ in range(15):
        answers.append(await route.pairing_answer(helper))
    assert {status_ for status_, _ in answers} == {status}
    assert len(calls) == 1

    await asyncio.sleep(0.6)
    await route.pairing_answer(helper)
    assert len(calls) == 2


async def test_an_asker_that_leaves_does_not_cost_a_second_read(monkeypatch):
    """A request cancelled while the authority is read leaves the read going, for the next asker."""
    monkeypatch.setattr(certs, "installed", lambda: None)
    route.set_native_bus(None)
    calls = _counting(monkeypatch, make_ca())
    helper = type("Helper", (), {"cloud_registration": False})()
    first = asyncio.create_task(route.pairing_answer(helper))
    await asyncio.sleep(0.01)
    first.cancel()
    status, _ = await route.pairing_answer(helper)
    assert status == 200
    assert len(calls) == 1


def test_twenty_requests_ask_the_helper_once(native_client, monkeypatch):
    calls = _counting(monkeypatch, make_ca())
    for _ in range(20):
        assert native_client.tc.get(PAIRING).status_code == 200
    assert len(calls) == 1


def test_a_new_certificate_is_seen_at_once(native_client, monkeypatch):
    native_client.app.state.config_helper.cloud_registration = False
    assert native_client.tc.get(PAIRING).json()["trust"] == "pinned"
    monkeypatch.setattr(certs, "installed", lambda: object())
    assert native_client.tc.get(PAIRING).json()["trust"] == "pinned"   # remembered
    route.forget_pairing()
    assert native_client.tc.get(PAIRING).json()["trust"] == "hostname"


def test_a_read_overtaken_by_a_change_is_not_remembered(monkeypatch):
    """A certificate installed while the authority is being read: that answer is not kept."""

    async def scenario() -> list[int]:
        calls = _counting(monkeypatch, make_ca())
        helper = type("Helper", (), {"cloud_registration": False})()
        reading = asyncio.create_task(route.pairing_answer(helper))
        await asyncio.sleep(0.01)
        route.forget_pairing()
        await reading
        await route.pairing_answer(helper)
        return calls

    monkeypatch.setattr(certs, "installed", lambda: None)
    route.set_native_bus(None)
    assert len(asyncio.run(scenario())) == 2


async def test_the_certificate_routes_and_the_cloud_switch_forget_the_answer(monkeypatch):
    from boneio.webui.routes import config_core, security

    monkeypatch.setattr(security, "_restart_proxy", AsyncMock(return_value=True))
    monkeypatch.setattr(security, "_reached_by", lambda: [])
    monkeypatch.setattr(certs, "inspect", lambda *a, **kw: SimpleNamespace(to_dict=dict))
    monkeypatch.setattr(certs, "install", lambda cert, key: None)
    monkeypatch.setattr(certs, "remove", lambda: True)
    monkeypatch.setattr("boneio.core.cloud.set_enabled", AsyncMock(return_value="started"))
    upload = SimpleNamespace(read=AsyncMock(return_value=b"pem"))
    helper = SimpleNamespace(config_helper=SimpleNamespace())

    for change in (
        lambda: security.upload_certificate(certificate=upload, key=upload),
        security.delete_certificate,
        lambda: config_core._apply_cloud_toggle(SimpleNamespace(manager=helper), {}, {"cloud": {"enabled": True}}),
    ):
        route._pairing = (float("inf"), 200, {"trust": "pinned"})
        await change()
        assert route._pairing is None


# ------------------------------------------------------------------ HTTPS only


def test_plain_http_is_refused_before_any_key_lookup(native_client, monkeypatch):
    nc = native_client
    looked: list[str] = []
    monkeypatch.setattr(nc.keys, "authenticate", lambda secret: looked.append("authenticate"))
    monkeypatch.setattr(rate_limit.key_rate_limiter, "hit", lambda key_id: looked.append("hit"))
    monkeypatch.setattr(certs, "root_ca", lambda: looked.append("root_ca"))

    answer = nc.tc.get(f"http://testserver{PAIRING}")
    assert (answer.status_code, answer.json()["code"]) == (403, "https_required")

    for headers in ({"Authorization": f"Bearer {nc.secret}"},
                    {"Authorization": f"Bearer {nc.secret}", "X-Forwarded-Proto": "http"}):
        with pytest.raises(WebSocketDenialResponse) as refused, \
                nc.tc.websocket_connect(f"ws://testserver{route.WS_PATH}", headers=headers):
            pass
        assert (refused.value.status_code, refused.value.json()["code"]) == (403, "https_required")
    assert looked == []


def test_a_forwarded_https_is_let_through(native_client):
    nc = native_client
    assert nc.tc.get(f"http://testserver{PAIRING}", headers={"X-Forwarded-Proto": "https"}).status_code == 200
    with nc.tc.websocket_connect(f"ws://testserver{route.WS_PATH}",
                                 headers={"Authorization": f"Bearer {nc.secret}", "X-Forwarded-Proto": "https"}) as ws:
        assert ws.receive_json()["type"] == "hello"


@pytest.mark.parametrize(
    ("forwarded", "scheme", "host", "secure"),
    [
        # The proxy's word decides, from wherever it comes.
        ("http", "http", "127.0.0.1", False),
        ("http", "https", "192.168.1.20", False),
        ("https", "http", "192.168.1.20", True),
        ("HTTPS", "ws", "192.168.1.20", True),
        ("https, http", "http", "192.168.1.20", False),
        ("", "https", "127.0.0.1", False),
        # Without it: the scheme, or the loopback.
        (None, "https", "192.168.1.20", True),
        (None, "wss", "192.168.1.20", True),
        (None, "http", "192.168.1.20", False),
        (None, "ws", "192.168.1.20", False),
        (None, "http", "127.0.0.1", True),
        (None, "ws", "::1", True),
        (None, "http", "testclient", False),
        (None, "http", None, False),
    ],
)
def test_secure_transport(forwarded, scheme, host, secure):
    headers = Headers({} if forwarded is None else {"x-forwarded-proto": forwarded})
    assert route.secure_transport(headers, scheme, host) is secure


def test_forwarded_http_is_refused_even_from_loopback():
    assert route.secure_transport(Headers({"x-forwarded-proto": "http"}), "http", "127.0.0.1") is False


def test_loopback_without_forwarding_is_allowed():
    assert route.secure_transport(Headers({}), "http", "127.0.0.1") is True


def test_without_a_bus_pairing_is_not_there(native_client):
    route.set_native_bus(None)
    assert native_client.tc.get(PAIRING).status_code == 404

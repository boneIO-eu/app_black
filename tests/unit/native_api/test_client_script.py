"""The trial client's pair: the code it shows is checked, and only then is a password asked for."""

from __future__ import annotations

import argparse
import functools
import importlib.util
import ipaddress
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType

import pytest
from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from boneio.core.security.certificate import comparison_code

from .conftest import REPO

PASSWORD = "the-administrators-password"


@functools.cache
def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("native_api_client", REPO / "scripts" / "native_api_client.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _authority(name: str) -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False, key_encipherment=False,
                                     data_encipherment=False, key_agreement=False, key_cert_sign=True,
                                     crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    return key, cert


def _pem(cert: x509.Certificate) -> str:
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def _served_by(authority: tuple[ec.EllipticCurvePrivateKey, x509.Certificate], tmp_path: Path) -> ssl.SSLContext:
    """A server context with a certificate for 127.0.0.1 signed by ``authority``."""
    ca_key, ca = authority
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")]))
        .issuer_name(ca.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    (tmp_path / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "key.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(tmp_path / "cert.pem", tmp_path / "key.pem")
    return context


async def _pair(tmp_path, monkeypatch, capsys, serving, named, code_of=None) -> tuple[int, list[str], str]:
    """Run ``pair`` against a controller serving a chain of ``serving`` whose pairing answer names ``named``.

    The answer's code is ``named``'s, or ``code_of``'s.
    """
    logins: list[dict] = []
    code = comparison_code(_pem((code_of or named)[1]).encode())

    async def pairing(request):
        return web.json_response({"trust": "pinned", "ca": _pem(named[1]), "code": code})

    async def login(request):
        logins.append(await request.json())
        return web.json_response({"token": "a-session-token"})

    async def make_key(request):
        assert request.headers["Authorization"] == "Bearer a-session-token"
        return web.json_response({"key": {"id": "k1", "expires_at": "2027-12-12T00:00:00+00:00"},
                                  "secret": "boneio_pat_new"})

    app = web.Application()
    app.router.add_get("/api/native/pairing", pairing)
    app.router.add_post("/api/login", login)
    app.router.add_post("/api/api-keys", make_key)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=_served_by(serving, tmp_path))
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    asked: list[str] = []
    monkeypatch.setattr("builtins.input", lambda prompt="": asked.append(prompt) or ("yes" if "yes" in prompt else "pawel"))
    monkeypatch.setattr(_script().getpass, "getpass", lambda prompt="": asked.append(prompt) or PASSWORD)
    args = argparse.Namespace(url=f"wss://127.0.0.1:{port}/api/native/ws", ca_out=str(tmp_path / "root.crt"),
                              name="test client")
    try:
        status = await _script().pair(args)
    finally:
        await runner.cleanup()
    out = capsys.readouterr()
    assert PASSWORD not in out.out + out.err
    if logins:
        assert logins == [{"username": "pawel", "password": PASSWORD}]
    return status, asked, out.out + out.err


async def test_the_code_is_shown_for_the_authority_that_signed_the_chain(tmp_path, monkeypatch, capsys):
    controller = _authority("controller")
    status, asked, out = await _pair(tmp_path, monkeypatch, capsys, controller, controller)
    assert status == 0, out
    assert f"Comparison code: {comparison_code(_pem(controller[1]).encode())}" in out
    assert asked == ["Type yes to go on: ", "Administrator: ", "Password: "]
    assert (tmp_path / "root.crt").read_text(encoding="utf-8") == _pem(controller[1])
    assert "boneio_pat_new" in out


async def test_an_authority_that_did_not_sign_the_chain_gets_no_code_and_no_password(tmp_path, monkeypatch, capsys):
    """A man in the middle hands over the controller's real authority and code, and serves his own chain."""
    status, asked, out = await _pair(tmp_path, monkeypatch, capsys, _authority("intruder"), _authority("controller"))
    assert status == 1
    assert asked == []
    assert "Comparison code" not in out


async def test_a_code_that_is_not_the_authoritys_gets_no_password(tmp_path, monkeypatch, capsys):
    """A man in the middle serves his own authority with the controller's code, which the panel shows."""
    intruder = _authority("intruder")
    status, asked, out = await _pair(tmp_path, monkeypatch, capsys, intruder, intruder, code_of=_authority("controller"))
    assert status == 1
    assert asked == []
    assert "Comparison code" not in out


def test_the_script_computes_the_controllers_code(ca_pem):
    assert _script().comparison_code(ca_pem.decode()) == comparison_code(ca_pem)


@pytest.mark.parametrize("url", ["ws://127.0.0.1:8701/api/native/ws", "https://127.0.0.1/api/native/ws"])
async def test_pairing_needs_a_wss_address(url, capsys):
    assert await _script().pair(argparse.Namespace(url=url, ca_out="x", name="x")) == 2

"""Shared fixtures for the native API: the protocol document's examples, and
every kind of entity a controller announces."""

from __future__ import annotations

import functools
import importlib.util
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from boneio.core.auth.api_keys import ApiKey, ApiKeyStore, KeyScope
from boneio.core.auth.models import Role
from boneio.core.auth.store import USERS_FILENAME, UserStore
from boneio.core.config.config_helper import ConfigHelper

REPO = Path(__file__).resolve().parents[3]
DOC = REPO / "docs" / "NATIVE_API.md"
TEST_SERVER = REPO / "scripts" / "native_api_test_server.py"
CLIENT_SCRIPT = REPO / "scripts" / "native_api_client.py"
#: An integration key with the default permissions, for a bus that no socket opened.
A_KEY = ApiKey("a-key", "a key", "pawel", KeyScope.INTEGRATION, "", "", "")
SECRET = "test-secret-for-native-api-tests-32-bytes"
_JSON_BLOCK = re.compile(r"^```json\n(.*?)^```", re.MULTILINE | re.DOTALL)
_LABELLED_BLOCK = re.compile(r"^```json ([\w-]+)\n(.*?)^```", re.MULTILINE | re.DOTALL)


@functools.cache
def load_test_server() -> ModuleType:
    """``scripts/native_api_test_server.py``, loaded once."""
    spec = importlib.util.spec_from_file_location("native_api_test_server", TEST_SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@functools.cache
def load_client_script() -> ModuleType:
    """``scripts/native_api_client.py``, loaded once."""
    spec = importlib.util.spec_from_file_location("native_api_client", CLIENT_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_helper(serial: str = "blk_test01", **kwargs: Any) -> ConfigHelper:
    """A controller's configuration with one area, ``salon``."""
    helper = ConfigHelper(name="black", serial_override=serial, **kwargs)
    helper.set_areas([{"id": "salon", "name": "Salon"}])
    return helper


@pytest.fixture
def helper() -> ConfigHelper:
    return make_helper()


@pytest.fixture
def catalogue(helper: ConfigHelper) -> dict[str, tuple[str, dict[str, Any]]]:
    """Every kind of entity, name -> (platform, discovery payload), as the controller builds it."""
    return {name: (platform, payload) for name, (platform, _, payload) in load_test_server().profile(helper).items()}


def make_ca(name: str = "boneIO Black test root") -> bytes:
    """A self-signed certificate authority, as PEM."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject).issuer_name(subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM)


@pytest.fixture(scope="session")
def ca_pem() -> bytes:
    return make_ca()


def load_doc_examples() -> dict[str, dict[str, Any]]:
    """Every ```json block of the protocol document, keyed by its message ``type``.

    Each block is one complete message; a second example of the same type is
    an error, so the document cannot hold two answers to "what does it look like".
    """
    examples: dict[str, dict[str, Any]] = {}
    for block in _JSON_BLOCK.findall(DOC.read_text(encoding="utf-8")):
        message = json.loads(block)
        kind = message["type"]
        assert kind not in examples, f"two examples of {kind!r}"
        examples[kind] = message
    return examples


def load_labelled_examples() -> dict[str, dict[str, Any]]:
    """Every ```json block of the protocol document with a label after ``json``, keyed by that label.

    These are second examples of a message type, such as the ``result`` of a
    particular request; ``load_doc_examples`` leaves them out.
    """
    examples: dict[str, dict[str, Any]] = {}
    for label, block in _LABELLED_BLOCK.findall(DOC.read_text(encoding="utf-8")):
        assert label not in examples, f"two examples labelled {label!r}"
        examples[label] = json.loads(block)
    return examples


@pytest.fixture
def doc_examples() -> dict[str, dict[str, Any]]:
    return load_doc_examples()


def received(client: Any) -> list[dict[str, Any]]:
    """Everything a client has waiting, as the socket would send it, parsed."""
    return [json.loads(text) for text in client.drain()]


@pytest.fixture
def bus(helper: ConfigHelper, caplog: pytest.LogCaptureFixture):
    """A ``NativeApiBus`` in a composite beside the local bus, as a controller without MQTT has it.

    ``announce(name)`` publishes a catalogue entry as ``Manager.publish_ha_discovery``
    does, ``hide(name)`` as ``Manager.announce_hidden`` does; ``connect(entities, scope)``
    adds a subscribed client. The composite swallows
    and logs a bus's exception, so any error it logged fails the test.
    """
    from boneio.core.messaging.composite import CompositeMessageBus
    from boneio.core.messaging.local import LocalMessageBus
    from boneio.core.native_api.bus import Client, NativeApiBus

    native = NativeApiBus(helper)
    local = LocalMessageBus()
    composite = CompositeMessageBus()
    composite.add_bus(local)
    composite.add_bus(native)
    manager = SimpleNamespace(message_bus=composite, receive_message=AsyncMock(), config_helper=helper)
    composite.set_manager(manager)
    profile = load_test_server().profile(helper)

    def discovery_topic(name: str) -> str:
        platform, object_id, _ = profile[name]
        return f"{helper.ha_discovery_prefix}/{platform}/{helper.serial_number}/{object_id}/config"

    def announce(name: str, payload: dict[str, Any] | None = None) -> None:
        composite.send_message(discovery_topic(name), profile[name][2] if payload is None else payload, retain=True)

    def entity_id(name: str) -> str:
        return profile[name][2]["unique_id"]

    def hide(name: str) -> None:
        native.announce_hidden(discovery_topic(name), profile[name][2])

    def connect(entities: list[str] | None = None, scope: KeyScope = KeyScope.INTEGRATION) -> Client:
        client = Client(scope=scope)
        native.clients.add(client)
        native.subscribe(client, entities)
        return client

    yield SimpleNamespace(
        native=native, local=local, composite=composite, manager=manager, profile=profile,
        publish=composite.send_message, announce=announce, hide=hide, discovery_topic=discovery_topic,
        entity_id=entity_id, connect=connect,
    )
    errors = [r.getMessage() for r in caplog.get_records("call")
              if r.name == "boneio.core.messaging.composite" and r.levelno >= logging.ERROR]
    assert not errors, errors


@pytest.fixture
def native_client(tmp_path, bus, monkeypatch, ca_pem):
    """The whole application over HTTPS, with an admin's key of every kind, a second admin, a viewer, and the bus.

``panel.admin`` and ``panel.viewer`` are the headers of a panel login.

    The controller's authority is ``ca_pem`` and no certificate of its own is
    installed: nothing reaches the root helper or this machine's Caddy.
    """
    from boneio.core.security import certificate as certs
    from boneio.webui import security_events
    from boneio.webui.app import app as module_app
    from boneio.webui.app import init_app
    from boneio.webui.middleware.auth import (
        issue_token,
        set_allow_anonymous,
        set_auth_config,
        set_key_store,
        set_user_store,
    )
    from boneio.webui.routes import native_api as route

    config = tmp_path / "config.yaml"
    config.write_text("web:\n  port: 8090\n", encoding="utf-8")
    users = UserStore(tmp_path / USERS_FILENAME)
    users.load()
    users.add_user("pawel", "dobre-haslo", Role.ADMIN)
    users.add_user("druga", "dobre-haslo", Role.ADMIN)
    users.add_user("gosc", "dobre-haslo", Role.VIEWER)
    # init_app adds its middleware to the module's application every time;
    # left there, each use of this fixture nests the whole stack once more.
    middleware = list(module_app.user_middleware)
    app = init_app(manager=MagicMock(), yaml_config_file=str(config),
                   config_helper=MagicMock(native_api_enabled=True), auth_config={}, jwt_secret=SECRET)
    keys = ApiKeyStore.beside(users)
    set_user_store(users)
    set_key_store(keys)
    route.set_native_bus(bus.native)
    monkeypatch.setattr(certs, "root_ca", lambda: ca_pem)
    monkeypatch.setattr(certs, "installed", lambda: None)
    events = []
    monkeypatch.setattr(security_events, "emit", lambda kind, **kw: events.append((kind, kw)))
    made = {scope: keys.create(f"key-{scope}", "pawel", scope, 365) for scope in KeyScope}
    try:
        with TestClient(app, base_url="https://testserver") as tc:
            yield SimpleNamespace(
                tc=tc, app=app, users=users, keys=keys, events=events, bus=bus,
                key=made[KeyScope.INTEGRATION][0], secret=made[KeyScope.INTEGRATION][1],
                secrets={scope: secret for scope, (_, secret) in made.items()},
                panel=SimpleNamespace(
                    admin={"Authorization": f"Bearer {issue_token(users.get_user('pawel'))}"},
                    viewer={"Authorization": f"Bearer {issue_token(users.get_user('gosc'))}"},
                ),
            )
    finally:
        route.set_native_bus(None)
        app.user_middleware[:] = middleware
        app.middleware_stack = None
        set_user_store(None)
        set_key_store(None)
        set_auth_config({})
        set_allow_anonymous(False)

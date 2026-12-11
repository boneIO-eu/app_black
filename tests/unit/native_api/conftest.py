"""Shared fixtures for the native API: the protocol document's examples, and
every kind of entity a controller announces."""

from __future__ import annotations

import functools
import importlib.util
import json
import logging
import re
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from boneio.core.config.config_helper import ConfigHelper

REPO = Path(__file__).resolve().parents[3]
DOC = REPO / "docs" / "NATIVE_API.md"
TEST_SERVER = REPO / "scripts" / "native_api_test_server.py"
_JSON_BLOCK = re.compile(r"^```json\n(.*?)^```", re.MULTILINE | re.DOTALL)


@functools.cache
def load_test_server() -> ModuleType:
    """``scripts/native_api_test_server.py``, loaded once."""
    spec = importlib.util.spec_from_file_location("native_api_test_server", TEST_SERVER)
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
    does; ``connect(entities)`` adds a subscribed client. The composite swallows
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

    def connect(entities: list[str] | None = None) -> Client:
        client = Client()
        native.clients.add(client)
        native.subscribe(client, entities)
        return client

    yield SimpleNamespace(
        native=native, local=local, composite=composite, manager=manager, profile=profile,
        publish=composite.send_message, announce=announce, discovery_topic=discovery_topic,
        entity_id=entity_id, connect=connect,
    )
    errors = [r.getMessage() for r in caplog.get_records("call")
              if r.name == "boneio.core.messaging.composite" and r.levelno >= logging.ERROR]
    assert not errors, errors

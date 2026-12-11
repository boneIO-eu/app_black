"""Shared fixtures for the native API: the protocol document's examples, and
every kind of entity a controller announces."""

from __future__ import annotations

import functools
import importlib.util
import json
import re
from pathlib import Path
from types import ModuleType
from typing import Any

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

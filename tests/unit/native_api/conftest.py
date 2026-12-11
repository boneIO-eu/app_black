"""Shared fixtures for the native API: the protocol document's examples."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

DOC = Path(__file__).resolve().parents[3] / "docs" / "NATIVE_API.md"
_JSON_BLOCK = re.compile(r"^```json\n(.*?)^```", re.MULTILINE | re.DOTALL)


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

"""Which sections hold a secret, read off the panel's schema."""

import json
from pathlib import Path

import boneio
from boneio.core.config.sections import SINGLE_BLOCK_SECTIONS, secret_sections


def test_the_sections_holding_a_secret_are_found_in_the_schema():
    # A password, an ESPHome encryption key, an alarm code.
    assert secret_sections() == {"mqtt", "web", "remote_devices", "template"}


def test_the_single_block_sections_are_those_the_schema_has_as_objects():
    schema = json.loads((Path(boneio.__file__).parent / "webui" / "schema" / "config.schema.json").read_text())
    assert SINGLE_BLOCK_SECTIONS == {name for name, rule in schema["properties"].items() if "object" in rule["type"]}

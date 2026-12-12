"""The protocol document is the contract: one parsable example per message, a row per platform."""

from __future__ import annotations

from .conftest import DOC, load_doc_examples, load_labelled_examples

SERVER = {"hello", "snapshot", "state", "event", "entity_added", "entity_updated", "entity_removed",
          "device_updated", "areas", "ready", "result"}
CLIENT = {"subscribe", "command", "rotate_key", "set_area", "rename_area"}


def test_every_message_has_one_example_that_parses():
    examples = load_doc_examples()
    assert set(examples) == SERVER | CLIENT


def test_every_labelled_example_parses():
    assert load_labelled_examples()


def test_every_platform_has_a_row_in_the_doc():
    text = DOC.read_text(encoding="utf-8")
    for platform in ("switch", "light", "cover", "valve", "binary_sensor", "event", "sensor", "number",
                     "select", "button", "update", "climate", "water_heater", "alarm_control_panel"):
        assert f"| `{platform}` |" in text, platform

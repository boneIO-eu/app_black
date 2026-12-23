"""The protocol document is the contract: one parsable example per message, a row per platform."""

from __future__ import annotations

import base64
import hashlib
from dataclasses import fields

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from boneio.core.auth.api_keys import ApiKey
from boneio.core.security.certificate import comparison_code

from .conftest import DOC, load_client_script, load_doc_examples, load_labelled_examples, received

SERVER = {"hello", "snapshot", "state", "event", "entity_added", "entity_updated", "entity_removed",
          "device_updated", "areas", "permissions", "ready", "result"}
CLIENT = {"subscribe", "command", "rotate_key", "set_area", "rename_area", "rename", "client_areas"}


def test_every_message_has_one_example_that_parses():
    examples = load_doc_examples()
    assert set(examples) == SERVER | CLIENT


def test_every_labelled_example_parses():
    labelled = load_labelled_examples()
    assert {"pairing", "pairing-two-authorities", "login", "login-result", "api-keys", "api-keys-result",
            "comparison-code", "rotate_key-result"} <= set(labelled)
    assert set(labelled["pairing"]) == set(labelled["pairing-two-authorities"]) == {"trust", "ca", "code"}
    assert labelled["api-keys"]["scope"] == "integration"
    assert labelled["pairing-code-request"] == {"scope": "controller"}
    assert set(labelled["api-keys-result"]["key"]) == {f.name for f in fields(ApiKey)} - {"digest", "renews"}


def test_the_cause_examples_add_only_their_optional_field(bus):
    labelled, examples = load_labelled_examples(), load_doc_examples()
    assert set(labelled["state-caused"]) == set(examples["state"]) | {"cause"}
    assert set(labelled["event-caused"]) == set(examples["event"]) | {"seq"}
    bus.announce("switch_output")
    client = bus.connect()
    bus.publish("boneio/blk_test01/output/out1", {"state": "ON"})
    (real,) = [m for m in received(client) if m["type"] == "state"]
    assert set(labelled["state-caused"]["state"]) == set(real["state"])
    assert labelled["state-caused"]["cause"]["seq"] == labelled["event-caused"]["seq"]


def test_the_code_example_matches_its_fingerprint():
    """The code's algorithm as the text gives it, its test vector, and the controller's own code agree."""
    labelled = load_labelled_examples()
    vector, pairing = labelled["comparison-code"], labelled["pairing"]
    fingerprint = bytes.fromhex(vector["sha256"])
    code = base64.b32encode(fingerprint[:10]).decode()
    assert vector["code"] == "-".join(code[i:i + 4] for i in range(0, len(code), 4))

    pem = pairing["ca"].encode()
    der = x509.load_pem_x509_certificate(pem).public_bytes(serialization.Encoding.DER)
    assert hashlib.sha256(der).digest() == fingerprint
    assert comparison_code(pem) == pairing["code"] == vector["code"]


def test_the_answer_with_two_authorities_is_refused():
    """The negative example: the controller's code over a second authority, which a client turns down."""
    labelled = load_labelled_examples()
    refused, pairing = labelled["pairing-two-authorities"], labelled["pairing"]
    assert refused["ca"].startswith(pairing["ca"])
    assert refused["ca"].count("-----BEGIN CERTIFICATE-----") == 2
    # Read as one certificate, it shows the code the panel shows: the reason to refuse it.
    assert comparison_code(refused["ca"].encode()) == refused["code"] == pairing["code"]
    with pytest.raises(ValueError):
        load_client_script().authority(refused["ca"])
    assert load_client_script().authority(pairing["ca"])


def test_the_document_names_one_way_to_trust_the_controller():
    """Clients are told to pair, not to fetch the authority from the administrator-only route."""
    assert "/api/security/root-ca" not in DOC.read_text(encoding="utf-8")


def test_every_platform_has_a_row_in_the_doc():
    text = DOC.read_text(encoding="utf-8")
    for platform in ("switch", "light", "cover", "valve", "binary_sensor", "event", "sensor", "number",
                     "select", "button", "update", "climate", "water_heater", "alarm_control_panel"):
        assert f"| `{platform}` |" in text, platform

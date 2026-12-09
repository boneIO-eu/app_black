"""Re-discovering a configured ESPHome device with masked credentials."""

from __future__ import annotations

from boneio.core.config.secret_masking import MASK
from boneio.webui.routes.remote_devices import (
    ESPHomeDiscoverRequest,
    unmask_esphome_credentials,
)

CONFIG = {
    "remote_devices": [
        {"id": "other", "esphome_api": {"host": "10.0.0.9", "encryption_key": "obcy"}},
        {
            "id": "dimmer",
            "esphome_api": {"host": "10.0.0.5", "port": 6053, "encryption_key": "a2V5", "password": "p"},
        },
    ]
}


def _req(**kw):
    return ESPHomeDiscoverRequest(host="10.0.0.5", **kw)


def test_masked_key_is_taken_from_the_device_at_that_host():
    out = unmask_esphome_credentials(_req(encryption_key=MASK, password=MASK), CONFIG)
    assert (out.encryption_key, out.password) == ("a2V5", "p")


def test_a_typed_key_is_left_alone():
    out = unmask_esphome_credentials(_req(encryption_key="nowy", password=MASK), CONFIG)
    assert (out.encryption_key, out.password) == ("nowy", "p")


def test_a_secret_never_goes_to_another_host():
    out = unmask_esphome_credentials(
        ESPHomeDiscoverRequest(host="10.0.0.66", encryption_key=MASK), CONFIG
    )
    assert out.encryption_key == ""


def test_a_different_port_does_not_match():
    out = unmask_esphome_credentials(_req(port=6054, encryption_key=MASK), CONFIG)
    assert out.encryption_key == ""


def test_the_mask_is_never_sent_on():
    out = unmask_esphome_credentials(_req(encryption_key=MASK), None)
    assert out.encryption_key == ""

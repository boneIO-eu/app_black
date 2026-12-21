"""A boneIO controller added from discovery keeps what it reported: an output's
type (a light stays a light) and a cover's kind and tilt."""

from types import SimpleNamespace

import pytest

from boneio.core.config.models.remote_devices import MqttBlock
from boneio.core.remote.mqtt import MQTTRemoteDevice
from boneio.webui.routes import config_core, remote_add


@pytest.mark.asyncio
async def test_added_boneio_keeps_output_type_and_cover_kind(monkeypatch):
    peer = MQTTRemoteDevice(id="blk_abc123", name="Shed")
    # As boneio/blk_abc123/discovery/outputs and /covers publish them.
    peer.set_outputs([{"id": "OUT_01", "name": "Lamp", "type": "light"}, {"id": "OUT_02", "name": "Pump"}])
    peer.set_covers([{"id": "blind", "name": "Blind", "kind": "venetian"}])
    manager = SimpleNamespace(remote_devices=SimpleNamespace(get_autodiscovered_device=lambda i: peer))
    monkeypatch.setattr(config_core, "_get_app_state", lambda: SimpleNamespace(manager=manager))

    entry = await remote_add._entry(remote_add.NewDevice(kind="boneio", device_id="blk_abc123"))

    assert entry["mqtt"]["outputs"] == [
        {"id": "OUT_01", "name": "Lamp", "type": "light"},
        {"id": "OUT_02", "name": "Pump"},
    ]
    assert entry["mqtt"]["covers"] == [{"id": "blind", "name": "Blind", "kind": "venetian", "supports_tilt": True}]
    assert MqttBlock.model_validate(entry["mqtt"]).outputs[0].type == "light"

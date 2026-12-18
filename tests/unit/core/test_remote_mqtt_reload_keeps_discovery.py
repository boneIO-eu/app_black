"""A remote boneIO Black over MQTT keeps its discovered outputs when added.

Discovery is retained and arrives once; adding the device in the panel
reloads ``remote_devices``, which builds the configured device afresh. It must
start from what discovery already told, not empty until the peer republishes.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from boneio.core.manager.remote import RemoteDeviceManager


@pytest.mark.asyncio
async def test_added_device_keeps_discovered_outputs_and_covers():
    mgr = RemoteDeviceManager(message_bus=MagicMock(), own_serial="blk_myself")
    mgr._initialized = True
    mgr.handle_discovery_message("boneio/blk_x/discovery/outputs", json.dumps([{"id": "out_01", "name": "Salon"}]))
    mgr.handle_discovery_message("boneio/blk_x/discovery/covers", json.dumps([{"id": "c1", "kind": "venetian"}]))

    await mgr.reload([{"id": "blk_x", "protocol": "mqtt", "device_type": "boneio_black"}])

    device = mgr.get_all_available_devices()["blk_x"]
    assert device.outputs == [{"id": "out_01", "name": "Salon"}]
    assert device.covers[0]["supports_tilt"] is True
    # Still filled by discovery, not frozen as if the person had listed them.
    assert not device.outputs_from_config and not device.covers_from_config


@pytest.mark.asyncio
async def test_outputs_listed_in_config_win_over_discovery():
    mgr = RemoteDeviceManager(message_bus=MagicMock(), own_serial="blk_myself")
    mgr._initialized = True
    mgr.handle_discovery_message("boneio/blk_x/discovery/outputs", json.dumps([{"id": "out_01"}, {"id": "out_02"}]))

    await mgr.reload([{"id": "blk_x", "protocol": "mqtt", "mqtt": {"outputs": [{"id": "out_02"}]}}])

    assert [o["id"] for o in mgr.get_all_available_devices()["blk_x"].outputs] == ["out_02"]

"""What starts when: the broker first, cloud registration and remote devices after it."""

from __future__ import annotations

from unittest.mock import MagicMock

from boneio.core.manager.remote import RemoteDeviceManager


def _remote(*protocols: str) -> RemoteDeviceManager:
    return RemoteDeviceManager(
        message_bus=MagicMock(),
        remote_devices_config=[{"id": f"dev{i}", "protocol": protocol} for i, protocol in enumerate(protocols)],
    )


def test_can_and_mqtt_devices_import_no_backend():
    assert _remote("can", "mqtt", "zigbee2mqtt").startup_imports_backends is False
    assert _remote().startup_imports_backends is False


def test_an_esphome_or_wled_device_does():
    assert _remote("can", "esphome_api").startup_imports_backends is True
    assert _remote("wled").startup_imports_backends is True

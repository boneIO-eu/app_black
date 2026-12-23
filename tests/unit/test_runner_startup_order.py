"""What starts when: the broker first, cloud registration and remote devices after it."""

from __future__ import annotations

import asyncio
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

from boneio.core.manager.remote import RemoteDeviceManager
from boneio.runner import _start_cloud_registration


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


class _FakeRegistration:
    started: list[_FakeRegistration] = []

    def __init__(self, serial_number: str, local_ip: str) -> None:
        self.serial_number, self.local_ip = serial_number, local_ip

    async def start(self) -> None:
        _FakeRegistration.started.append(self)


def _fake_cloud(monkeypatch) -> None:
    _FakeRegistration.started = []
    module = types.ModuleType("boneio.core.cloud")
    module.CloudRegistration = _FakeRegistration
    monkeypatch.setitem(sys.modules, "boneio.core.cloud", module)


async def test_cloud_registration_starts_only_after_what_it_waits_for(monkeypatch):
    _fake_cloud(monkeypatch)
    helper = SimpleNamespace(_cloud_reg=None, cloud_registration=True)
    first_discovery = asyncio.Event()

    task = asyncio.create_task(_start_cloud_registration(helper, "blk123456", "192.0.2.7", first_discovery.wait()))
    await asyncio.sleep(0.05)
    assert _FakeRegistration.started == []

    first_discovery.set()
    await task
    assert helper._cloud_reg is _FakeRegistration.started[0]
    assert helper._cloud_reg.serial_number == "blk123456"


async def test_cloud_switched_off_from_the_panel_meanwhile_is_not_started(monkeypatch):
    _fake_cloud(monkeypatch)
    helper = SimpleNamespace(_cloud_reg=None, cloud_registration=False)

    await _start_cloud_registration(helper, "blk123456", "192.0.2.7", asyncio.sleep(0))

    assert _FakeRegistration.started == []
    assert helper._cloud_reg is None


async def test_a_registration_the_panel_started_meanwhile_is_kept(monkeypatch):
    _fake_cloud(monkeypatch)
    theirs = object()
    helper = SimpleNamespace(_cloud_reg=theirs, cloud_registration=True)

    await _start_cloud_registration(helper, "blk123456", "192.0.2.7", asyncio.sleep(0))

    assert helper._cloud_reg is theirs
    assert _FakeRegistration.started == []


async def test_a_cloud_start_that_fails_does_not_end_the_application(monkeypatch):
    module = types.ModuleType("boneio.core.cloud")

    def broken(**_kwargs):
        raise RuntimeError("no network")

    module.CloudRegistration = broken
    monkeypatch.setitem(sys.modules, "boneio.core.cloud", module)
    helper = SimpleNamespace(_cloud_reg=None, cloud_registration=True)

    await _start_cloud_registration(helper, "blk123456", "192.0.2.7", asyncio.sleep(0))

    assert helper._cloud_reg is None


async def test_cloud_leaves_the_first_page_to_the_panel(monkeypatch):
    _fake_cloud(monkeypatch)
    helper = SimpleNamespace(_cloud_reg=None, cloud_registration=True)
    ready = asyncio.Event()
    web = asyncio.create_task(ready.wait())
    cloud = asyncio.create_task(_start_cloud_registration(helper, "blk1", "192.0.2.7", asyncio.sleep(0), web))
    for _ in range(5):
        await asyncio.sleep(0)
    assert not cloud.done() and not _FakeRegistration.started
    ready.set()
    await cloud
    assert helper._cloud_reg is _FakeRegistration.started[0]


async def test_stalled_panel_does_not_stop_cloud_or_cancel_shared_task(monkeypatch):
    _fake_cloud(monkeypatch)
    helper = SimpleNamespace(_cloud_reg=None, cloud_registration=True)
    ready = asyncio.Event()
    web = asyncio.create_task(ready.wait())
    wait = asyncio.wait

    async def immediate_timeout(tasks, timeout):
        assert timeout == 30
        return await wait(tasks, timeout=0)

    monkeypatch.setattr(asyncio, "wait", immediate_timeout)
    try:
        await _start_cloud_registration(helper, "blk1", "192.0.2.7", asyncio.sleep(0), web)
        assert not web.done()
        assert helper._cloud_reg is _FakeRegistration.started[0]
    finally:
        ready.set()
        await web

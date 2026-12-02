"""Filtered LSS fastscan: only modules this controller knows answer.

python-canopen's fast_scan returns whatever unconfigured slave has the lowest
identity; this one compares vendor and product in whole (CiA 305 allows a
32-bit compare in one frame) so a device of someone else never answers.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest

from boneio.hardware.can.client import CANopenClient
from boneio.hardware.can.lss import LssScanner
from boneio.hardware.can.node import EDGE_INPUT4_PRODUCT
from tests.mocks.edge_input4 import EIN4_REVISION, FakeEdgeInput4


@pytest.fixture
def channel() -> str:
    return f"test-{uuid.uuid4().hex}"


@pytest.fixture
async def scanner(channel):
    client = CANopenClient(channel=channel, node_id=1, interface="virtual")
    assert await client.connect()
    s = LssScanner(client.network, response_timeout=0.05)
    yield s
    s.close()
    await client.disconnect()


def run(fn, *args):
    return asyncio.to_thread(fn, *args)


async def test_scan_known_finds_module_identity(scanner, channel):
    fake = FakeEdgeInput4(channel, serial=0xA83C6B64).start()
    try:
        assert await run(scanner.scan_known, 0, EDGE_INPUT4_PRODUCT) == (
            0, EDGE_INPUT4_PRODUCT, EIN4_REVISION, 0xA83C6B64,
        )
        assert fake.lss_configuration  # selected, ready to be configured
    finally:
        fake.stop()


async def test_scan_known_ignores_other_vendor(scanner, channel):
    fake = FakeEdgeInput4(channel, serial=0xA83C6B64, vendor=0x597).start()
    try:
        assert await run(scanner.scan_known, 0, EDGE_INPUT4_PRODUCT) is None
        assert await run(scanner.anyone_waiting)
        assert not fake.lss_configuration
    finally:
        fake.stop()


async def test_nobody_waiting(scanner):
    assert not await run(scanner.anyone_waiting)
    assert await run(scanner.scan_known, 0, EDGE_INPUT4_PRODUCT) is None


async def test_assign_stores_node_id(scanner, channel):
    fake = FakeEdgeInput4(channel, serial=0x1234).start()
    try:
        assert await run(scanner.scan_known, 0, EDGE_INPUT4_PRODUCT)
        await run(scanner.assign, 2)
        assert fake.stored_node_id == 2
        assert fake.node_id == 2
    finally:
        fake.stop()


async def test_two_waiting_modules_get_distinct_ids(scanner, channel):
    fakes = [FakeEdgeInput4(channel, serial=s).start() for s in (0xA83C6B64, 0x0000BEEF)]
    try:
        for node_id in (2, 3):
            assert await run(scanner.scan_known, 0, EDGE_INPUT4_PRODUCT)
            await run(scanner.assign, node_id)
        assert await run(scanner.scan_known, 0, EDGE_INPUT4_PRODUCT) is None
        # Lowest identity first.
        assert {f.serial_hex(): f.node_id for f in fakes} == {"a83c6b64": 3, "0000beef": 2}
    finally:
        for f in fakes:
            f.stop()


async def test_configured_module_does_not_answer_fastscan(scanner, channel):
    fake = FakeEdgeInput4(channel, serial=0x1234, node_id=5).start()
    try:
        assert not await run(scanner.anyone_waiting)
    finally:
        fake.stop()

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
    s = LssScanner(client.network, response_timeout=0.3)
    yield s
    s.close()
    await client.disconnect()


# Each 1 bit of revision and serial costs a full response timeout, so tests
# use serials with few of them; one keeps the real board's.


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
    fake = FakeEdgeInput4(channel, serial=0x1, vendor=0x597).start()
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
        # The switch back to waiting has no answer: the module takes it a moment later.
        async with asyncio.timeout(1):
            while fake.node_id != 2:
                await asyncio.sleep(0.01)
    finally:
        fake.stop()


async def test_two_waiting_modules_get_distinct_ids(scanner, channel):
    fakes = [FakeEdgeInput4(channel, serial=s).start() for s in (0x00000005, 0x00000003)]
    try:
        for node_id in (2, 3):
            assert await run(scanner.scan_known, 0, EDGE_INPUT4_PRODUCT)
            await run(scanner.assign, node_id)
        assert await run(scanner.scan_known, 0, EDGE_INPUT4_PRODUCT) is None
        # Lowest identity first.
        assert {f.serial_hex(): f.node_id for f in fakes} == {"00000005": 3, "00000003": 2}
    finally:
        for f in fakes:
            f.stop()


async def test_a_slower_second_answer_is_not_taken_for_the_next_question(scanner, channel):
    """Every matching module answers a fastscan frame, not all at once."""
    fakes = [FakeEdgeInput4(channel, serial=s).start() for s in (0x00000005, 0x00000003)]
    fakes[1].fastscan_delay = 0.005
    try:
        for node_id in (2, 3):
            assert await run(scanner.scan_known, 0, EDGE_INPUT4_PRODUCT)
            await run(scanner.assign, node_id)
        async with asyncio.timeout(1):
            while {f.serial_hex(): f.node_id for f in fakes} != {"00000005": 3, "00000003": 2}:
                await asyncio.sleep(0.01)
    finally:
        for f in fakes:
            f.stop()


async def test_configured_module_does_not_answer_fastscan(scanner, channel):
    fake = FakeEdgeInput4(channel, serial=0x1234, node_id=5).start()
    try:
        assert not await run(scanner.anyone_waiting)
    finally:
        fake.stop()


async def test_a_lost_answer_is_scanned_again(scanner, channel):
    """A lost answer makes a 0 bit look like 1; the word's check catches it."""
    fake = FakeEdgeInput4(channel, serial=0x00000005).start()
    # Answers: 0 vendor, 1 product, then revision bits; drop one well into the serial word.
    fake.drop_fastscan_answers = {40}
    # After the miss every later bit of that word goes unanswered (a full
    # timeout each): keep the timeout short here.
    scanner._timeout = 0.1
    try:
        assert await run(scanner.scan_known, 0, EDGE_INPUT4_PRODUCT) == (
            0, EDGE_INPUT4_PRODUCT, EIN4_REVISION, 0x00000005,
        )
    finally:
        fake.stop()

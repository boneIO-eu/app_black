"""A Modbus bus scan stays within the bus and does not leave polling stopped.

The scan pauses the polling loop to take the bus. The panel pauses it itself
when the Modbus helper opens and resumes it when the helper closes, so a scan
that ends leaves it as it found it. A scan nobody is listening to any more must
not keep polling stopped behind it either.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from boneio.webui.routes.modbus import modbus_search_stream


class _Client:
    """Suspend and resume as the real client does them, without a serial port."""

    port = "/dev/ttyUSB0"
    port_open = True

    def __init__(self, suspended: bool = False) -> None:
        self.is_suspended = suspended
        self.scan_device = AsyncMock(return_value=False)

    def suspend(self) -> None:
        self.is_suspended = True

    def resume(self) -> None:
        self.is_suspended = False


def _manager(client: _Client):
    modbus = SimpleNamespace(get_modbus_client=lambda bus=None: client, get_all_coordinators=dict)
    return SimpleNamespace(modbus=modbus)


async def _events(client: _Client, start=1, end=3, timeout=0.3) -> list[dict]:
    response = await modbus_search_stream(start, end, 0, "input", timeout, None, _manager(client))
    return [json.loads(chunk[len("data: "):]) async for chunk in response.body_iterator]


@pytest.mark.parametrize(
    ("start", "end", "scanned"),
    [(0, 3, [1, 2, 3]), (-5, 1, [1]), (245, 900, [245, 246, 247]), (1, 3, [1, 2, 3])],
)
async def test_the_addresses_stay_on_the_bus(start, end, scanned):
    client = _Client()
    await _events(client, start, end)
    assert [c.kwargs["unit"] for c in client.scan_device.await_args_list] == scanned


async def test_start_past_end_scans_nothing():
    client = _Client()
    events = await _events(client, 10, 5)
    client.scan_device.assert_not_awaited()
    assert events[-1]["type"] == "complete"


@pytest.mark.parametrize(
    ("timeout", "used"),
    [(0.001, 0.05), (1e9, 2.0), (float("inf"), 0.3), (float("nan"), 0.3), (0.5, 0.5)],
)
async def test_the_timeout_is_bounded(timeout, used):
    client = _Client()
    await _events(client, 1, 1, timeout)
    assert client.scan_device.await_args.kwargs["timeout"] == used


@pytest.mark.parametrize("was_suspended", [False, True])
async def test_a_finished_scan_leaves_polling_as_before_this_change(was_suspended):
    """Unchanged: the scan keeps the bus paused; the helper page resumes it when it closes."""
    client = _Client(suspended=was_suspended)
    await _events(client)
    assert client.is_suspended is True


async def test_an_abandoned_scan_resumes_polling_it_paused():
    client = _Client(suspended=False)
    response = await modbus_search_stream(1, 247, 0, "input", 0.3, None, _manager(client))
    stream = response.body_iterator
    await anext(stream)  # the "start" event: the scan has the bus
    assert client.is_suspended is True
    await stream.aclose()  # the client went away
    assert client.is_suspended is False


async def test_an_abandoned_scan_leaves_the_helpers_pause_alone():
    """The helper page paused polling before the scan; it resumes it itself on close."""
    client = _Client(suspended=True)
    response = await modbus_search_stream(1, 247, 0, "input", 0.3, None, _manager(client))
    stream = response.body_iterator
    await anext(stream)
    await stream.aclose()
    assert client.is_suspended is True


async def test_a_cancelled_scan_resumes_polling_it_paused():
    """Cancelled while waiting on a device, as when the server drops the connection."""
    import asyncio

    client = _Client(suspended=False)
    waiting = asyncio.Event()

    async def slow_scan(**_kwargs):
        waiting.set()
        await asyncio.sleep(3600)

    client.scan_device = AsyncMock(side_effect=slow_scan)
    response = await modbus_search_stream(1, 247, 0, "input", 0.3, None, _manager(client))

    async def consume():
        async for _ in response.body_iterator:
            pass

    task = asyncio.create_task(consume())
    await waiting.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.is_suspended is False

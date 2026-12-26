"""``BoneioApiDevice`` against the controller's own socket.

The peer is the real application served by hypercorn on the loopback, with the
real route, bus and key store; what stands behind the bus, the outputs and
covers themselves, is ``FakeController`` of the native API's test server.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import socket
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aioboneio
import aioboneio.client as aioboneio_client
import aiohttp
import pytest
from starlette.websockets import WebSocket

from boneio.components.cover.remote import RemoteCoverOutput
from boneio.components.output.remote import RemoteOutputBase
from boneio.const import cover_actions
from boneio.core.auth.api_keys import KeyScope
from boneio.core.messaging.composite import CompositeMessageBus
from boneio.core.messaging.local import LocalMessageBus
from boneio.core.native_api import bus as bus_module
from boneio.core.native_api.bus import Client, NativeApiBus
from boneio.core.net.mdns import FoundController
from boneio.core.remote import boneio_api
from boneio.core.remote.boneio_api import BoneioApiDevice, LinkState
from boneio.core.remote.controller_store import ControllerStore, ControllerStoreError, PairedController
from boneio.integration.homeassistant import (
    ha_cover_with_tilt_availabilty_message,
    ha_switch_availabilty_message,
    set_meta,
)
from boneio.webui.routes import native_api as route
from tests import tls_material
from tests.unit.native_api.conftest import (  # noqa: F401
    bus,
    ca_pem,
    helper,
    load_test_server,
    make_helper,
    native_client,
)

SERIAL = "blk_test01"
P = f"boneio/{SERIAL}"


async def until(condition, timeout: float = 3.0) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.005)


@contextlib.asynccontextmanager
async def serving(app, sock: socket.socket | None = None, tls: tuple[str, str] | None = None):
    """``app`` on the loopback until the block ends; gives the port."""
    import hypercorn.asyncio
    import hypercorn.config

    if sock is None:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
    # Else a connection made before the server runs is refused.
    sock.listen()
    port = sock.getsockname()[1]
    config = hypercorn.config.Config()
    config.bind = [f"fd://{sock.detach()}"]
    config.graceful_timeout = 0.05
    config.errorlog = None
    if tls:
        config.certfile, config.keyfile = tls
    stop = asyncio.Event()
    server = asyncio.create_task(hypercorn.asyncio.serve(app, config, shutdown_trigger=stop.wait))
    try:
        yield port
    finally:
        stop.set()
        # With a client still connected it would wait for that client.
        await asyncio.wait([server], timeout=0.2)
        server.cancel()
        await asyncio.wait([server])


@pytest.fixture
def quick(monkeypatch):
    """Waits short enough for a test, and plain ws:// to the loopback."""
    monkeypatch.setattr(aioboneio_client, "BACKOFF_SECONDS", (0.02, 0.02, 0.05))
    monkeypatch.setattr(boneio_api, "CATALOGUE_DELAY", 0.02)
    monkeypatch.setattr(boneio_api, "_tls_context", lambda ca: None)
    monkeypatch.setattr(route, "RECHECK_SECONDS", 0.05)
    monkeypatch.setattr(bus_module, "QUIET_SECONDS", 0.01)


@pytest.fixture
async def peer(native_client, quick, tmp_path):  # noqa: F811
    """A started controller: its bus, the commands it got, and what makes a device paired with it."""
    native = native_client
    fake = load_test_server().FakeController(native.bus.manager.config_helper, native.bus.composite, tmp_path / "x")
    commands: list[tuple[str, str]] = []

    async def receive(topic, payload):
        commands.append((topic.removeprefix(f"{P}/cmd/"), payload.upper()))
        await fake.receive_message(topic, payload)

    native.bus.manager.receive_message = receive
    fake.announce()
    for topic, payload in load_test_server().initial_states(native.bus.manager.config_helper):
        native.bus.publish(topic, payload, retain=True)
    native.bus.native.mark_ready()
    key = next(k for k in native.keys.list_keys() if k.scope == KeyScope.CONTROLLER)
    store = ControllerStore(tmp_path / "controllers.json")

    def pair(ca=None, days=300, **catalogue):
        now = datetime.now(UTC)
        store.put(PairedController(SERIAL, "pinned", ca, aioboneio.Key(
            id=key.id, secret=native.secrets[KeyScope.CONTROLLER],
            created_at=now - timedelta(days=365 - days), expires_at=now + timedelta(days=days),
        ).to_dict(), catalogue))

    devices = []

    def device(port, serial=SERIAL):
        made = BoneioApiDevice("cellar", "Cellar", "127.0.0.1", port, serial, store)
        devices.append(made)
        return made

    pair()
    yield SimpleNamespace(app=native.app, native=native, bus=native.bus, publish=native.bus.publish, commands=commands,
                          store=store, pair=pair, device=device, key=key, fake=fake)
    for made in devices:
        await made.disconnect()


async def clock_told(peer) -> None:
    """Until each client has the clock sent behind its snapshot: a message like any other, it says the peer is there."""
    await until(lambda: peer.bus.native.clients and all(client.clock_at for client in peer.bus.native.clients))
    await asyncio.sleep(0.01)


@contextlib.asynccontextmanager
async def connected(peer, port=None):
    """A connected device, at ``port`` or at the peer served for it."""
    async with contextlib.nullcontext(port) if port else serving(peer.app) as at:
        device = peer.device(at)
        await device.start_connection()
        await until(lambda: device.link is LinkState.CONNECTED)
        await clock_told(peer)
        yield device
        await device.disconnect()


@contextlib.asynccontextmanager
async def relay(port):
    """A TCP link to ``port`` that keeps what is sent while ``flowing`` is cleared, as a stalled one does."""
    flowing, tasks = asyncio.Event(), set()
    flowing.set()

    async def pump(reader, writer):
        with contextlib.suppress(OSError):
            while data := await reader.read(65536):
                await flowing.wait()
                writer.write(data)
        writer.close()

    async def carry(reader, writer):
        tasks.add(asyncio.current_task())
        there = await asyncio.open_connection("127.0.0.1", port)
        await asyncio.gather(pump(reader, there[1]), pump(there[0], writer))

    server = await asyncio.start_server(carry, "127.0.0.1", 0)
    try:
        yield SimpleNamespace(port=server.sockets[0].getsockname()[1], flowing=flowing)
    finally:
        server.close()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.fixture
def clocks(monkeypatch):
    """The clocks of the neighbour (``there``) and of this controller, in ms: apart, and still until ``go_on(seconds)``."""
    times = SimpleNamespace(there=5_000_000, here=900_000)

    def go_on(seconds):
        times.there += round(seconds * 1000)
        times.here += round(seconds * 1000)

    times.go_on = go_on
    monkeypatch.setattr(bus_module, "clock_ms", lambda: times.there)
    monkeypatch.setattr(boneio_api, "_now_ms", lambda: times.here)
    return times


def recorder():
    """A callback that keeps what it was called with, and the list."""
    calls: list[tuple] = []
    return calls, lambda *args: calls.append(args)


def _bind(remote, device) -> None:
    """What the manager does with a remote output or cover once its device is there."""
    remote._device_manager = device
    remote._register_state_callback()


# ── commands ─────────────────────────────────────────────────────────────


async def test_a_command_switches_the_peer_and_reports_back(peer):
    async with connected(peer) as device:
        states, on_state = recorder()
        device.register_output_callback("out1", on_state)
        assert states == [(False, None)]
        assert await device.control_output("out1", "ON") is True
        await until(lambda: len(states) == 2)
        assert states[-1] == (True, None)
        assert await device.control_output(output_id="out1", action="toggle", message_bus=None) is True
        await until(lambda: len(states) == 3)
        assert peer.commands == [("output/out1/set", "ON"), ("output/out1/set", "TOGGLE")]


async def test_a_valve_opens_closes_and_toggles_from_what_is_known(peer):
    async with connected(peer) as device:
        states, on_state = recorder()
        device.register_output_callback("out4", on_state)
        for number, action in enumerate(("ON", "OFF", "TOGGLE", "TOGGLE"), start=2):
            assert await device.control_output("out4", action)
            await until(lambda number=number: len(states) == number)
        assert [on for on, _ in states] == [False, True, False, True, False]
        peer.publish(f"{P}/output/out4", {"state": "?"}, retain=True)
        await until(lambda: device._client.entities["boneio_blk_test01_outputout4"].state["open"] is None)
        assert await device.control_output("out4", "TOGGLE") is False


@pytest.mark.parametrize(("level", "action", "step", "wanted"), [
    (100, "BRIGHTNESS_UP", None, 126), (100, "BRIGHTNESS_DOWN", 20, 49), (250, "BRIGHTNESS_UP", None, 255),
    (250, "BRIGHTNESS_UP_CYCLE", None, 26), (20, "BRIGHTNESS_DOWN", None, 0), (20, "BRIGHTNESS_DOWN_CYCLE", None, 255),
    (0, "BRIGHTNESS_UP", None, 26), (0, "BRIGHTNESS_DOWN_CYCLE", None, 255), (0, "BRIGHTNESS_DOWN", None, None),
])
def test_a_brightness_step_is_worked_out_as_for_a_can_slave(level, action, step, wanted):
    lamp = _entity("light", ["turn_on", "turn_off", "toggle"], {"on": level > 0, "brightness": level or 90},
                   brightness=True)
    plan = boneio_api._output_plan(lamp, action, None, step, None)
    assert plan == {None: boneio_api._NOTHING, 0: ("turn_off", {})}.get(wanted, ("turn_on", {"brightness": wanted}))


async def test_a_light_is_set_dimmed_and_switched(peer):
    async with connected(peer) as device:
        states, on_state = recorder()
        device.register_output_callback("out3", on_state)
        assert states == [(True, 128)]
        assert await device.control_output("out3", "SET_BRIGHTNESS", brightness=51)
        assert await device.control_output("out3", "BRIGHTNESS_UP")       # before the peer reported 51
        assert await device.control_output("out3", "ON", brightness=0)
        assert await device.control_output("out3", "TOGGLE", brightness=255)
        await until(lambda: states[-1] == (True, 255))
        assert peer.commands == [("output/out3/set_brightness", str(51 * 257)),
                                 ("output/out3/set_brightness", str(77 * 257)),
                                 ("output/out3/set", "OFF"), ("output/out3/set_brightness", "65535")]
        # A light that does not dim is just turned on.
        assert await device.control_output("out2", "ON", brightness=40)
        assert peer.commands[-1] == ("output/out2/set", "ON")


COVER_COMMANDS = {
    "OPEN": ("set", "OPEN"), "CLOSE": ("set", "CLOSE"), "STOP": ("set", "STOP"), "TOGGLE": ("set", "TOGGLE"),
    "TOGGLE_OPEN": ("set", "TOGGLE_OPEN"), "TOGGLE_CLOSE": ("set", "TOGGLE_CLOSE"),
    "SMART_TOGGLE": ("set", "OPEN"), "SET_POSITION": ("pos", "30"), "TILT": ("tilt", "15"),
    "TILT_OPEN": ("set", "TILT_OPEN"), "TILT_CLOSE": ("set", "TILT_CLOSE"),
    "TILT_STEP_OPEN": ("set", "TILT_STEP_OPEN 25"), "TILT_STEP_CLOSE": ("set", "TILT_STEP_CLOSE 25"),
}
COVER_ARGS = {"SET_POSITION": {"position": 30}, "TILT": {"tilt_position": 15}, "TILT_STEP_OPEN": {"tilt_step": 25},
              "TILT_STEP_CLOSE": {"tilt_step": 25}}


@pytest.mark.parametrize("action", cover_actions)
async def test_every_cover_action_reaches_the_peer(peer, action):
    async with connected(peer) as device:
        assert await device.control_cover("c2", action, **COVER_ARGS.get(action, {}))
        topic, payload = COVER_COMMANDS[action]
        assert peer.commands == [(f"cover/c2/{topic}", payload)]


def _group(peer):
    payload = ha_cover_with_tilt_availabilty_message(
        id="all", name="All", device_class="blind", config_helper=peer.bus.manager.config_helper)
    peer.publish(f"homeassistant/cover/{SERIAL}/all/config", set_meta(payload, source="group"), retain=True)
    peer.publish(f"{P}/cover/all/state", "open", retain=True)
    peer.publish(f"{P}/cover/all/pos", {"position": 40, "tilt": 70}, retain=True)


async def test_every_cover_action_reaches_a_group_of_the_peer(peer):
    """A group's entity takes only what Home Assistant's cover card sends; the rest is worked out here."""
    _group(peer)
    expected = COVER_COMMANDS | {
        "TOGGLE": ("set", "CLOSE"), "TOGGLE_OPEN": ("set", "OPEN"), "TOGGLE_CLOSE": ("set", "CLOSE"),
        "TILT_OPEN": ("tilt", "100"), "TILT_CLOSE": ("tilt", "0"),
        "TILT_STEP_OPEN": ("tilt", "95"), "TILT_STEP_CLOSE": ("tilt", "70"),   # the second from the first
    }
    peer.bus.manager.receive_message = AsyncMock()        # obeys nothing: every action starts from the same state
    async with connected(peer) as device:
        for action in cover_actions:
            if action == "TILT_STEP_OPEN":
                device._assumed.clear()                   # what TILT_CLOSE just asked for
            assert await device.control_cover("all", action, **COVER_ARGS.get(action, {})), action
            topic, payload = peer.bus.manager.receive_message.await_args.args
            assert (topic, payload.upper()) == (f"{P}/cmd/cover/all/{expected[action][0]}", expected[action][1]), action


def _entity(platform, commands, state, **more):
    return aioboneio.Entity.from_dict(
        {"id": "e", "platform": platform, "device": "d", "commands": commands, "state": state, **more})


GROUP = ["open", "close", "stop", "set_position", "set_tilt"]


@pytest.mark.parametrize(("commands", "state", "action", "more", "plan"), [
    (["stop", "toggle", "open"], {"state": "closing", "position": 20}, "SMART_TOGGLE", {}, ("stop", {})),
    (["stop", "toggle", "open"], {"state": "open", "position": 50}, "SMART_TOGGLE", {}, ("open", {})),
    (["stop", "toggle", "open"], {"state": "open", "position": 51}, "SMART_TOGGLE", {}, ("toggle", {})),
    (["stop", "toggle", "open"], {"state": "open", "position": 1}, "SMART_TOGGLE", {"always_open_till": 0},
     ("toggle", {})),
    (GROUP, {"state": "opening", "position": 20}, "TOGGLE_OPEN", {}, ("stop", {})),
    (GROUP, {"state": "closed", "position": 0}, "TOGGLE", {}, ("open", {})),
    (GROUP, None, "TOGGLE", {}, None),
    (GROUP, {"state": "open", "position": 9, "tilt": 95}, "TILT_STEP_OPEN", {}, ("set_tilt", {"tilt": 100})),
    (GROUP, {"state": "open", "position": 9, "tilt": None}, "TILT_STEP_OPEN", {}, None),
    (GROUP[:4], {"state": "open", "position": 9}, "TILT_OPEN", {}, None),
    (GROUP, {"state": "open", "position": 9}, "SET_POSITION", {}, None),
    (GROUP, {"state": "open", "position": 9}, "DANCE", {"position": 5}, None),
])
def test_what_a_cover_does_not_take_is_worked_out_or_refused(commands, state, action, more, plan):
    assert boneio_api._cover_plan(_entity("cover", commands, state), action, None, **more) == plan


async def test_a_command_that_cannot_go_out_is_false(peer):
    async with connected(peer) as device:
        assert await device.control_output("nope", "ON") is False
        assert await device.control_cover("out1", "OPEN") is False        # an output's id
        assert await device.control_output("out1", "DANCE") is False
        assert await device.control_cover("c1", "TILT_OPEN") is False     # no slats
        peer.native.keys.set_permissions(peer.key.id, {"control": False})
        assert await device.control_output("out1", "ON") is False         # refused by the peer
        assert peer.commands == []
        await device.disconnect()
        assert await device.control_output("out1", "ON") is False
        assert await device.control_cover("c1", "OPEN") is False


# ── a silent link ────────────────────────────────────────────────────────


@pytest.fixture
async def silent(peer):
    """The peer takes commands and answers none, as over a link that is dead but not closed."""
    release, asked = asyncio.Event(), []

    async def receive(topic, payload):
        asked.append(payload)
        await release.wait()

    peer.bus.manager.receive_message = receive
    yield asked
    release.set()


async def test_a_silent_link_fails_within_a_second_and_then_at_once(peer, silent):
    clock = asyncio.get_running_loop().time
    async with connected(peer) as device:
        start = clock()
        assert await device.control_output("out1", "TOGGLE") is False
        assert 0.9 < clock() - start <= 1.2
        start = clock()
        assert await device.control_output("out1", "TOGGLE") is False
        assert clock() - start < 0.05
        assert silent == ["TOGGLE"]


async def test_the_link_is_tried_again_once_the_peer_is_heard_or_the_time_is_over(peer, silent, monkeypatch):
    monkeypatch.setattr(boneio_api, "COMMAND_TIMEOUT", 0.05)
    async with connected(peer) as device:
        states, on_state = recorder()
        device.register_output_callback("out2", on_state)

        async def tried() -> bool:
            start = asyncio.get_running_loop().time()
            assert await device.control_output("out1", "ON") is False
            return asyncio.get_running_loop().time() - start > 0.04

        assert [await tried(), await tried()] == [True, False]
        peer.publish(f"{P}/output/out2", {"state": "OFF"}, retain=True)
        await until(lambda: len(states) == 2)
        monkeypatch.setattr(boneio_api, "FAIL_FAST_SECONDS", 0.1)
        assert [await tried(), await tried()] == [True, False]
        await asyncio.sleep(0.11)
        assert await tried()


async def test_a_peer_that_was_heard_after_the_command_is_not_silent(peer, monkeypatch):
    """The cover starts to move at once and the answer is late: the STOP that follows goes out."""
    monkeypatch.setattr(boneio_api, "COMMAND_TIMEOUT", 0.1)
    release, asked = asyncio.Event(), []

    async def receive(topic, payload):
        asked.append(payload.upper())
        if len(asked) == 1:
            peer.publish(f"{P}/cover/c1/state", "opening", retain=True)
            await release.wait()

    peer.bus.manager.receive_message = receive
    async with connected(peer) as device:
        assert await device.control_cover("c1", "OPEN") is False
        stop = asyncio.create_task(device.control_cover("c1", "STOP"))
        await asyncio.sleep(0.01)
        release.set()
        assert await stop is True
        assert asked == ["OPEN", "STOP"]


# ── a link that stalls and thaws ─────────────────────────────────────────


async def _after_the_thaw(peer, device, link, clocks, seconds) -> list:
    """Thaw the link ``seconds`` later; the commands the neighbour carried out, all sent before included."""
    clocks.go_on(seconds)
    states, on_state = recorder()
    device.register_output_callback("out2", on_state)
    link.flowing.set()
    peer.publish(f"{P}/output/out2", {"state": "OFF"}, retain=True)
    await until(lambda: len(states) == 2)                 # heard, so commands go out again
    assert await device.control_output("out4", "OFF")     # carried out in turn: those before it are done with
    return peer.commands[:-1]


@pytest.mark.parametrize(("seconds", "carried_out"), [(5, []), (0.5, [("output/out1/set", "ON")])])
async def test_an_on_given_up_on_is_not_carried_out_long_after(peer, clocks, monkeypatch, seconds, carried_out):
    monkeypatch.setattr(boneio_api, "COMMAND_TIMEOUT", 0.05)
    async with serving(peer.app) as port, relay(port) as link, connected(peer, link.port) as device:
        link.flowing.clear()
        assert await device.control_output("out1", "ON") is False
        assert await _after_the_thaw(peer, device, link, clocks, seconds) == carried_out


async def test_an_off_and_a_stop_are_carried_out_however_late(peer, clocks, monkeypatch):
    monkeypatch.setattr(boneio_api, "COMMAND_TIMEOUT", 0.05)
    monkeypatch.setattr(boneio_api, "FAIL_FAST_SECONDS", 0.0)
    async with serving(peer.app) as port, relay(port) as link, connected(peer, link.port) as device:
        link.flowing.clear()
        assert await device.control_output("out1", "OFF") is False
        assert await device.control_cover("c1", "STOP") is False
        assert await device.control_cover("c1", "CLOSE") is False
        assert await _after_the_thaw(peer, device, link, clocks, 19) == [("output/out1/set", "OFF"),
                                                                         ("cover/c1/set", "STOP")]


#: Of what each platform takes, the commands that may come late: they have no ``before``.
ENDING = {("output/out1", "OFF"), ("output/out4", "OFF"), ("output/out3", "OFF"), ("output/out3", "SET_BRIGHTNESS 0"),
          ("cover/c2", "STOP")}


async def test_every_command_that_starts_something_says_until_when_it_counts(peer, clocks, monkeypatch):
    got = []
    command = peer.bus.native.command

    async def record(key, entity, name, args):
        got.append(dict(args))
        await command(key, entity, name, args)

    monkeypatch.setattr(peer.bus.native, "command", record)
    levels = ("ON", "OFF", "TOGGLE", "SET_BRIGHTNESS", "BRIGHTNESS_UP", "BRIGHTNESS_DOWN")
    async with connected(peer) as device:
        for target, action, more in (
            *(("out1", action, {}) for action in ("ON", "OFF", "TOGGLE")),
            *(("out4", action, {}) for action in ("ON", "OFF", "TOGGLE")),
            *(("out3", action, {"brightness": 100} if action == "SET_BRIGHTNESS" else {}) for action in levels),
            ("out3", "SET_BRIGHTNESS 0", {"brightness": 0}),
            *(("c2", action, COVER_ARGS.get(action, {})) for action in cover_actions),
        ):
            got.clear()
            cover = target == "c2"
            if target == "out4" and action == "TOGGLE":    # from what is known: this one opens it
                await until(lambda: device._client.entities["boneio_blk_test01_outputout4"].state["open"] is False)
            do = device.control_cover if cover else device.control_output
            assert await do(target, action.split()[0], **more), (target, action)
            (args,) = got
            assert ("before" in args) is (((f"{'cover' if cover else 'output'}/{target}"), action) not in ENDING)
            if "before" in args:
                # This controller waits a second for the answer; the neighbour may take one more.
                assert type(args["before"]) is int and 0 <= clocks.there + 2000 - args["before"] < 200


async def test_a_neighbour_that_started_anew_is_asked_by_its_new_clock(peer, clocks):
    async with connected(peer) as device:
        clocks.go_on(60)
        clocks.there = 3000                                # it was switched off and on
        for client in peer.bus.native.clients:
            client.closing = True
            client.wake.set()
        await until(lambda: device.link is not LinkState.CONNECTED)
        await until(lambda: device.link is LinkState.CONNECTED)
        events, on_event = recorder()
        device.register_input_callback("in1", lambda *_: None, on_event, lambda up: None)
        peer.publish(f"{P}/input/in1", {"event_type": "single"})
        await until(lambda: events)
        assert await device.control_output("out1", "ON") is True


async def test_a_neighbour_that_tells_no_times_is_taken_as_it_was(peer, clocks, monkeypatch):
    """One from before they were told: its presses are fresh and its commands have no end."""
    native, got = peer.bus.native, []
    snapshot, command = native.snapshot, native.command

    def without_clock(*args):
        told = snapshot(*args)
        return told | {"entities": [entity for entity in told["entities"] if "clock" not in entity]}

    async def record(key, entity, name, args):
        got.append(dict(args))
        await command(key, entity, name, args)

    monkeypatch.setattr(native, "snapshot", without_clock)
    monkeypatch.setattr(native, "due_clock", lambda client: False)
    monkeypatch.setattr(native, "command", record)
    push = Client.push
    monkeypatch.setattr(Client, "push", lambda self, text: push(self, text.replace(f',"at":{clocks.there}', "")))
    async with serving(peer.app) as port:
        device = peer.device(port)
        events, on_event = recorder()
        device.register_input_callback("in1", lambda *_: None, on_event, lambda up: None)
        await device.start_connection()
        await until(lambda: device.link is LinkState.CONNECTED)
        for event_type in ("long", "single"):
            peer.publish(f"{P}/input/in1", {"event_type": event_type, "duration": 0.4})
            clocks.there += 9000
        await until(lambda: len(events) == 2)
        assert await device.control_output("out1", "ON") is True
        assert got == [{}]


async def test_a_first_message_that_came_late_refuses_one_command_and_no_more(peer, clocks, monkeypatch):
    """The neighbour's clock is taken for an earlier one than it is, until it tells it again behind the refusal."""
    async with serving(peer.app) as port, relay(port) as link:
        subscribe = peer.bus.native.subscribe

        def stall(client, entities):
            link.flowing.clear()                           # before the snapshot goes out
            subscribe(client, entities)

        monkeypatch.setattr(peer.bus.native, "subscribe", stall)
        device = peer.device(link.port)
        await device.start_connection()
        await clock_told(peer)
        clocks.go_on(4)
        link.flowing.set()
        await until(lambda: device.link is LinkState.CONNECTED)
        await asyncio.sleep(0.02)
        assert await device.control_output("out1", "ON") is False
        assert peer.commands == []
        await asyncio.sleep(0.02)
        assert await device.control_output("out1", "ON") is True
        assert peer.commands == [("output/out1/set", "ON")]


# The clock of the neighbour, as read from its messages.


def _day(ppm: float):
    """A day of clock states every 30 s from a neighbour whose clock runs ``ppm`` faster; then (clock, there, here)."""
    clock = boneio_api._NeighbourClock()

    def there(here):
        return int(7_000_000 + (here - 50_000) * (1 + ppm / 1e6))

    here = 50_000
    for here in range(50_000, 50_000 + 86_400_000, 30_000):
        clock.late(there(here), here + 3)
    return clock, there, here


@pytest.mark.parametrize("ppm", [-100, 100])
def test_after_a_day_of_drift_a_fresh_press_is_fresh_and_a_late_one_late(ppm):
    clock, there, here = _day(ppm)
    here += 29_000
    assert abs(clock.read(here) - there(here)) < 50
    assert clock.late(there(here), here + 5) < 0.05
    assert 2.9 < clock.late(there(here), here + 3000) < 3.1
    assert clock.late(there(here + 4000), here + 4005) < 0.05


def test_a_first_message_that_was_late_is_corrected_by_the_next():
    clock = boneio_api._NeighbourClock()
    assert clock.read(0) is None
    assert clock.late(1000, 14_000) == 0                   # 4 s on its way, which cannot be known yet
    assert clock.late(5000, 14_010) == 0
    assert clock.read(14_010) == 5000
    assert 2.9 < clock.late(6000, 18_010) < 3.1


async def test_a_cancelled_command_stays_cancelled(peer, silent):
    async with connected(peer) as device:
        command = asyncio.create_task(device.control_output("out1", "ON"))
        await until(lambda: silent)
        command.cancel()
        with pytest.raises(asyncio.CancelledError):
            await command


# ── the link ─────────────────────────────────────────────────────────────


async def test_a_peer_that_is_down_at_start_is_retried(peer, caplog):
    caplog.set_level(logging.INFO, boneio_api.__name__)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))                           # taken, and nobody listens
    device = peer.device(sock.getsockname()[1])
    await device.start_connection()
    assert device.link is LinkState.CONNECTING
    await until(lambda: device.link is LinkState.OFFLINE)
    await asyncio.sleep(0.2)
    async with serving(peer.app, sock):
        await until(lambda: device.link is LinkState.CONNECTED)
        lines = [r.getMessage().rsplit(": ")[-1] for r in caplog.records if r.name == boneio_api.__name__]
    assert lines == ["connecting", "offline", "connected"]


async def _attempts(monkeypatch) -> list[str]:
    seen: list[str] = []
    real = route.check_api_key
    monkeypatch.setattr(route, "check_api_key", lambda secret, **kw: seen.append(secret) or real(secret, **kw))
    return seen


async def test_a_revoked_key_stops_and_asks_to_pair_again(peer, monkeypatch):
    seen = await _attempts(monkeypatch)
    async with connected(peer) as device:
        ups, on_up = recorder()
        device.register_output_callback("out1", lambda *_: None)
        device.register_availability_callback("out1", on_up)
        peer.native.keys.revoke(peer.key.id)
        await until(lambda: device.link is LinkState.PAIR_AGAIN)
        await asyncio.sleep(0.2)                          # more than three of the longest wait
        assert len(seen) == 1
        assert ups == [(True,), (False,)]
        assert device._task.done()
        # From the start too, and once it is paired again it connects again.
        await device.start_connection()
        await until(lambda: device.link is LinkState.PAIR_AGAIN)
        await asyncio.sleep(0.2)
        assert len(seen) == 2
        key, secret = peer.native.keys.create("again", "pawel", KeyScope.CONTROLLER, 365)
        peer.store.set_key(SERIAL, {"id": key.id, "secret": secret, "created_at": key.created_at,
                                    "expires_at": key.expires_at})
        await device.start_connection()
        await until(lambda: device.link is LinkState.CONNECTED)


async def test_a_new_authority_never_gets_the_key(peer, monkeypatch, tmp_path):
    monkeypatch.undo()
    monkeypatch.setattr(aioboneio_client, "BACKOFF_SECONDS", (0.01, 0.01, 30))
    starts = []
    start = aioboneio.Client.start
    monkeypatch.setattr(aioboneio.Client, "start", lambda client: starts.append(client) or start(client))
    seen = await _attempts(monkeypatch)
    old, new = tls_material.make_ca("old"), tls_material.make_ca("new")
    files = tuple(str(path) for path in tls_material.make_leaf(new).write(tmp_path, "leaf"))
    headers = []

    async def watched(scope, receive, send):
        if scope["type"] != "lifespan":
            headers.extend(name.lower() for name, _ in scope["headers"])
        await peer.app(scope, receive, send)

    peer.pair(ca=old.cert.decode())
    async with serving(watched, tls=files) as port:
        device = peer.device(port)
        await device.start_connection()
        await until(lambda: device.link is LinkState.CERTIFICATE_CHANGED)
        await asyncio.sleep(0.2)
        assert device.link is LinkState.CERTIFICATE_CHANGED and not device._task.done()
        assert headers == [] and seen == []
        assert len(starts) == 1                           # tried again only after the longest wait
        await device.disconnect()
        # The same server is trusted by who holds its authority, and then gets the key.
        peer.pair(ca=new.cert.decode())
        await device.start_connection()
        await until(lambda: device.link is LinkState.CONNECTED)
        assert b"authorization" in headers and len(seen) == 1


async def test_a_certificate_by_host_name_is_checked_with_the_systems_authorities(peer, monkeypatch, tmp_path):
    monkeypatch.undo()
    files = tuple(str(path) for path in tls_material.make_leaf(tls_material.make_ca()).write(tmp_path, "leaf"))
    async with serving(peer.app, tls=files) as port:
        device = peer.device(port)
        await device.start_connection()                   # paired without a ca
        await until(lambda: device.link is LinkState.CERTIFICATE_CHANGED)


async def test_a_pairing_that_cannot_be_used_asks_to_pair_again(peer, monkeypatch):
    device = peer.device(1)
    monkeypatch.setattr(boneio_api, "_tls_context", MagicMock(side_effect=aioboneio.PairingError("no")))
    await device.start_connection()
    await until(lambda: device.link is LinkState.PAIR_AGAIN)

    monkeypatch.setattr(boneio_api, "_tls_context", lambda ca: None)
    peer.store.set_key(SERIAL, {"id": "k"})
    await device.start_connection()
    await until(device._task.done)
    assert device.link is LinkState.PAIR_AGAIN


async def test_a_neighbour_never_paired_is_said_to_be_so_once(peer, caplog):
    nobody = peer.device(1, serial="blk_nobody")
    await nobody.start_connection()
    await until(nobody._task.done)
    assert nobody.link is LinkState.NOT_PAIRED
    told = [(r.levelname, r.getMessage()) for r in caplog.records if r.name == boneio_api.__name__ and r.levelno > 20]
    assert told == [("WARNING", "Remote device 'cellar' (127.0.0.1): not paired; "
                                "pair it in Settings > Connections > Remote devices")]
    assert await nobody.control_output("out1", "ON") is False
    assert "pair_again" not in caplog.text
    # Paired since, it connects.
    peer.store.put(PairedController("blk_nobody", "pinned", None, peer.store.get(SERIAL).key, {}))
    await nobody.start_connection()
    await until(lambda: nobody.link is not LinkState.NOT_PAIRED)


def test_a_stored_authority_that_does_not_load_is_no_authority():
    with pytest.raises(aioboneio.PairingError):
        boneio_api._tls_context("not a certificate")


async def test_another_controller_at_the_address_is_not_used(peer, monkeypatch):
    seen = await _attempts(monkeypatch)
    entry = peer.store.get(SERIAL)
    entry.serial = "blk_other"
    entry.catalogue = {"outputs": [{"id": "mine"}]}
    peer.store.put(entry)
    async with serving(peer.app) as port:
        device = peer.device(port, serial="blk_other")
        states, on_state = recorder()
        device.register_output_callback("out1", on_state)
        await device.start_connection()
        await until(lambda: device._task.done())
        assert device.link is LinkState.PAIR_AGAIN
        await asyncio.sleep(0.2)
        assert states == [] and len(seen) == 1
        assert device.outputs == [{"id": "mine"}]
        assert peer.store.get("blk_other").catalogue == entry.catalogue


async def test_the_serial_is_compared_as_the_configuration_compares_it(peer):
    entry = peer.store.get(SERIAL)
    entry.serial = "BLKTEST01"
    peer.store.put(entry)
    async with serving(peer.app) as port:
        device = peer.device(port, serial="BLKTEST01")
        await device.start_connection()
        await until(lambda: device.link is LinkState.CONNECTED)


async def test_a_full_controller_is_told_from_one_that_is_away(peer):
    others = [Client() for _ in range(route.MAX_CLIENTS)]
    peer.bus.native.clients.update(others)
    async with serving(peer.app) as port:
        device = peer.device(port)
        await device.start_connection()
        await until(lambda: device.link is LinkState.FULL)
        peer.bus.native.clients.difference_update(others)
        await until(lambda: device.link is LinkState.CONNECTED)


async def test_an_api_turned_off_is_told_and_retried(peer):
    route.set_native_bus(None)
    async with serving(peer.app) as port:
        device = peer.device(port)
        await device.start_connection()
        await until(lambda: device.link is LinkState.API_OFF)
        route.set_native_bus(peer.bus.native)
        await until(lambda: device.link is LinkState.CONNECTED)


async def test_another_version_of_the_protocol_ends_the_attempts(peer, monkeypatch):
    monkeypatch.setattr(bus_module, "VERSION", 3)
    monkeypatch.setattr(bus_module, "MIN_VERSION", 2)
    async with serving(peer.app) as port:
        device = peer.device(port)
        await device.start_connection()
        await until(lambda: device.link is LinkState.VERSION)
        await until(device._task.done)


async def test_a_renewed_key_is_stored_before_it_is_used(peer, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    seen = await _attempts(monkeypatch)
    old = peer.native.secrets[KeyScope.CONTROLLER]
    peer.pair(days=5)
    stored_when_used = []
    real = route.check_api_key

    def check(secret, **kw):
        stored_when_used.append(peer.store.get(SERIAL).key["secret"] == secret)
        return real(secret, **kw)

    monkeypatch.setattr(route, "check_api_key", check)
    async with serving(peer.app) as port:
        device = peer.device(port)
        await device.start_connection()
        await until(lambda: len(seen) == 2 and device.link is LinkState.CONNECTED)
        assert seen[0] == old != seen[1]
        assert stored_when_used == [True, True]
        assert await device.control_output("out1", "ON")
    assert not any(secret in caplog.text for secret in seen)


async def test_a_key_that_cannot_be_stored_is_not_used(peer, monkeypatch):
    seen = await _attempts(monkeypatch)
    peer.pair(days=5)
    tried = []
    monkeypatch.setattr(peer.store, "set_key", lambda *a: tried.append(a) or (_ for _ in ()).throw(
        ControllerStoreError("full")))
    async with connected(peer) as device:
        await until(lambda: tried)
        await asyncio.sleep(0.1)
        assert len(seen) == 1
        assert await device.control_output("out1", "ON")


async def test_a_key_being_stored_when_the_connection_is_lost_is_the_one_used_next(peer, monkeypatch):
    """The neighbour drops it for another renewal, so the store and the client must not part."""
    monkeypatch.setattr(aioboneio_client, "BACKOFF_SECONDS", (0.3,))
    seen = await _attempts(monkeypatch)
    peer.pair(days=5)
    storing, go_on, real = threading.Event(), threading.Event(), peer.store.set_key

    def set_key(*args):
        storing.set()
        go_on.wait(5)
        real(*args)

    monkeypatch.setattr(peer.store, "set_key", set_key)
    async with serving(peer.app) as port:
        device = peer.device(port)
        await device.start_connection()
        await until(storing.is_set)
        for client in peer.bus.native.clients:
            client.closing = True
            client.wake.set()
        await until(lambda: device.link is LinkState.OFFLINE)
        await asyncio.sleep(0.05)
        go_on.set()
        await until(lambda: device.link is LinkState.CONNECTED)
        await asyncio.sleep(0.1)
        old, stored = peer.native.secrets[KeyScope.CONTROLLER], peer.store.get(SERIAL).key["secret"]
        assert seen == [old, stored] and old != stored


async def test_a_key_renewed_while_the_controller_is_paired_again_does_not_replace_the_new_one(peer, renewing):
    newer = {**peer.store.get(SERIAL).key, "id": "newer"}
    real = peer.store.set_key

    def paired_meanwhile(*args):
        peer.store.put(PairedController(SERIAL, "pinned", None, newer, {}))
        real(*args)

    peer.store.set_key = paired_meanwhile
    async with connected(peer) as device:
        await until(lambda: peer.store.key_id(SERIAL) == "newer")
        await asyncio.sleep(0.1)
        assert peer.store.get(SERIAL).key == newer
        assert device.link is LinkState.CONNECTED and not device.goes_on   # with the old key, so a reload replaces it


async def test_the_link_tells_since_when_and_where_if_not_at_the_configured_address(peer, around, gone):
    async with serving(peer.app) as port:
        around.found = [at(port)]
        device = peer.device(gone)
        assert device.serial == SERIAL and device.followed is None
        before = datetime.now(UTC)
        await device.start_connection()
        await until(lambda: device.link is LinkState.CONNECTED)
        since = device.since
        assert before - timedelta(seconds=1) < since <= datetime.now(UTC)
        await asyncio.sleep(0.05)
        assert abs(device.since - since) < timedelta(seconds=0.04)       # not that of the last message
        assert device.followed == ("127.0.0.1", port)
        await device.disconnect()
        assert device.since > since and device.followed is None


def _others() -> set[asyncio.Task]:
    return asyncio.all_tasks() - {asyncio.current_task()}


async def test_disconnect_leaves_nothing_whenever_it_comes(peer, monkeypatch):
    sessions = []
    real = aiohttp.ClientSession
    monkeypatch.setattr(boneio_api.aiohttp, "ClientSession", lambda *a, **k: sessions.append(real(*a, **k)) or sessions[-1])
    never = peer.device(1)
    await never.disconnect()                              # before it was started
    async with serving(peer.app) as port:
        await asyncio.sleep(0.05)
        for hops in (0, 1, 2, 3, 5, 8, 12, 20, 40, 80, 160):
            before = _others()
            device = peer.device(port)
            ups, on_up = recorder()
            device.register_output_callback("out1", lambda *_: None)
            device.register_availability_callback("out1", on_up)
            await device.start_connection()
            await device.start_connection()               # started already
            for _ in range(hops):
                await asyncio.sleep(0.0005)
            first = asyncio.create_task(device.disconnect())
            for _ in range(hops % 4 + 1):
                await asyncio.sleep(0)
            await device.disconnect()                     # while the first is still cleaning up
            await first
            told = len(ups)
            assert device._task.done() and device._client is None
            assert ups[-1] == (False,)
            await until(lambda: not peer.bus.native.clients)
            await asyncio.sleep(0.01)
            assert len(ups) == told and not device._listeners
            ours = [t for t in _others() - before if "aioboneio" in repr(t) or "boneio_api.py" in repr(t)]
            assert ours == []
    assert sessions and all(session.closed for session in sessions)


# ── a planned reconnect ──────────────────────────────────────────────────


@pytest.fixture
def renewing(peer, monkeypatch):
    """The key is renewed as soon as the device connects; ``then`` runs once the new one is stored, before its first use."""
    peer.pair(days=5)
    made = SimpleNamespace(then=lambda: None, stored=False)
    real = peer.store.set_key

    def set_key(*args):
        real(*args)
        made.then()
        made.stored = True

    monkeypatch.setattr(peer.store, "set_key", set_key)
    return made


def _lamp(peer, device):
    """A remote output on out1, which is on, that is to turn off when its device goes away; and what it was told."""
    peer.publish(f"{P}/output/out1", {"state": "ON"}, retain=True)
    lamp = RemoteOutputBase(id="lamp", name="Lamp", device_id="cellar", output_id="out1", remote_source="boneio_api",
                            event_bus=MagicMock(), on_disconnect="turn_off")
    told, real = [], lamp.on_device_availability_change
    lamp.on_device_availability_change = lambda up: (told.append(up), real(up))
    _bind(lamp, device)
    return lamp, told


async def test_a_renewed_key_does_not_turn_the_light_off(peer, renewing, monkeypatch):
    seen = await _attempts(monkeypatch)
    async with serving(peer.app) as port:
        device = peer.device(port)
        lamp, told = _lamp(peer, device)
        covers, on_cover = recorder()
        states, on_state = recorder()
        links, on_link = recorder()
        device.register_cover_callback("c1", on_cover)
        device.register_input_callback("in2", on_state, lambda *_: None, on_link)
        await device.start_connection()
        await until(lambda: len(seen) == 2 and device.link is LinkState.CONNECTED)
        await asyncio.sleep(0.05)
        assert (lamp.state, told, peer.commands) == ("ON", [False, True], [])
        # An input is told of the gap: a release may have fallen into it.
        assert len(covers) == 1 and states == [(False, True, False)] and links == [(False,), (True,)] * 2
        peer.publish(f"{P}/input/in2", "pressed", retain=True)
        await until(lambda: len(states) == 2)
        assert states[-1] == (True, False, False)


async def test_a_renewal_that_cannot_connect_again_is_a_loss(peer, renewing, monkeypatch):
    renewing.then = lambda: monkeypatch.setattr(route, "MAX_CLIENTS", 0)
    async with serving(peer.app) as port:
        device = peer.device(port)
        lamp, told = _lamp(peer, device)
        await device.start_connection()
        await until(lambda: device.link is LinkState.FULL)
        assert (lamp.state, told) == ("OFF", [False, True, False])


@pytest.fixture
def held(peer, renewing):
    """The peer's application, where the connection with the renewed key waits for ``held.release``."""
    release = asyncio.Event()

    async def app(scope, receive, send):
        if scope["type"] == "websocket" and renewing.stored:
            await release.wait()
        await peer.app(scope, receive, send)

    yield SimpleNamespace(app=app, release=release)
    release.set()


async def test_a_renewal_that_hangs_is_a_loss_after_a_while(peer, renewing, held, monkeypatch):
    monkeypatch.setattr(boneio_api, "RECONNECT_SECONDS", 0.2)
    async with serving(held.app) as port:
        device = peer.device(port)
        lamp, told = _lamp(peer, device)
        await device.start_connection()
        await until(lambda: renewing.stored and device.link is LinkState.CONNECTING)
        await asyncio.sleep(0.05)
        assert (lamp.state, told) == ("ON", [False, True])
        assert await device.control_output("out1", "ON") is False
        await until(lambda: len(told) == 3)
        assert (lamp.state, told[-1]) == ("OFF", False)
        held.release.set()
        await until(lambda: device.link is LinkState.CONNECTED)
        assert told[-1] is True


async def _in_the_gap(peer, port, renewing):
    """A device that is about to connect with its renewed key, and a lamp on it that is on."""
    peer.fake._outputs["out1"]["state"] = "ON"
    device = peer.device(port)
    lamp, told = _lamp(peer, device)
    await device.start_connection()
    await until(lambda: renewing.stored and device.link is LinkState.CONNECTING)
    return device, lamp, told


async def test_an_off_during_a_renewal_waits_for_the_new_connection(peer, renewing, held):
    async with serving(held.app) as port:
        device, lamp, told = await _in_the_gap(peer, port, renewing)
        off = asyncio.create_task(lamp.async_turn_off())
        await asyncio.sleep(0.05)
        assert not off.done()
        held.release.set()
        await off
        await asyncio.sleep(0.05)
        assert peer.commands == [("output/out1/set", "OFF")]
        assert lamp.state == "OFF" and not lamp._forced_off and told == [False, True]


async def test_an_off_a_long_renewal_did_not_take_is_sent_once_after_it(peer, renewing, held, monkeypatch):
    """No loss is told, and another lamp of the neighbour is not touched."""
    monkeypatch.setattr(boneio_api, "COMMAND_TIMEOUT", 0.1)
    async with serving(held.app) as port:
        device, lamp, told = await _in_the_gap(peer, port, renewing)
        ups, on_up = recorder()
        device.register_output_callback("out2", lambda *_: None)
        device.register_availability_callback("out2", on_up)
        start = asyncio.get_running_loop().time()
        await lamp.async_turn_off()
        assert asyncio.get_running_loop().time() - start < 0.2
        assert lamp.state == "ON" and lamp._forced_off and peer.commands == []
        held.release.set()
        await until(lambda: lamp.state == "OFF")
        await asyncio.sleep(0.05)
        assert peer.commands == [("output/out1/set", "OFF")]
        assert not lamp._forced_off and told == [False, True, True]
        assert ups == [(True,)]                           # registered in the gap, told after it


async def test_a_toggle_a_long_renewal_did_not_take_is_never_sent(peer, renewing, held, monkeypatch):
    monkeypatch.setattr(boneio_api, "COMMAND_TIMEOUT", 0.1)
    async with serving(held.app) as port:
        device, _, _ = await _in_the_gap(peer, port, renewing)
        assert await device.control_output("out1", "TOGGLE") is False
        held.release.set()
        await until(lambda: device.link is LinkState.CONNECTED)
        await asyncio.sleep(0.05)
        assert peer.commands == [] and device._silent_until == 0


@pytest.mark.parametrize(("obeyed", "resent"), [(False, ["OFF"]), (True, [])])
async def test_an_off_a_dead_connection_did_not_answer_is_sent_again_after_a_new_address(
        peer, monkeypatch, obeyed, resent):
    """Unless the neighbour turns out to have carried it out; no loss is told for the change of address."""
    monkeypatch.setattr(boneio_api, "COMMAND_TIMEOUT", 0.05)
    seen = await _attempts(monkeypatch)
    never, asked, obey = asyncio.Event(), [], peer.bus.manager.receive_message
    peer.fake._outputs["out1"]["state"] = "ON"

    async def receive(topic, payload):
        asked.append(payload.upper())
        await never.wait()

    async with connected(peer) as device:
        lamp, told = _lamp(peer, device)
        await until(lambda: lamp.state == "ON")
        peer.bus.manager.receive_message = receive
        command = AsyncMock(side_effect=device._client.command)
        monkeypatch.setattr(device._client, "command", command)
        await lamp.async_turn_off()
        peer.publish(f"{P}/output/out2", {"state": "OFF"}, retain=True)
        await asyncio.sleep(0.05)                         # heard again, and it may still carry the first one out
        assert asked == ["OFF"] and command.await_count == 1 and lamp._forced_off
        peer.bus.manager.receive_message = obey
        device._client.set_address("127.0.0.1", device._port)
        if obeyed:
            peer.publish(f"{P}/output/out1", {"state": "OFF"}, retain=True)
        await until(lambda: len(seen) == 2 and device.link is LinkState.CONNECTED and lamp.state == "OFF")
        await asyncio.sleep(0.05)
        assert [payload for _, payload in peer.commands] == resent
        assert not lamp._forced_off and False not in told
        never.set()


async def test_little_time_left_after_a_renewal_does_not_make_the_peer_silent(peer, renewing, held, silent, monkeypatch):
    monkeypatch.setattr(boneio_api, "COMMAND_TIMEOUT", 0.4)
    async with serving(held.app) as port:
        device, _, _ = await _in_the_gap(peer, port, renewing)
        asyncio.get_running_loop().call_later(0.25, held.release.set)
        assert await device.control_output("out1", "OFF") is False
        assert silent == ["OFF"] and device._silent_until == 0


async def test_a_command_whose_time_is_over_is_not_sent(peer, monkeypatch):
    async with connected(peer) as device:
        monkeypatch.setattr(boneio_api, "COMMAND_TIMEOUT", 0)
        assert await device.control_output("out1", "ON") is False
        await asyncio.sleep(0.05)
        assert peer.commands == []


async def test_an_off_while_the_peer_is_away_is_sent_once_when_it_is_back(peer, monkeypatch):
    async with connected(peer) as device:
        peer.fake._outputs["out1"]["state"] = "ON"
        lamp, _ = _lamp(peer, device)
        await until(lambda: lamp.state == "ON")
        limit = route.MAX_CLIENTS
        monkeypatch.setattr(route, "MAX_CLIENTS", 0)
        for client in peer.bus.native.clients:
            client.closing = True
            client.wake.set()
        await until(lambda: not lamp.available)
        await lamp.async_turn_off()
        monkeypatch.setattr(route, "MAX_CLIENTS", limit)
        await until(lambda: peer.commands)
        await asyncio.sleep(0.05)
        assert peer.commands == [("output/out1/set", "OFF")] and not lamp._forced_off


async def test_an_off_not_sent_to_a_silent_peer_is_sent_once_it_is_heard(peer, monkeypatch):
    monkeypatch.setattr(boneio_api, "COMMAND_TIMEOUT", 0.05)
    release, asked = asyncio.Event(), []

    async def receive(topic, payload):
        asked.append((topic.removeprefix(f"{P}/cmd/"), payload.upper()))
        await release.wait()

    async with connected(peer) as device:
        lamp, _ = _lamp(peer, device)
        await until(lambda: lamp.state == "ON")
        peer.bus.manager.receive_message = receive
        assert await device.control_output("out4", "ON") is False
        await lamp.async_turn_off()
        assert asked == [("output/out4/set", "ON")]
        release.set()
        peer.publish(f"{P}/output/out2", {"state": "OFF"}, retain=True)
        await until(lambda: len(asked) == 2)
        await asyncio.sleep(0.05)
        assert asked[1:] == [("output/out1/set", "OFF")] and lamp.state == "OFF"


async def test_only_what_changed_meanwhile_is_told_after_a_renewal(peer, renewing, held):
    async with serving(held.app) as port:
        device = peer.device(port)
        lamp, told = _lamp(peer, device)
        states, on_state = recorder()
        links, on_link = recorder()
        device.register_input_callback("in2", on_state, lambda *_: None, on_link)
        await device.start_connection()
        await until(lambda: renewing.stored and device.link is LinkState.CONNECTING)
        peer.publish(f"{P}/input/in2", "pressed", retain=True)
        held.release.set()
        await until(lambda: device.link is LinkState.CONNECTED)
        assert states == [(False, True, False), (True, True, False)]    # read, not seen changing
        assert links == [(False,), (True,)] * 2 and told == [False, True] and lamp.state == "ON"


async def test_disconnecting_during_a_renewal_is_a_loss(peer, renewing, held):
    async with serving(held.app) as port:
        device = peer.device(port)
        _, told = _lamp(peer, device)
        await device.start_connection()
        await until(lambda: renewing.stored and device.link is LinkState.CONNECTING)
        await device.disconnect()
        assert told == [False, True, False]
        assert device._reconnecting is None


async def test_a_connection_can_start_while_the_last_one_ends(peer):
    async with serving(peer.app) as port:
        for hops in range(6):
            device = peer.device(port)
            await device.start_connection()
            await until(lambda device=device: device.link is LinkState.CONNECTED)
            ending = asyncio.create_task(device.disconnect())
            for _ in range(hops):
                await asyncio.sleep(0)
            await asyncio.sleep(0)
            await device.start_connection()
            await device.start_connection()
            ups, on_up = recorder()
            device.register_output_callback("out1", lambda *_: None)
            device.register_availability_callback("out1", on_up)
            await ending
            await until(lambda device=device: device.link is LinkState.CONNECTED)
            assert ups == [(False,), (True,)]
            await until(lambda: len(peer.bus.native.clients) == 1)
            # And one that is ended while it still waits for the last one.
            ending = asyncio.create_task(device.disconnect())
            await asyncio.sleep(0)
            await device.start_connection()
            await asyncio.sleep(0)
            await device.disconnect()
            assert device._client is None and not device._tasks and device.link is LinkState.OFFLINE
            await ending
            await until(lambda: not peer.bus.native.clients)


async def test_a_connection_waits_for_every_one_before_it(peer, monkeypatch):
    """The last one but one still closes, and the one that waited for it is given up: the end of the first is late."""
    release = asyncio.Event()
    real = boneio_api.Client.stop

    async def slow(client):
        await real(client)
        await release.wait()

    async with serving(peer.app) as port:
        device = peer.device(port)
        await device.start_connection()
        await until(lambda: device.link is LinkState.CONNECTED)
        monkeypatch.setattr(boneio_api.Client, "stop", slow)
        ends = [asyncio.create_task(device.disconnect())]
        await asyncio.sleep(0.01)
        await device.start_connection()
        await asyncio.sleep(0.01)
        ends.append(asyncio.create_task(device.disconnect()))
        await asyncio.sleep(0.01)
        await device.start_connection()
        await asyncio.sleep(0.2)
        monkeypatch.setattr(boneio_api.Client, "stop", real)
        release.set()
        await until(lambda: device.link is LinkState.CONNECTED)
        await asyncio.sleep(0.05)
        assert await device.control_output("out1", "ON") is True
        await asyncio.wait(ends)


async def test_a_connection_can_start_right_after_the_pairing_was_refused(peer):
    async with connected(peer) as device:
        key, secret = peer.native.keys.create("again", "pawel", KeyScope.CONTROLLER, 365)
        peer.store.set_key(SERIAL, {"id": key.id, "secret": secret, "created_at": key.created_at,
                                    "expires_at": key.expires_at})
        peer.native.keys.revoke(peer.key.id)
        async with asyncio.timeout(3):
            while device.link is not LinkState.PAIR_AGAIN:
                await asyncio.sleep(0)
        assert not device._task.done()
        await device.start_connection()
        await until(lambda: device.link is LinkState.CONNECTED)
        assert await device.control_output("out1", "ON")


# ── entities ─────────────────────────────────────────────────────────────


async def test_the_lists_say_what_can_be_done_with_each(peer):
    async with connected(peer) as device:
        outputs = {o["id"]: o for o in device.outputs}
        assert outputs["out1"] == {"id": "out1", "name": "Out 1", "type": "switch"}
        assert outputs["out2"] == {"id": "out2", "name": "Hall light", "type": "light", "supports_brightness": False}
        assert outputs["out3"]["supports_brightness"] is True and outputs["out4"]["type"] == "valve"
        assert set(outputs) == {"out1", "out2", "out3", "out4", "g1", "g2", "away"}
        assert device.covers == [
            {"id": "c1", "name": "Garage blind", "kind": "time", "supports_tilt": False, "supports_position": True},
            {"id": "c2", "name": "Kitchen blind", "kind": "venetian", "supports_tilt": True, "supports_position": True},
        ]
        inputs = {i["id"]: i for i in device.inputs}
        assert inputs["in2"] == {"id": "in2", "name": "Window", "mode": "binary_sensor", "device_class": "window"}
        assert inputs["in1"]["mode"] == "event" and "single" in inputs["in1"]["event_types"]
        assert device.to_dict()["outputs"] == device.outputs and device.to_dict()["covers"] == device.covers


async def test_the_lists_are_made_once_per_change(peer, monkeypatch):
    made = []
    real = boneio_api._describe
    monkeypatch.setattr(boneio_api, "_describe", lambda *a: made.append(1) or real(*a))
    async with connected(peer) as device:
        await until(lambda: peer.store.get(SERIAL).catalogue)
        for _ in range(5):
            assert device.outputs and device.covers and device.inputs
        assert len(made) == 1
        _announce_switch(peer, "new")
        await until(lambda: len(device.outputs) == 8)
        assert len(made) == 2


async def test_offline_lists_come_from_the_store(peer):
    async with connected(peer) as device:
        live = {"outputs": device.outputs, "covers": device.covers, "inputs": device.inputs}
        await until(lambda: peer.store.get(SERIAL).catalogue == live)
    gone = peer.device(1)
    await gone.start_connection()
    await until(lambda: gone.link is LinkState.OFFLINE)
    assert {"outputs": gone.outputs, "covers": gone.covers, "inputs": gone.inputs} == live


async def test_a_peer_still_starting_does_not_replace_a_fuller_list(peer):
    peer.pair(outputs=[{"id": "stored"}], covers=[], inputs=[])
    peer.bus.native.ready = False
    async with connected(peer) as device:
        await asyncio.sleep(0.1)
        assert device.outputs == peer.store.get(SERIAL).catalogue["outputs"] == [{"id": "stored"}]
        peer.bus.native.mark_ready()
        await until(lambda: len(peer.store.get(SERIAL).catalogue["outputs"]) == 7)
        assert len(device.outputs) == 7


def _announce_switch(peer, output_id, name="New"):
    peer.publish(f"homeassistant/switch/{SERIAL}/{output_id}/config", ha_switch_availabilty_message(
        id=output_id, name=name, config_helper=peer.bus.manager.config_helper), retain=True)


async def test_a_burst_of_changes_writes_the_list_once(peer, monkeypatch):
    monkeypatch.setattr(boneio_api, "CATALOGUE_DELAY", 0.1)
    async with connected(peer) as device:
        await until(lambda: peer.store.get(SERIAL).catalogue)
        writes = []
        real = peer.store.set_catalogue
        monkeypatch.setattr(peer.store, "set_catalogue", lambda *a: writes.append(a) or real(*a))
        for number in range(8):
            _announce_switch(peer, f"new{number}")
        await until(lambda: len(device.outputs) == 15)
        await until(lambda: writes)
        await asyncio.sleep(0.2)
        assert len(writes) == 1 and len(peer.store.get(SERIAL).catalogue["outputs"]) == 15


async def test_an_id_used_twice_keeps_the_first(peer, caplog):
    _announce_switch(peer, "g1", name="Same id")          # an output, beside the group g1
    async with connected(peer) as device:
        assert [o["name"] for o in device.outputs if o["id"] == "g1"] == ["All lights"]
        _announce_switch(peer, "other")
        await until(lambda: any(o["id"] == "other" for o in device.outputs))
    assert sum("g1" in r.getMessage() for r in caplog.records if r.name == boneio_api.__name__) == 1


async def test_an_entity_without_a_configuration_id_is_left_out(peer):
    """An older controller sends none."""
    payload = ha_switch_availabilty_message(id="old", name="Old", config_helper=peer.bus.manager.config_helper)
    peer.publish(f"homeassistant/switch/{SERIAL}/old/config", set_meta(payload, config_id=None), retain=True)
    async with connected(peer) as device:
        assert "boneio_blk_test01_outputold" in device._client.entities
        assert len(device.outputs) == 7


# ── callbacks ────────────────────────────────────────────────────────────


async def test_a_cover_is_told_as_the_remote_cover_takes_it(peer):
    async with connected(peer) as device:
        states, on_state = recorder()
        device.register_cover_callback("c2", on_state)
        assert states == [({"position": 0.4, "tilt": 0.7, "current_operation": 0},)]
        for state, operation in (("opening", 1), ("closing", 2)):
            peer.publish(f"{P}/cover/c2/state", state, retain=True)
            await until(lambda operation=operation: states[-1][0]["current_operation"] == operation)
        cover = RemoteCoverOutput(id="kitchen", name="Kitchen", device_id="cellar", cover_id="c2",
                                  remote_source="boneio_api", event_bus=MagicMock())
        _bind(cover, device)
        assert (cover.position, cover.tilt, cover.current_operation) == (40, 70, "closing")
        assert cover.available and cover.supports_tilt


async def test_a_cover_that_gets_slats_on_the_neighbour_is_told_with_them(peer):
    async with connected(peer) as device:
        cover = RemoteCoverOutput(id="roller", name="Roller", device_id="cellar", cover_id="c1",
                                  remote_source="boneio_api", event_bus=MagicMock())
        _bind(cover, device)
        assert cover.kind == "cover"
        cover._event_bus.trigger_event.reset_mock()
        payload = ha_cover_with_tilt_availabilty_message(
            id="c1", name="Roller", device_class="blind", config_helper=peer.bus.manager.config_helper)
        peer.publish(f"homeassistant/cover/{SERIAL}/c1/config", set_meta(payload, source="cover"), retain=True)
        await until(lambda: cover._event_bus.trigger_event.called)
        assert cover._event_bus.trigger_event.call_args.args[0].state.kind == "venetian"


@pytest.mark.parametrize("order", [("output", "cover"), ("cover", "output")])
async def test_an_output_and_a_cover_of_one_id_have_their_own_availability(peer, order):
    _announce_switch(peer, "c1")
    async with connected(peer) as device:
        ups = {}
        for kind in order:
            getattr(device, f"register_{kind}_callback")("c1", lambda *_: None)
            ups[kind], on_up = recorder()
            device.register_availability_callback("c1", on_up)
        assert ups == {"output": [(True,)], "cover": [(True,)]}
        peer.publish(f"homeassistant/switch/{SERIAL}/c1/config", "", retain=True)
        await until(lambda: ups["output"][-1] == (False,))
        assert ups["cover"] == [(True,)]
        _announce_switch(peer, "c1")
        await until(lambda: ups["output"][-1] == (True,))
        device.unregister_output_callback("c1")
        peer.publish(f"homeassistant/switch/{SERIAL}/c1/config", "", retain=True)
        peer.publish(f"homeassistant/cover/{SERIAL}/c1/config", "", retain=True)
        await until(lambda: ups["cover"][-1] == (False,))
        assert ups["output"] == [(True,), (False,), (True,)]


async def test_a_loss_is_told_once_and_a_return_after_the_state(peer):
    order = []
    async with serving(peer.app) as port:
        device = peer.device(port)
        for kind, name in (("output", "out1"), ("cover", "c1")):
            getattr(device, f"register_{kind}_callback")(name, lambda *a, name=name: order.append((name, "state")))
            device.register_availability_callback(name, lambda up, name=name: order.append((name, up)))
        assert order == [("out1", False), ("c1", False)]
        await device.start_connection()
        back = [("out1", "state"), ("c1", "state"), ("out1", True), ("c1", True)]
        await until(lambda: len(order) == 6)
        assert order[2:] == back
        for client in peer.bus.native.clients:
            client.closing = True
            client.wake.set()
        await until(lambda: len(order) == 12)
        assert order[6:] == [("out1", False), ("c1", False), *back]


async def test_an_unavailable_group_is_not_shown_as_available(peer):
    """A remote cover takes any state for a sign of life, so an unavailable one's is held back."""
    _group(peer)
    payload = ha_cover_with_tilt_availabilty_message(
        id="all", name="All", device_class="blind", config_helper=peer.bus.manager.config_helper)
    payload["availability"] = [*payload["availability"], {"topic": f"{P}/cover/all/availability"}]
    peer.publish(f"homeassistant/cover/{SERIAL}/all/config", set_meta(payload, source="group"), retain=True)
    async with connected(peer) as device:
        cover = RemoteCoverOutput(id="all", name="All", device_id="cellar", cover_id="all",
                                  remote_source="boneio_api", event_bus=MagicMock())
        _bind(cover, device)
        assert not cover.available
        peer.publish(f"{P}/cover/all/pos", {"position": 10, "tilt": 0}, retain=True)
        await until(lambda: device._client.entities["boneio_blk_test01_coverall"].state["position"] == 10)
        assert not cover.available
        peer.publish(f"{P}/cover/all/availability", "online", retain=True)
        await until(lambda: cover.available)
        assert cover.position == 10


async def test_an_input_tells_what_it_learnt_from_what_changed(peer):
    async with serving(peer.app) as port:
        device = peer.device(port)
        states, on_state = recorder()
        links, on_link = recorder()
        device.register_input_callback("in2", on_state, lambda *_: None, on_link)
        assert states == [] and links == [(False,)]
        await device.start_connection()
        await until(lambda: links[-1] == (True,))
        assert states == [(False, True, False)]
        peer.publish(f"{P}/input/in2", "pressed", retain=True)
        await until(lambda: len(states) == 2)
        assert states[-1] == (True, False, False)
        # The link breaks and comes back: the state is learnt again.
        for client in peer.bus.native.clients:
            client.closing = True
            client.wake.set()
        await until(lambda: len(links) == 4)
        assert links[2:] == [(False,), (True,)] and states[2:] == [(True, True, False)]
        # Not known, then known: nothing was seen changing.
        peer.publish(f"{P}/input/in2", "?", retain=True)
        peer.publish(f"{P}/input/in2", "released", retain=True)
        await until(lambda: len(states) == 4)
        device.unregister_input_callback("in2")
        peer.publish(f"{P}/input/in2", "pressed", retain=True)
        await asyncio.sleep(0.05)
        assert len(states) == 4


async def test_an_event_is_told_once_with_its_duration(peer):
    async with connected(peer) as device:
        events, on_event = recorder()
        states, on_state = recorder()
        device.register_input_callback("in1", on_state, on_event, lambda up: None)
        peer.publish(f"{P}/input/in1", {"event_type": "long", "duration": 1.2})
        peer.publish(f"{P}/input/in1", {"event_type": "single"})
        await until(lambda: len(events) == 2)
        assert events == [("long", 1.2, None, False), ("single", None, None, False)] and states == []


async def test_a_callback_that_raises_does_not_stop_the_others(peer, caplog):
    async with connected(peer) as device:
        states, on_state = recorder()
        device.register_output_callback("out1", MagicMock(side_effect=RuntimeError("boom")))
        device.register_output_callback("out2", on_state)
        peer.publish(f"{P}/output/out1", {"state": "ON"}, retain=True)
        peer.publish(f"{P}/output/out2", {"state": "OFF"}, retain=True)
        await until(lambda: len(states) == 2)
    assert "boom" in caplog.text


# ── following the address ────────────────────────────────────────────────


def at(port, serial=SERIAL, **more) -> FoundController:
    return FoundController(**{"serial": serial, "name": "Cellar", "host": "127.0.0.1", "port": port,
                              "device_type": "32x10a", "api": True, "https": True} | more)


@pytest.fixture
def around(peer, monkeypatch):
    """What a search of the network finds, and how many were made; the peer is paired with its authority."""
    made = SimpleNamespace(found=[], searches=0)

    async def browse():
        made.searches += 1
        return list(made.found)

    monkeypatch.setattr(boneio_api, "browse", browse)
    peer.pair(ca="its authority")
    return made


@pytest.fixture
def gone():
    """A port nobody listens on."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        yield sock.getsockname()[1]


def _bound(port: int) -> socket.socket:
    """A socket at a port served before."""
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    return sock


async def _shut_down(peer, server, device) -> None:
    """End ``server``, and the connection of ``device`` it leaves open."""
    await server.__aexit__(None, None, None)
    for client in peer.bus.native.clients:
        client.closing = True
        client.wake.set()
    await until(lambda: device.link is LinkState.OFFLINE)


def _lines(caplog, text) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == boneio_api.__name__ and text in r.getMessage()]


async def test_a_controller_that_moved_before_the_start_is_found(peer, around, gone, caplog, monkeypatch):
    caplog.set_level(logging.INFO, boneio_api.__name__)
    tried = []
    start = aioboneio.Client.start
    monkeypatch.setattr(aioboneio.Client, "start", lambda client: tried.append(around.searches) or start(client))
    async with serving(peer.app) as port:
        around.found = [at(1, serial="blk_other"), at(2, api=False), at(3, https=False), at(gone), at(port, "BLKTEST01")]
        device = peer.device(gone)
        await device.start_connection()
        await until(lambda: device.link is LinkState.CONNECTED)
        await asyncio.sleep(0.05)
        assert tried == [0, 0, 0, 1]                      # three failures, a search, and only the right one tried
        assert await device.control_output("out1", "ON")
        assert device.is_at("127.0.0.1", gone, SERIAL) and not device.is_at("127.0.0.1", port, SERIAL)
        [line] = _lines(caplog, "is now at")
        assert f"127.0.0.1:{port}" in line and f"127.0.0.1:{gone}" in line


async def test_a_controller_that_moves_is_followed_and_the_loss_is_told_once(peer, around, caplog):
    caplog.set_level(logging.INFO, boneio_api.__name__)
    first = serving(peer.app)
    old = await first.__aenter__()
    device = peer.device(old)
    ups, on_up = recorder()
    device.register_output_callback("out1", lambda *_: None)
    device.register_availability_callback("out1", on_up)
    await device.start_connection()
    await until(lambda: device.link is LinkState.CONNECTED)
    async with serving(peer.app) as port:
        around.found = [at(old), at(port)]
        await _shut_down(peer, first, device)
        await until(lambda: device.link is LinkState.CONNECTED and device._at[1] == port)
        await until(lambda: len(ups) == 4)
        await asyncio.sleep(0.05)
        assert ups == [(False,), (True,), (False,), (True,)] and around.searches == 1
        # A connection lost there and made again is no news.
        for client in peer.bus.native.clients:
            client.closing = True
            client.wake.set()
        await until(lambda: len(ups) == 6)
        assert ups[4:] == [(False,), (True,)] and around.searches == 1
        assert len(_lines(caplog, "is now at")) == 1


async def test_the_search_is_made_once_in_a_while(peer, around, gone, monkeypatch):
    starts = []
    start = aioboneio.Client.start
    monkeypatch.setattr(aioboneio.Client, "start", lambda client: starts.append(1) or start(client))
    device = peer.device(gone)
    await device.start_connection()
    await until(lambda: len(starts) == 8)
    assert around.searches == 1
    async with serving(peer.app) as port:
        around.found = [at(port)]
        monkeypatch.setattr(boneio_api, "SEARCH_SECONDS", 0.0)        # that while is over
        await until(lambda: device.link is LinkState.CONNECTED)
        assert around.searches >= 2


def _refusing(status: int, asked: list, headers: tuple = ()):
    """An application that answers every connection with an HTTP error."""
    async def app(scope, receive, send):
        if scope["type"] == "websocket":
            asked.append(status)
            await receive()
            await send({"type": "websocket.http.response.start", "status": status, "headers": list(headers)})
            await send({"type": "websocket.http.response.body", "body": b""})

    return app


def _closing_after(app, last: str):
    """``app``, that goes away right after it sent the message ``last``, as one that restarts."""
    async def closing(scope, receive, send):
        async def cut(message):
            await send(message)
            if json.loads(message.get("text") or "{}").get("type") == last:
                await send({"type": "websocket.close", "code": 1001})
                raise OSError("gone")

        with contextlib.suppress(OSError):
            await app(scope, receive, cut)

    return closing


@pytest.mark.parametrize("trouble", ["hello", "snapshot", 502, 503, 429, 403])
async def test_a_controller_found_while_it_starts_is_not_forgotten(peer, around, gone, trouble):
    """After a power cut it moved, and restarts, is not ready or is full just when it is found."""
    first = _closing_after(peer.app, trouble) if isinstance(trouble, str) else _refusing(trouble, [])
    came = []

    async def app(scope, receive, send):
        if scope["type"] == "websocket":
            came.append(scope)
        await (first if len(came) == 1 else peer.app)(scope, receive, send)

    async with serving(app) as port:
        around.found = [at(port)]
        device = peer.device(gone)
        await device.start_connection()
        await until(lambda: len(came) == 2 and device.link is LinkState.CONNECTED)
        await asyncio.sleep(0.05)
        assert device.link is LinkState.CONNECTED and device.followed == ("127.0.0.1", port)
        assert around.searches == 1


@pytest.fixture
def tried(monkeypatch):
    """The port of every attempt."""
    ports: list[int] = []
    start = aioboneio.Client.start
    monkeypatch.setattr(aioboneio.Client, "start", lambda client: ports.append(client._port) or start(client))
    return ports


async def test_a_controller_announced_before_it_listens_is_not_missed(peer, around, gone, tried):
    """Its application starts, and announces it, well before the server in front of it."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    around.found = [at(port)]
    device = peer.device(gone)
    await device.start_connection()
    # They take turns.
    await until(lambda: tried.count(port) > 2 and gone in tried[tried.index(port):])
    async with serving(peer.app, _bound(port)):
        await until(lambda: device.link is LinkState.CONNECTED)
        assert device.followed == ("127.0.0.1", port) and around.searches == 1


async def test_silent_addresses_hold_the_configured_one_back_by_one_time_out_at_most(
        peer, around, tried, monkeypatch):
    opened = aioboneio_client.Connection.open
    monkeypatch.setattr(aioboneio_client.Connection, "open", lambda *args: opened(*args, timeout=0.1))
    configured = socket.socket()
    configured.bind(("127.0.0.1", 0))
    home, held = configured.getsockname()[1], []          # a connection let go of is closed
    async with contextlib.AsyncExitStack() as stack:
        for _ in range(boneio_api.MAX_FOUND + 3):
            silent = await asyncio.start_server(lambda *streams: held.append(streams), "127.0.0.1", 0)
            stack.callback(silent.close)
            around.found.append(at(silent.sockets[0].getsockname()[1]))
        device = peer.device(home)
        await device.start_connection()
        await until(lambda: len(tried) == 24, 10)
        others = set(tried) - {home}
        assert len(others) == boneio_api.MAX_FOUND and all(tried.count(port) > 1 for port in others)
        rotation = tried[tried.index(home, 3):]           # after the first pass over what was found
        assert all(home in pair for pair in zip(rotation, rotation[1:], strict=False))
        async with serving(peer.app, configured):
            await until(lambda: device.link is LinkState.CONNECTED)
            assert device.followed is None and around.searches == 1
        for _, writer in held:
            writer.close()


async def test_a_search_replaces_the_addresses_that_did_not_answer(peer, around, gone, tried, monkeypatch):
    with socket.socket() as one, socket.socket() as other:
        for sock in (one, other):
            sock.bind(("127.0.0.1", 0))
        first, second = one.getsockname()[1], other.getsockname()[1]
        around.found = [at(first)]
        await peer.device(gone).start_connection()
        await until(lambda: tried.count(first) == 2)
        around.found = [at(second)]
        monkeypatch.setattr(boneio_api, "SEARCH_SECONDS", 0.0)
        await until(lambda: second in tried)
        before = tried.count(first)
        await until(lambda: tried.count(second) == 4)
        assert tried.count(first) == before


@pytest.mark.parametrize("status", [503, 429])
async def test_a_full_or_busy_neighbour_is_not_asked_at_another_address(peer, around, status):
    asked, elsewhere = [], []
    async with serving(_refusing(status, asked)) as port, serving(_refusing(status, elsewhere)) as other:
        around.found = [at(other)]
        await peer.device(port).start_connection()
        await until(lambda: len(asked) == 6)
        assert around.searches == 0 and elsewhere == []


async def test_a_found_neighbour_that_says_to_wait_is_not_asked_at_the_next_address(peer, around, gone):
    asked, elsewhere = [], []
    async with (serving(_refusing(429, asked, ((b"retry-after", b"30"),))) as busy,
                serving(_refusing(429, elsewhere)) as other):
        around.found = [at(busy), at(other)]
        await peer.device(gone).start_connection()
        await until(lambda: asked)
        await asyncio.sleep(0.2)
        assert len(asked) == 1 and elsewhere == [] and around.searches == 1


async def test_a_followed_address_that_fails_gives_the_configured_one_its_turn_and_gets_its_own(peer, around, monkeypatch):
    configured = socket.socket()
    configured.bind(("127.0.0.1", 0))
    device = peer.device(configured.getsockname()[1])
    first = serving(peer.app)
    port = await first.__aenter__()
    around.found = [at(port)]
    await device.start_connection()
    await until(lambda: device.link is LinkState.CONNECTED)
    await _shut_down(peer, first, device)
    await until(lambda: device._at[1] != port)
    assert around.searches == 1
    # It restarted there: found again without a search.
    second = serving(peer.app, _bound(port))
    await second.__aenter__()
    await until(lambda: device.link is LinkState.CONNECTED)
    assert device._at[1] == port and around.searches == 1
    await _shut_down(peer, second, device)
    # Or it is back where the configuration has it.
    async with serving(peer.app, configured) as home:
        await until(lambda: device.link is LinkState.CONNECTED)
        assert device._at[1] == home and around.searches == 1


@contextlib.asynccontextmanager
async def _impostor(tmp_path, seen):
    """A server with a certificate of another authority, that keeps the headers it gets."""
    files = tuple(str(path) for path in tls_material.make_leaf(tls_material.make_ca("new")).write(tmp_path, "false"))

    async def app(scope, receive, send):
        if scope["type"] != "lifespan":
            seen.append(scope["headers"])

    async with serving(app, tls=files) as port:
        yield port


@pytest.fixture
def real_tls(peer, around, monkeypatch, tmp_path):
    """The peer's certificate files, checked against the authority the peer is paired with."""
    ca = tls_material.make_ca("its own")
    monkeypatch.setattr(boneio_api, "_tls_context",
                        lambda pem: aioboneio.pinned_context(aioboneio.authority(pem)))
    peer.pair(ca=ca.cert.decode())
    return tuple(str(path) for path in tls_material.make_leaf(ca).write(tmp_path, "true"))


async def test_an_impostor_gets_no_key_and_hides_neither_address(peer, around, real_tls, gone, tmp_path):
    seen = []
    async with _impostor(tmp_path, seen) as false_port, serving(peer.app, tls=real_tls) as port:
        around.found = [at(false_port), at(port)]
        device = peer.device(gone)
        await device.start_connection()
        await until(lambda: device.link is LinkState.CONNECTED)
        assert device._at[1] == port and around.searches == 1 and seen == []


async def test_an_impostor_is_tried_once_a_search(peer, around, real_tls, gone, tried, tmp_path, monkeypatch):
    # All waits are alike: that after a certificate that does not check is no reason.
    monkeypatch.setattr(aioboneio_client, "BACKOFF_SECONDS", (0.02,))
    async with _impostor(tmp_path, []) as false_port:
        around.found = [at(false_port)]
        await peer.device(gone).start_connection()
        await until(lambda: len(tried) == 10)
        assert tried.count(false_port) == 1 and around.searches == 1


async def test_another_device_at_the_old_address_does_not_hold_the_followed_one_back(
        peer, around, real_tls, tmp_path, monkeypatch):
    async with _impostor(tmp_path, []) as old:
        server = serving(peer.app, tls=real_tls)
        port = await server.__aenter__()
        around.found = [at(port)]
        device = peer.device(old)
        await device.start_connection()
        await until(lambda: device.link is LinkState.CONNECTED)
        # The longest wait, that after a certificate that does not check, outlasts the test.
        monkeypatch.setattr(aioboneio_client, "BACKOFF_SECONDS", (0.02,) * 200 + (30,))
        await _shut_down(peer, server, device)
        await until(lambda: device.link is LinkState.CERTIFICATE_CHANGED)
        async with serving(peer.app, _bound(port), tls=real_tls):
            await until(lambda: device.link is LinkState.CONNECTED)
            assert device.followed == ("127.0.0.1", port)


async def test_after_an_impostor_the_configured_address_and_later_searches_go_on(
        peer, around, real_tls, tmp_path, monkeypatch):
    monkeypatch.setattr(boneio_api, "SEARCH_SECONDS", 0.3)
    # A certificate that does not check is waited after the longest: not before another address has its turn.
    monkeypatch.setattr(aioboneio_client, "BACKOFF_SECONDS", (0.02,) * 200 + (30,))
    seen, configured = [], socket.socket()
    configured.bind(("127.0.0.1", 0))
    async with _impostor(tmp_path, seen) as false_port:
        around.found = [at(false_port)]
        device = peer.device(configured.getsockname()[1])
        await device.start_connection()
        await until(lambda: device.link is LinkState.CERTIFICATE_CHANGED)
        await until(lambda: around.searches == 3)
        assert device.link is LinkState.CERTIFICATE_CHANGED      # silence at the other address tells less
        assert not device._task.done()
        around.found = []
        await until(lambda: device.link is LinkState.OFFLINE)    # and no longer than it is there
        around.found = [at(false_port)]
        async with serving(peer.app, configured, tls=real_tls) as port:
            await until(lambda: device.link is LinkState.CONNECTED)
            assert device._at[1] == port
        assert seen == []


async def test_another_controller_at_a_found_address_is_passed_over(peer, around, gone, monkeypatch, caplog, tmp_path):
    """With the same authority and keys, as one set up from a copy of the other's card."""
    monkeypatch.setattr(boneio_api, "SEARCH_SECONDS", 0.3)
    peer.pair(ca="its authority", days=5)                 # its key is due for renewal
    renewed = []
    real = peer.store.set_key
    monkeypatch.setattr(peer.store, "set_key", lambda *args: renewed.append(device.link) or real(*args))
    script, other_helper, composite = load_test_server(), make_helper("blk_other"), CompositeMessageBus()
    other = NativeApiBus(other_helper)
    composite.add_bus(other)
    script.FakeController(other_helper, composite, tmp_path / "other").announce()
    for topic, payload in script.initial_states(other_helper):
        composite.send_message(topic, payload, retain=True)
    other.mark_ready()

    def socket_of(native):
        async def app(scope, receive, send):
            if scope["type"] == "websocket":
                route._bus = native                       # read before the route's first await
                await route.native_api_socket(WebSocket(scope, receive, send))

        return app

    async with serving(socket_of(other)) as wrong, serving(socket_of(peer.bus.native)) as port:
        around.found = [at(wrong)]
        device = peer.device(gone)
        states, on_state = recorder()
        device.register_output_callback("out3", on_state)
        await device.start_connection()
        await until(lambda: around.searches == 3)
        assert device.link is LinkState.OFFLINE and states == [] and device.outputs == [] and renewed == []
        assert _lines(caplog, "is another controller")
        around.found = [at(wrong), at(port)]
        await until(lambda: renewed and device.link is LinkState.CONNECTED)
        assert states == [(True, 128)] and len(device.outputs) > 1
        assert boneio_api._restarts[boneio_api.serial_key(SERIAL)] == 0


async def test_a_key_refused_at_a_found_address_does_not_end_the_attempts(peer, around, monkeypatch):
    configured = socket.socket()
    configured.bind(("127.0.0.1", 0))
    async with serving(_refusing(401, [])) as port:
        around.found = [at(port)]
        device = peer.device(configured.getsockname()[1])
        await device.start_connection()
        await until(lambda: device.link is LinkState.PAIR_AGAIN)
        await asyncio.sleep(0.2)
        assert device.link is LinkState.PAIR_AGAIN and not device._task.done()
        async with serving(peer.app, configured):
            await until(lambda: device.link is LinkState.CONNECTED)
            assert await device.control_output("out1", "ON")


async def test_a_key_revoked_on_a_followed_connection_ends_the_attempts(peer, around, gone):
    async with serving(peer.app) as port:
        around.found = [at(port)]
        device = peer.device(gone)
        await device.start_connection()
        await until(lambda: device.link is LinkState.CONNECTED)
        peer.native.keys.revoke(peer.key.id)
        await until(device._task.done)
        assert device.link is LinkState.PAIR_AGAIN


async def test_a_key_revoked_while_a_followed_controller_was_away_ends_the_attempts(peer, around, gone, monkeypatch):
    seen = await _attempts(monkeypatch)
    device, server = peer.device(gone), serving(peer.app)
    port = await server.__aenter__()
    around.found = [at(port)]
    await device.start_connection()
    await until(lambda: device.link is LinkState.CONNECTED)
    await _shut_down(peer, server, device)
    peer.native.keys.revoke(peer.key.id)
    async with serving(peer.app, _bound(port)):
        await until(device._task.done)
        assert device.link is LinkState.PAIR_AGAIN and len(seen) == 2


async def test_a_controller_trusted_by_its_host_name_is_not_looked_for(peer, around, gone):
    peer.pair(ca=None)
    device = peer.device(gone)
    await device.start_connection()
    await until(lambda: device.link is LinkState.OFFLINE)
    await asyncio.sleep(0.3)
    assert around.searches == 0


async def test_disconnecting_ends_a_search(peer, gone, monkeypatch, tmp_path):
    """With the real search and a program that hangs."""
    peer.pair(ca="its authority")
    program = tmp_path / "bin" / "avahi-browse"
    program.parent.mkdir()
    program.write_text(f"#!/bin/sh\necho $$ > {tmp_path}/pid\nexec sleep 30\n")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(program.parent), prepend=":")
    before = _others()
    device = peer.device(gone)
    await device.start_connection()
    pid = tmp_path / "pid"
    await until(lambda: pid.exists() and pid.read_text())
    assert await device.control_output("out1", "ON") is False
    async with asyncio.timeout(1):
        await device.disconnect()
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)
    assert not [task for task in _others() - before if "boneio" in repr(task)]


# ── the whole ────────────────────────────────────────────────────────────


async def test_two_controllers_drive_each_other(native_client, quick, tmp_path):  # noqa: F811
    """Two buses behind the real socket route, each controller a client of the other, with real remote outputs."""
    script = load_test_server()
    secret = native_client.secrets[KeyScope.CONTROLLER]
    now = datetime.now(UTC)
    key = aioboneio.Key(id="k", secret=secret, created_at=now, expires_at=now + timedelta(days=365)).to_dict()

    def controller(serial):
        controller_helper = make_helper(serial)
        composite, native = CompositeMessageBus(), NativeApiBus(controller_helper)
        composite.add_bus(LocalMessageBus())
        composite.add_bus(native)
        fake = script.FakeController(controller_helper, composite, tmp_path / serial)
        composite.set_manager(fake)
        fake.announce()
        published = []
        send = composite.send_message
        composite.send_message = lambda topic, payload, **kw: (published.append((topic, payload)),
                                                               send(topic, payload, **kw))[1]
        for topic, payload in script.initial_states(controller_helper):
            send(topic, payload, retain=True)
        native.mark_ready()

        async def app(scope, receive, send):
            if scope["type"] == "websocket":
                route._bus = native                       # read before the route's first await
                await route.native_api_socket(WebSocket(scope, receive, send))

        return SimpleNamespace(serial=serial, app=app, published=published, topic=f"boneio/{serial}/output/out1")

    a, b = controller("blk_a"), controller("blk_b")
    async with serving(a.app) as a.port, serving(b.app) as b.port:
        for here, there in ((a, b), (b, a)):
            store = ControllerStore(tmp_path / f"{here.serial}.json")
            store.put(PairedController(there.serial, "pinned", None, key, {}))
            here.device = BoneioApiDevice(there.serial, there.serial, "127.0.0.1", there.port, there.serial, store)
            here.events = MagicMock()
            here.remote = RemoteOutputBase(id="mirror", name="Mirror", device_id=there.serial, output_id="out1",
                                           remote_source="boneio_api", event_bus=here.events)
            _bind(here.remote, here.device)
            await here.device.start_connection()
        try:
            await until(lambda: a.remote.available and b.remote.available)
            for here, there in ((a, b), (b, a)):
                for side in (a, b):
                    side.published.clear()
                    side.events.reset_mock()
                await here.remote.async_toggle()
                await until(lambda there=there: there.published)
                await asyncio.sleep(0.1)
                assert there.published == [(there.topic, {"state": "ON"})] and here.published == []
                assert here.remote.state == "ON"
                told = [call.args[0].state.state for call in here.events.trigger_event.call_args_list]
                assert told == ["ON"] and there.events.trigger_event.call_count == 0
        finally:
            await a.device.disconnect()
            await b.device.disconnect()


def test_nothing_loaded_at_start_imports_the_client_library():
    code = ("import sys\nfrom unittest.mock import MagicMock\n"
            "sys.modules['gpiod'] = sys.modules['gpiod.line'] = MagicMock()\n"
            "import boneio.core.manager.manager, boneio.webui.app, boneio.core.remote\n"
            "assert 'aioboneio' not in sys.modules")
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)

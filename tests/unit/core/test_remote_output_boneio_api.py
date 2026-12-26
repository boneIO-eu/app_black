"""Outputs and covers of another boneIO Black, from the configuration to the neighbour's bus and back.

The configuration goes through the real ``RemoteDeviceManager`` and the
manager's own registration, start and reload; the neighbour is the real
application on the loopback (see ``test_boneio_api_device``).
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from boneio.core.manager.manager import Manager
from boneio.core.manager.outputs import OutputManager
from boneio.core.manager.remote import RemoteDeviceManager
from boneio.core.net.mdns import FoundController
from boneio.core.remote import boneio_api
from boneio.core.remote.boneio_api import LinkState
from boneio.integration.interlock import SoftwareInterlockManager
from boneio.models.control import OutputEvent
from boneio.exceptions import ReloadFailed
from boneio.webui.routes import native_api as route
from tests.unit.core.remote.test_boneio_api_device import (  # noqa: F401
    SERIAL,
    P,
    _attempts,
    bus,
    ca_pem,
    clock_told,
    clocks,
    helper,
    native_client,
    peer,
    quick,
    relay,
    serving,
    until,
)
from tests.unit.webui.test_remote_cover_card import CARD, post


def _device(port: int, **more) -> dict:
    return {"id": "cellar", "name": "Cellar", "protocol": "boneio_api",
            "boneio_api": {"host": "127.0.0.1", "port": port, "serial": SERIAL}, **more}


def _entry(entry_id: str, output_id: str, output_type: str = "switch", **more) -> dict:
    return {"id": entry_id, "name": entry_id.title(), "remote_source": "boneio_api", "device_id": "cellar",
            "output_id": output_id, "output_type": output_type, **more}


def _controller(config: dict, store) -> Manager:
    """A manager with what remote outputs and covers need, registered as while it is built: before any device."""
    manager = Manager.__new__(Manager)
    manager._pending_delayed_actions, manager._pending_tilt_restores = {}, {}
    manager.sun = manager.canopen = None
    manager._event_bus, manager._message_bus = MagicMock(), MagicMock()
    manager._topic_prefix = "boneio/blk_here"
    manager._config_helper = MagicMock()
    manager._config_helper.get_config.return_value = config
    outputs = manager.outputs = OutputManager.__new__(OutputManager)
    outputs._manager = manager
    outputs._outputs, outputs._configured_output_groups = {}, {}
    outputs._interlock_manager = SoftwareInterlockManager()
    covers: dict = {}
    manager.covers = SimpleNamespace(_covers=covers, get_cover=covers.get, get_controllable=covers.get,
                                     refresh_cover_groups=lambda: [])
    manager.inputs = MagicMock()
    manager._message_bus.subscribe_and_listen = AsyncMock()
    manager.inputs.register_startup_inputs = AsyncMock()
    manager.inputs._remote_registrar.stop = AsyncMock()
    manager.inputs._remote_registrar.start = AsyncMock()
    manager.remote_devices = RemoteDeviceManager(
        message_bus=manager._message_bus, remote_devices_config=config["remote_devices"], controllers=store)
    manager.register_remote_outputs()
    return manager


async def _start(manager: Manager) -> None:
    """As the runner does after the web server is up."""
    assert manager.remote_devices.startup_imports_backends
    await manager.remote_devices.initialize()
    await manager.register_remote_inputs(early_ids=set(), remaining=False)


@pytest.fixture
async def started(peer):  # noqa: F811
    """``await started(config)`` gives a started controller; its connections end with the test."""
    made = []

    async def start(config: dict) -> Manager:
        manager = _controller(config, peer.store)
        made.append(manager)
        await _start(manager)
        return manager

    yield start
    for manager in made:
        await manager.remote_devices.stop_all_connections()


async def _act(manager: Manager, **action) -> None:
    for definition in manager.parse_actions("in_01", {"single": [action]})["single"]:
        await manager._execute_single_action(definition, 0)


def _events(manager: Manager) -> list:
    sent = [call.args[0] for call in manager._event_bus.trigger_event.call_args_list]
    return [event.state for event in sent if isinstance(event, OutputEvent)]


def _live(manager: Manager) -> bool:
    return manager.remote_devices.get_device("cellar").link is LinkState.CONNECTED


def _break(peer) -> None:  # noqa: F811
    for client in peer.bus.native.clients:
        client.closing = True
        client.wake.set()


async def test_an_output_and_a_cover_from_configuration_to_the_neighbour_and_back(peer, started, monkeypatch):  # noqa: F811
    config = {"remote_outputs": [_entry("lamp", "out1"), _entry("blind", "c2", "cover")]}
    async with serving(peer.app) as port:
        manager = await started(config | {"remote_devices": [_device(port)]})
        lamp, blind = manager.outputs.get_output("lamp"), manager.covers.get_cover("blind")
        # Registered before the device was made, and nothing was commanded.
        await until(lambda: lamp.available and blind.available)
        assert (lamp.state, blind.position, blind.tilt, blind.supports_tilt) == ("OFF", 40, 70, True)

        await _act(manager, action="output", boneio_output="lamp", action_output="TOGGLE")
        await _act(manager, action="cover", boneio_cover="blind", action_cover="SET_POSITION", data={"position": 30})
        assert peer.commands == [("output/out1/set", "ON"), ("cover/c2/pos", "30")]
        await until(lambda: lamp.state == "ON" and blind.position == 30)

        limit = route.MAX_CLIENTS
        monkeypatch.setattr(route, "MAX_CLIENTS", 0)
        _break(peer)
        await until(lambda: not lamp.available and not blind.available)
        assert blind.position == 30
        peer.publish(f"{P}/output/out1", {"state": "OFF"}, retain=True)
        peer.publish(f"{P}/cover/c2/pos", {"position": 55, "tilt": 10}, retain=True)
        monkeypatch.setattr(route, "MAX_CLIENTS", limit)
        await until(lambda: lamp.available and blind.available)
        assert (lamp.state, blind.position, blind.tilt) == ("OFF", 55, 10)
        assert len(peer.commands) == 2


async def test_every_control_of_the_panel_s_card_reaches_the_neighbour(peer, started):  # noqa: F811
    config = {"remote_outputs": [_entry("blind", "c2", "cover"), _entry("roller", "c1", "cover")]}
    async with serving(peer.app) as port:
        manager = await started(config | {"remote_devices": [_device(port)]})
        blind, roller = manager.covers.get_cover("blind"), manager.covers.get_cover("roller")
        await until(lambda: blind.available and roller.available)
        assert (blind.kind, blind.supports_position, roller.kind) == ("venetian", True, "cover")
        for path, body in CARD:
            assert await post(manager, f"/api/covers/blind/{path}", body) == 200
        assert peer.commands == [
            ("cover/c2/set", "OPEN"), ("cover/c2/set", "STOP"), ("cover/c2/set", "CLOSE"), ("cover/c2/pos", "35"),
            ("cover/c2/tilt", "0"), ("cover/c2/tilt", "100"), ("cover/c2/tilt", "60")]
        assert await post(manager, "/api/covers/roller/set_tilt", {"tilt": 0}) == 400


@pytest.mark.parametrize(("action", "data", "sent"), [
    ("OPEN", {}, ("set", "OPEN")), ("STOP", {}, ("set", "STOP")), ("TILT", {"tilt_position": 15}, ("tilt", "15")),
    ("TILT_STEP_OPEN", {"tilt_step": 25}, ("set", "TILT_STEP_OPEN 25")), ("OPEN", {"position": 40}, ("set", "OPEN")),
])
async def test_a_cover_action_reaches_the_neighbour_as_configured(peer, started, action, data, sent):  # noqa: F811
    config = {"remote_outputs": [_entry("blind", "c2", "cover")]}
    async with serving(peer.app) as port:
        manager = await started(config | {"remote_devices": [_device(port)]})
        await until(lambda: _live(manager))
        await _act(manager, action="cover", boneio_cover="blind", action_cover=action, data=data)
        assert peer.commands == [(f"cover/c2/{sent[0]}", sent[1])]


async def test_a_light_action_dims_and_leaves_out_what_a_controller_does_not_have(peer, started):  # noqa: F811
    config = {"remote_outputs": [_entry("strip", "out3", "light")]}
    async with serving(peer.app) as port:
        manager = await started(config | {"remote_devices": [_device(port)]})
        strip = manager.outputs.get_output("strip")
        await until(lambda: strip.available)
        for action in ({"action_output": "ON", "brightness": 51, "transition": 2, "effect": "Rainbow"},
                       {"action_output": "BRIGHTNESS_UP", "brightness_step": 20},
                       {"action_output": "CYCLE_COLOR", "colors": [[255, 0, 0]]}):
            await _act(manager, action="output", boneio_output="strip", **action)
        assert peer.commands == [("output/out3/set_brightness", str(51 * 257)),
                                 ("output/out3/set_brightness", str(102 * 257)), ("output/out3/set", "ON")]
        await until(lambda: strip._brightness == 102)


async def test_an_output_turned_off_by_its_policy_is_turned_off_there_once_it_is_back(peer, started):  # noqa: F811
    peer.publish(f"{P}/output/out1", {"state": "ON"}, retain=True)
    peer.fake._outputs["out1"]["state"] = "ON"
    config = {"remote_outputs": [_entry("lamp", "out1", on_disconnect="turn_off")]}
    async with serving(peer.app) as port:
        manager = await started(config | {"remote_devices": [_device(port)]})
        lamp = manager.outputs.get_output("lamp")
        await until(lambda: lamp.state == "ON" and lamp.available)
        manager._event_bus.reset_mock()
        _break(peer)
        await until(lambda: peer.commands)
        await asyncio.sleep(0.05)
        assert peer.commands == [("output/out1/set", "OFF")]
        assert lamp.state == "OFF" and _events(manager)[0].state == "OFF"


# ── what is owed to an output that could not be reached ──────────────────


@pytest.fixture
async def deaf(peer, monkeypatch):  # noqa: F811
    """The neighbour takes commands and neither answers nor obeys, until ``deaf.over()``; ``deaf.asked`` is what came."""
    monkeypatch.setattr(boneio_api, "COMMAND_TIMEOUT", 0.05)
    release, asked = asyncio.Event(), []

    async def receive(topic, payload):
        asked.append((topic.removeprefix(f"{P}/cmd/output/").removesuffix("/set"), payload.upper()))
        await release.wait()

    def over():
        release.set()

    yield SimpleNamespace(receive=receive, asked=asked, over=over)
    release.set()


async def _one_lamp(peer, started, port, state, **entry):  # noqa: F811
    peer.fake._outputs["out1"]["state"] = state
    peer.publish(f"{P}/output/out1", {"state": state}, retain=True)
    manager = await started({"remote_devices": [_device(port)], "remote_outputs": [_entry("lamp", "out1", **entry)]})
    lamp = manager.outputs.get_output("lamp")
    await until(lambda: lamp.available and lamp.state == state)
    await clock_told(peer)
    return manager, lamp


async def _comes_back(peer, manager, how, port, monkeypatch):  # noqa: F811
    device, lamp = manager.remote_devices.get_device("cellar"), manager.outputs.get_output("lamp")
    if how == "the next message":
        peer.publish(f"{P}/output/out2", {"state": "OFF"}, retain=True)
        await asyncio.sleep(0.05)
        return
    seen = await _attempts(monkeypatch)
    if how == "a planned reconnect":
        device._client.set_address("127.0.0.1", port)
    else:
        _break(peer)
    await until(lambda: seen and _live(manager) and lamp.available)
    await asyncio.sleep(0.05)


@pytest.mark.parametrize("how", ["the next message", "a planned reconnect", "a loss"])
@pytest.mark.parametrize("failed", ["unanswered", "not sent"])
async def test_an_off_that_failed_for_a_lamp_that_was_off_is_not_owed(
        peer, started, deaf, monkeypatch, failed, how):  # noqa: F811
    async with serving(peer.app) as port:
        manager, lamp = await _one_lamp(peer, started, port, "OFF")
        peer.bus.manager.receive_message = deaf.receive
        if failed == "not sent":
            assert not await manager.remote_devices.control_output("cellar", "out4", "OFF")
        await lamp.async_turn_off()
        deaf.over()
        peer.publish(f"{P}/output/out1", {"state": "ON"}, retain=True)      # by hand, over there
        await until(lambda: lamp.state == "ON")
        await _comes_back(peer, manager, how, port, monkeypatch)
        assert [who for who, _ in deaf.asked] == (["out1"] if failed == "unanswered" else ["out4"])
        assert lamp.state == "ON"


async def test_a_lamp_turned_on_while_an_off_waits_for_its_answer_is_owed_none(
        peer, started, deaf, monkeypatch):  # noqa: F811
    async with serving(peer.app) as port:
        manager, lamp = await _one_lamp(peer, started, port, "OFF")
        peer.bus.manager.receive_message = deaf.receive
        off = asyncio.create_task(lamp.async_turn_off())
        await until(lambda: deaf.asked)
        peer.publish(f"{P}/output/out1", {"state": "ON"}, retain=True)
        await off
        assert lamp.state == "ON"
        deaf.over()
        await _comes_back(peer, manager, "a loss", port, monkeypatch)
        assert deaf.asked == [("out1", "OFF")] and lamp.state == "ON"


@pytest.mark.parametrize("reload", [False, True])
@pytest.mark.parametrize("asked", [("off",), ("on", "off")])
async def test_an_off_asked_while_the_neighbour_is_away_is_not_owed_to_a_lamp_that_was_off(
        peer, started, monkeypatch, asked, reload):  # noqa: F811
    """An ON that never went out does not make it a lamp that may be on."""
    async with serving(peer.app) as port:
        manager, lamp = await _one_lamp(peer, started, port, "OFF")
        limit = route.MAX_CLIENTS
        monkeypatch.setattr(route, "MAX_CLIENTS", 0)
        _break(peer)
        await until(lambda: not lamp.available)
        if reload:
            await manager._reload_remote_outputs()
            lamp = manager.outputs.get_output("lamp")
        for what in asked:
            await getattr(lamp, f"async_turn_{what}")()
        peer.publish(f"{P}/output/out1", {"state": "ON"}, retain=True)
        monkeypatch.setattr(route, "MAX_CLIENTS", limit)
        await until(lambda: lamp.available)
        await asyncio.sleep(0.05)
        assert peer.commands == [] and lamp.state == "ON"


@pytest.mark.parametrize("how", ["the next message", "a planned reconnect", "a loss"])
async def test_an_off_after_an_on_that_may_still_be_carried_out_is_owed(
        peer, started, deaf, monkeypatch, how):  # noqa: F811
    async with serving(peer.app) as port:
        manager, lamp = await _one_lamp(peer, started, port, "OFF")
        peer.bus.manager.receive_message = deaf.receive
        assert await lamp.async_turn_on() is False                          # sent, and not answered
        await lamp.async_turn_off()                                         # not sent
        deaf.over()
        peer.publish(f"{P}/output/out1", {"state": "ON"}, retain=True)      # the late one
        await _comes_back(peer, manager, how, port, monkeypatch)
        await until(lambda: lamp.state == "OFF")
        assert deaf.asked == [("out1", "ON"), ("out1", "OFF")]


async def test_an_off_after_an_on_that_was_taken_and_not_reported_yet_is_owed(
        peer, started, deaf, monkeypatch):  # noqa: F811
    async with serving(peer.app) as port:
        manager, lamp = await _one_lamp(peer, started, port, "OFF")
        peer.bus.manager.receive_message = AsyncMock()                      # answered, nothing published
        assert await lamp.async_turn_on() is True
        peer.bus.manager.receive_message = deaf.receive
        await lamp.async_turn_off()
        deaf.over()
        peer.publish(f"{P}/output/out1", {"state": "ON"}, retain=True)
        await _comes_back(peer, manager, "a planned reconnect", port, monkeypatch)
        await until(lambda: lamp.state == "OFF")
        assert deaf.asked == [("out1", "OFF")] * 2


async def test_an_on_that_a_new_connection_shows_was_not_carried_out_is_forgotten(
        peer, started, deaf, monkeypatch):  # noqa: F811
    async with serving(peer.app) as port:
        manager, lamp = await _one_lamp(peer, started, port, "OFF")
        peer.bus.manager.receive_message = deaf.receive
        assert await lamp.async_turn_on() is False
        await _comes_back(peer, manager, "a loss", port, monkeypatch)
        limit = route.MAX_CLIENTS
        monkeypatch.setattr(route, "MAX_CLIENTS", 0)
        _break(peer)
        await until(lambda: not lamp.available)
        await lamp.async_turn_off()
        peer.publish(f"{P}/output/out1", {"state": "ON"}, retain=True)
        monkeypatch.setattr(route, "MAX_CLIENTS", limit)
        await until(lambda: lamp.available)
        await asyncio.sleep(0.05)
        assert deaf.asked == [("out1", "ON")] and lamp.state == "ON"


async def test_an_on_long_carried_out_or_refused_does_not_make_an_off_owed(peer, started, deaf, monkeypatch):  # noqa: F811
    async with serving(peer.app) as port:
        manager, lamp = await _one_lamp(peer, started, port, "OFF")
        peer.bus.manager.receive_message = deaf.receive
        assert await lamp.async_turn_on() is False
        deaf.over()
        peer.publish(f"{P}/output/out2", {"state": "OFF"}, retain=True)
        await asyncio.sleep(0.05)
        # Commands are carried out in order: with this one answered the ON is done with.
        assert await manager.remote_devices.control_output("cellar", "out4", "OFF")
        limit = route.MAX_CLIENTS
        monkeypatch.setattr(route, "MAX_CLIENTS", 0)
        _break(peer)
        await until(lambda: not lamp.available)
        await lamp.async_turn_off()
        peer.publish(f"{P}/output/out1", {"state": "ON"}, retain=True)
        monkeypatch.setattr(route, "MAX_CLIENTS", limit)
        await until(lambda: lamp.available)
        await asyncio.sleep(0.05)
        assert deaf.asked == [("out1", "ON"), ("out4", "OFF")] and lamp.state == "ON"


# ── a reload of the configuration meanwhile ──────────────────────────────


RELOADS = ["_reload_remote_outputs", "_reload_remote_devices"]


@pytest.fixture
def gate(peer):  # noqa: F811
    """The neighbour's application; with ``gate.open`` cleared a new connection waits."""
    is_open = asyncio.Event()
    is_open.set()

    async def app(scope, receive, send):
        if scope["type"] == "websocket":
            await is_open.wait()
        await peer.app(scope, receive, send)

    yield SimpleNamespace(app=app, open=is_open)
    is_open.set()


async def _reconnecting(manager, gate, port):
    """The neighbour's device in a reconnect on purpose that waits for ``gate.open``."""
    device = manager.remote_devices.get_device("cellar")
    gate.open.clear()
    device._client.set_address("127.0.0.1", port)
    await until(lambda: device.link is LinkState.CONNECTING)
    return device


@pytest.mark.parametrize("reload", RELOADS)
async def test_a_reload_in_a_reconnect_on_purpose_tells_no_loss(peer, started, gate, reload):  # noqa: F811
    async with serving(gate.app) as port:
        manager, before = await _one_lamp(peer, started, port, "ON", on_disconnect="turn_off")
        config = manager._config_helper.get_config.return_value
        device = await _reconnecting(manager, gate, port)
        config["remote_outputs"].append(_entry("new", "out2", on_disconnect="turn_off"))
        manager._event_bus.reset_mock()
        for _ in range(2):
            await getattr(manager, reload)()
        lamp, new = manager.outputs.get_output("lamp"), manager.outputs.get_output("new")
        assert lamp is not before and lamp.state == "ON" and not new.available
        links = []
        device.register_input_callback("in2", lambda *_: None, lambda *_: None, links.append)
        assert links == [False]
        gate.open.set()
        await until(lambda: _live(manager) and lamp.available and new.available)
        await asyncio.sleep(0.05)
        assert manager.remote_devices.get_device("cellar") is device and links == [False, True]
        assert lamp.state == "ON" and peer.commands == []
        assert [event for event in _events(manager) if event.id == "lamp"] == []


@pytest.mark.parametrize("reload", RELOADS)
async def test_a_neighbour_that_stays_away_after_such_a_reload_is_a_loss(
        peer, started, gate, monkeypatch, reload):  # noqa: F811
    monkeypatch.setattr(boneio_api, "RECONNECT_SECONDS", 0.3)
    async with serving(gate.app) as port:
        manager, _ = await _one_lamp(peer, started, port, "ON", on_disconnect="turn_off")
        await _reconnecting(manager, gate, port)
        manager._event_bus.reset_mock()
        await getattr(manager, reload)()
        lamp = manager.outputs.get_output("lamp")
        assert lamp.state == "ON"
        await until(lambda: lamp.state == "OFF")
        assert [event.state for event in _events(manager)] == ["OFF"] and not lamp.available
        gate.open.set()
        await until(lambda: peer.commands and lamp.available)
        await asyncio.sleep(0.05)
        assert peer.commands == [("output/out1/set", "OFF")]


async def test_a_reload_keeps_a_followed_neighbour_unless_its_address_was_changed(
        peer, started, monkeypatch):  # noqa: F811
    monkeypatch.setattr(boneio_api, "browse", AsyncMock(side_effect=lambda: [
        FoundController(SERIAL, "Cellar", "127.0.0.1", port, "32x10a", api=True, https=True)]))
    peer.pair(ca="its authority")
    async with serving(peer.app) as port, serving(peer.app) as new:
        manager, _ = await _one_lamp(peer, started, 1, "ON", on_disconnect="turn_off")
        device, clients = manager.remote_devices.get_device("cellar"), set(peer.bus.native.clients)
        assert device._at == ("127.0.0.1", port)
        await manager._reload_remote_devices()
        await asyncio.sleep(0.05)
        assert manager.remote_devices.get_device("cellar") is device and peer.bus.native.clients == clients
        assert manager.outputs.get_output("lamp").state == "ON" and peer.commands == []
        # What a person writes wins.
        manager._config_helper.get_config.return_value["remote_devices"] = [_device(new)]
        await manager._reload_remote_devices()
        await until(lambda: _live(manager))
        assert manager.remote_devices.get_device("cellar")._at == ("127.0.0.1", new)


async def test_a_reload_replaces_a_device_still_making_its_first_connection(peer, started, gate):  # noqa: F811
    """It may have been paired again since it read its key."""
    async with serving(gate.app) as port:
        gate.open.clear()
        manager = await started({"remote_devices": [_device(port)], "remote_outputs": []})
        device = manager.remote_devices.get_device("cellar")
        assert device.link is LinkState.CONNECTING
        await manager._reload_remote_devices()
        assert manager.remote_devices.get_device("cellar") is not device and device._task.done()
        gate.open.set()
        await until(lambda: _live(manager))


@pytest.mark.parametrize("reload", RELOADS)
@pytest.mark.parametrize("when", ["while the OFF waits", "after it failed"])
async def test_an_off_that_fails_is_owed_by_the_output_a_reload_put_there(
        peer, started, deaf, monkeypatch, when, reload):  # noqa: F811
    async with serving(peer.app) as port:
        manager, before = await _one_lamp(peer, started, port, "ON")
        peer.bus.manager.receive_message = deaf.receive
        off = asyncio.create_task(before.async_turn_off())
        await until(lambda: deaf.asked)
        if when == "after it failed":
            await off
        for _ in range(2):
            await getattr(manager, reload)()
        lamp = manager.outputs.get_output("lamp")
        assert lamp is not before and lamp.state == "ON"
        await off
        deaf.over()
        await _comes_back(peer, manager, "a planned reconnect", port, monkeypatch)
        await until(lambda: lamp.state == "OFF")
        await asyncio.sleep(0.05)
        assert deaf.asked == [("out1", "OFF")] * 2


async def test_an_entry_moved_to_another_output_owes_nothing_of_the_last(peer, started, deaf):  # noqa: F811
    async with serving(peer.app) as port:
        manager, before = await _one_lamp(peer, started, port, "ON")
        peer.bus.manager.receive_message = deaf.receive
        off = asyncio.create_task(before.async_turn_off())
        await until(lambda: deaf.asked)
        manager._config_helper.get_config.return_value["remote_outputs"][0]["output_id"] = "out2"
        await manager._reload_remote_outputs()
        await off
        assert before._forced_off and not manager.outputs.get_output("lamp")._forced_off


# ── an impulse whose ON is answered late ────────────────────────────────


@pytest.fixture
def slow(peer, monkeypatch):  # noqa: F811
    """The neighbour carries out the first command only 0.2 s after it came, long past the time for an answer."""
    monkeypatch.setattr(boneio_api, "COMMAND_TIMEOUT", 0.05)
    obey, waits = peer.bus.manager.receive_message, [0.2]

    async def receive(topic, payload):
        if waits:
            await asyncio.sleep(waits.pop())
        await obey(topic, payload)

    peer.bus.manager.receive_message = receive


IMPULSE = [("output/out1/set", "ON"), ("output/out1/set", "OFF")]


@pytest.mark.parametrize("entry", [
    {"momentary_turn_on": "100ms"},                                         # over before the relay is on
    {"momentary_turn_on": "400ms"},
    {"adjustable_duration": True, "duration_default": 1, "duration_min": 1},
])
async def test_an_impulse_answered_late_ends(peer, started, slow, entry):  # noqa: F811
    async with serving(peer.app) as port:
        _, gate = await _one_lamp(peer, started, port, "OFF", **entry)
        assert await gate.async_turn_on() is False
        await until(lambda: len(peer.commands) == 2 and gate.state == "OFF")
        await asyncio.sleep(0.1)
        assert peer.commands == IMPULSE and not gate._forced_off


@pytest.mark.parametrize("reported", [True, False])
async def test_an_impulse_ends_after_the_return_when_the_link_is_lost_in_it(
        peer, started, slow, monkeypatch, reported):  # noqa: F811
    async with serving(peer.app) as port:
        _, gate = await _one_lamp(peer, started, port, "OFF", momentary_turn_on="400ms")
        assert await gate.async_turn_on() is False
        if reported:
            await until(lambda: gate.state == "ON")
        limit = route.MAX_CLIENTS
        monkeypatch.setattr(route, "MAX_CLIENTS", 0)
        _break(peer)
        await until(lambda: not gate.available)
        await until(lambda: gate._momentary_action is None)
        await asyncio.sleep(0.05)
        assert peer.commands == IMPULSE[:1]
        monkeypatch.setattr(route, "MAX_CLIENTS", limit)
        await until(lambda: len(peer.commands) == 2 and gate.state == "OFF")
        await asyncio.sleep(0.1)
        assert peer.commands == IMPULSE


@pytest.mark.parametrize("why", ["away", "silent"])
async def test_an_impulse_that_did_not_go_out_arms_nothing(peer, started, deaf, monkeypatch, why):  # noqa: F811
    async with serving(peer.app) as port:
        manager, gate = await _one_lamp(peer, started, port, "OFF", momentary_turn_on="100ms")
        if why == "away":
            monkeypatch.setattr(route, "MAX_CLIENTS", 0)
            _break(peer)
            await until(lambda: not gate.available)
        else:
            peer.bus.manager.receive_message = deaf.receive
            assert not await manager.remote_devices.control_output("cellar", "out4", "OFF")
        assert await gate.async_turn_on() is False
        assert gate._momentary_action is None and gate._momentary_due is None


async def test_an_unanswered_on_keeps_the_automatic_turn_on(peer, started, deaf):  # noqa: F811
    """The OFF before it armed that; the output has no end of an ON to put in its place."""
    async with serving(peer.app) as port:
        _, gate = await _one_lamp(peer, started, port, "ON", momentary_turn_off="300ms")
        await gate.async_turn_off()
        armed = gate._momentary_due
        assert armed is not None and armed[0] == "OFF"
        obey, peer.bus.manager.receive_message = peer.bus.manager.receive_message, deaf.receive
        assert await gate.async_turn_on() is False
        assert gate._momentary_due == armed
        peer.bus.manager.receive_message = obey


async def test_an_impulse_a_stalled_link_kept_too_long_is_not_given(
        peer, started, clocks, monkeypatch):  # noqa: F811
    """The gate opens for nobody; the OFF that ends the impulse is carried out all the same."""
    monkeypatch.setattr(boneio_api, "COMMAND_TIMEOUT", 0.05)
    async with serving(peer.app) as port, relay(port) as link:
        _, gate = await _one_lamp(peer, started, link.port, "OFF", momentary_turn_on="100ms")
        link.flowing.clear()
        assert await gate.async_turn_on() is False
        assert gate._momentary_action is not None         # it may still be carried out
        await until(lambda: gate._momentary_action is None)
        await asyncio.sleep(0.02)
        assert gate._forced_off
        clocks.go_on(5)
        link.flowing.set()
        peer.publish(f"{P}/output/out2", {"state": "OFF"}, retain=True)
        await until(lambda: peer.commands and not gate._forced_off)
        await asyncio.sleep(0.05)
        assert peer.commands == [("output/out1/set", "OFF")] and gate.state == "OFF"


async def test_an_on_refused_as_late_while_it_was_waited_for_was_not_carried_out(peer, started, clocks):  # noqa: F811
    async with serving(peer.app) as port:
        manager, gate = await _one_lamp(peer, started, port, "OFF", momentary_turn_on="100ms")
        clocks.there += 10_000                            # later there than is known here
        assert await gate.async_turn_on() is False
        assert peer.commands == [] and gate._momentary_action is None
        assert not manager.remote_devices.get_device("cellar").may_still_turn_on("out1") and not gate._may_be_on()


# ── a stop is no loss ────────────────────────────────────────────────────


async def test_stopping_this_controller_tells_outputs_nothing(peer, started):  # noqa: F811
    """The neighbour's lamp stays lit, so no OFF is published for it, retained, by the policy for a loss."""
    async with serving(peer.app) as port:
        manager, lamp = await _one_lamp(peer, started, port, "ON", on_disconnect="turn_off")
        links = []
        manager.remote_devices.get_device("cellar").register_input_callback(
            "in2", lambda *_: None, lambda *_: None, links.append)
        manager._event_bus.reset_mock()
        manager._message_bus.reset_mock()
        await manager.remote_devices.stop_all_connections()
        assert manager._event_bus.mock_calls == [] and manager._message_bus.mock_calls == []
        # An input is told, or a hold detected here would go on; that publishes nothing.
        assert lamp.state == "ON" and links == [True, False]
        await until(lambda: not peer.bus.native.clients)


async def test_replacing_the_device_on_a_reload_tells_no_loss(peer, started):  # noqa: F811
    async with serving(peer.app) as port:
        config = {"remote_devices": [_device(port)],
                  "remote_outputs": [_entry("lamp", "out1", on_disconnect="turn_off")]}
        peer.publish(f"{P}/output/out1", {"state": "ON"}, retain=True)
        manager = await started(config)
        await until(lambda: manager.outputs.get_output("lamp").available)
        manager._event_bus.reset_mock()
        peer.store.put(_paired_as(peer, SERIAL.upper()))
        config["remote_devices"] = [_device(port) | {
            "boneio_api": {"host": "127.0.0.1", "port": port, "serial": SERIAL.upper()}}]
        await manager._reload_remote_devices()
        await until(lambda: manager.outputs.get_output("lamp").available)
        assert _events(manager) == [] and peer.commands == []


async def test_a_link_lost_while_a_reload_closes_the_others_is_a_loss(peer, started, monkeypatch):  # noqa: F811
    """The outputs are not registered then; the policy for a loss applies all the same."""
    async with serving(peer.app) as port:
        manager, _ = await _one_lamp(peer, started, port, "ON", on_disconnect="turn_off")
        device, limit = manager.remote_devices.get_device("cellar"), route.MAX_CLIENTS

        async def closing_another():
            monkeypatch.setattr(route, "MAX_CLIENTS", 0)
            _break(peer)
            await until(lambda: device.link is not LinkState.CONNECTED)

        monkeypatch.setattr(manager.remote_devices, "_stop_connections", closing_another)
        manager._event_bus.reset_mock()
        await manager._reload_remote_devices()
        lamp = manager.outputs.get_output("lamp")
        assert manager.remote_devices.get_device("cellar") is device
        assert lamp.state == "OFF" and [event.state for event in _events(manager)] == ["OFF"]
        monkeypatch.setattr(route, "MAX_CLIENTS", limit)
        await until(lambda: lamp.available)
        await asyncio.sleep(0.05)
        assert peer.commands == [("output/out1/set", "OFF")]


async def test_a_second_entry_on_one_output_is_warned_of(peer, started, caplog):  # noqa: F811
    async with serving(peer.app) as port:
        manager = await started({"remote_devices": [_device(port)], "remote_outputs": [
            _entry("lamp", "out1"), _entry("again", "out1"), _entry("other", "out2")]})
        await until(lambda: manager.outputs.get_output("other").available)
        warned = [r.getMessage() for r in caplog.records if "more than one entry" in r.getMessage()]
        assert len(warned) == 1 and "'out1'" in warned[0]
        caplog.clear()
        manager._config_helper.get_config.return_value["remote_outputs"].pop(1)
        await manager._reload_remote_outputs()
        assert "more than one entry" not in caplog.text


# ── what is known before a connection ────────────────────────────────────


def test_a_writer_of_the_store_does_not_hold_up_a_registration(peer):  # noqa: F811
    """A write waits for the disk with the store locked; the event loop must not wait with it."""
    peer.pair(outputs=[{"id": "out3", "type": "light", "supports_brightness": False}])
    held, release = threading.Event(), threading.Event()

    def write():
        with peer.store._lock:
            held.set()
            release.wait(5)

    writer = threading.Thread(target=write)
    writer.start()
    held.wait(5)
    start = time.monotonic()
    try:
        assert peer.store.output(SERIAL, "out3")["supports_brightness"] is False
        assert time.monotonic() - start < 1
    finally:
        release.set()
        writer.join()


@pytest.mark.parametrize(("catalogue", "dims"), [
    ({"outputs": [{"id": "out3", "name": "Strip", "type": "light", "supports_brightness": True}]}, True),
    ({"outputs": [{"id": "out3", "name": "Strip", "type": "light", "supports_brightness": False}]}, False),
    ({"outputs": [{"id": "out3", "name": "Strip", "type": "switch"}]}, False),
    ({"outputs": [{"id": "other", "name": "Other", "type": "switch"}]}, True),
    ({}, True),
])
def test_whether_a_light_dims_is_known_before_any_connection(peer, catalogue, dims):  # noqa: F811
    peer.pair(**catalogue)
    config = {"remote_devices": [_device(1)], "remote_outputs": [_entry("strip", "out3", "light")]}
    strip = _controller(config, peer.store).outputs.get_output("strip")
    assert strip.supports_brightness is dims
    assert strip._brightness is None


async def test_a_reload_of_the_outputs_keeps_the_connection_and_moves_the_states(peer, started, monkeypatch):  # noqa: F811
    seen = await _attempts(monkeypatch)
    config = {"remote_outputs": [_entry("lamp", "out1"), _entry("blind", "c1", "cover"),
                                 _entry("gone", "out2", on_disconnect="turn_off")]}
    async with serving(peer.app) as port:
        config["remote_devices"] = [_device(port)]
        manager = await started(config)
        before = {name: manager.outputs.get_output(name) for name in ("lamp", "gone")}
        old_blind = manager.covers.get_cover("blind")
        await until(lambda: before["gone"].available and before["gone"].state == "ON")
        config["remote_outputs"] = [_entry("lamp", "out1", area="hall"), _entry("blind", "c1", "cover")]

        await manager._reload_remote_outputs()

        lamp, blind = manager.outputs.get_output("lamp"), manager.covers.get_cover("blind")
        assert lamp is not before["lamp"] and blind is not old_blind
        assert lamp.available and blind.available and seen == [seen[0]]
        old_position = old_blind.position
        peer.publish(f"{P}/output/out1", {"state": "ON"}, retain=True)
        peer.publish(f"{P}/cover/c1/pos", {"position": 77}, retain=True)
        await until(lambda: lamp.state == "ON" and blind.position == 77)
        assert before["lamp"].state == "OFF" and old_blind.position == old_position
        # The removed one hears nothing and owes nothing.
        _break(peer)
        await until(lambda: len(seen) == 2 and lamp.available)
        await asyncio.sleep(0.05)
        assert before["gone"].state == "ON" and peer.commands == []


async def test_a_reload_of_the_devices_closes_before_it_opens(peer, started, monkeypatch, caplog):  # noqa: F811
    monkeypatch.setattr(route, "MAX_CLIENTS", 1)
    config = {"remote_outputs": [_entry("lamp", "out1", on_disconnect="turn_off")]}
    async with serving(peer.app) as port:
        config["remote_devices"] = [_device(port)]
        manager = await started(config)
        await until(lambda: manager.outputs.get_output("lamp").available)
        old = manager.remote_devices.get_device("cellar")
        await _act(manager, action="output", boneio_output="lamp", action_output="ON")
        # The same place under another spelling of the serial: another device all the same.
        peer.store.put(_paired_as(peer, SERIAL.upper()))
        config["remote_devices"] = [_device(port) | {
            "boneio_api": {"host": "127.0.0.1", "port": port, "serial": SERIAL.upper()}}]

        await manager._reload_remote_devices()

        assert old._task.done() and manager.remote_devices.get_device("cellar") is not old
        lamp = manager.outputs.get_output("lamp")
        await until(lambda: lamp.available)
        assert "full" not in caplog.text
        assert lamp.state == "ON" and peer.commands == [("output/out1/set", "ON")]

        config["remote_devices"] = config["remote_outputs"] = []
        await manager._reload_remote_devices()
        await until(lambda: not peer.bus.native.clients)
        assert manager.remote_devices.get_all_devices() == {}


def _paired_as(peer, serial):  # noqa: F811
    controller = peer.store.get(SERIAL)
    controller.serial = serial
    return controller


async def test_a_new_name_does_not_reconnect(peer, started, monkeypatch):  # noqa: F811
    seen = await _attempts(monkeypatch)
    config = {"remote_outputs": [_entry("lamp", "out1", on_disconnect="turn_off")]}
    async with serving(peer.app) as port:
        config["remote_devices"] = [_device(port)]
        manager = await started(config)
        await until(lambda: manager.outputs.get_output("lamp").available)
        device = manager.remote_devices.get_device("cellar")
        config["remote_devices"] = [_device(port, name="Garage")]
        await manager._reload_remote_devices()
        assert manager.remote_devices.get_device("cellar") is device and device.name == "Garage"
        lamp = manager.outputs.get_output("lamp")
        assert lamp.available and len(seen) == 1
        await lamp.async_turn_on()
        await until(lambda: lamp.state == "ON")
        assert manager.remote_devices.to_dict()["cellar"]["link"] == "connected"


@pytest.mark.parametrize("last", [True, False])
async def test_a_connection_goes_on_only_for_the_last_entry_of_its_id(peer, started, last):  # noqa: F811
    async with serving(peer.app) as port:
        config = {"remote_devices": [_device(port)], "remote_outputs": []}
        manager = await started(config)
        await until(lambda: _live(manager))
        device = manager.remote_devices.get_device("cellar")
        other = _device(port, name="Other")
        other["boneio_api"] = other["boneio_api"] | {"host": "localhost"}
        config["remote_devices"] = [other, _device(port)] if last else [_device(port), other]
        with pytest.raises(ReloadFailed, match="two devices have this id"):
            await manager._reload_remote_devices()
        now = manager.remote_devices.get_device("cellar")
        assert (now is device) is last and now.name == ("Cellar" if last else "Other")
        assert last or device._task.done()


async def test_every_connection_is_closed_at_once_whatever_one_does(caplog):
    manager = RemoteDeviceManager()
    closing, both = [], asyncio.Event()

    def device(name, fails):
        async def disconnect(*, tell=True):
            assert tell is False
            closing.append(name)
            if len(closing) == 2:
                both.set()
            await both.wait()
            if fails:
                raise RuntimeError("stuck")
            closing.append(f"{name} closed")
        return SimpleNamespace(id=name, protocol=boneio_api.RemoteDeviceProtocol.BONEIO_API, disconnect=disconnect)

    manager._devices = {"a": device("a", True), "b": device("b", False)}
    async with asyncio.timeout(1):
        await manager.stop_all_connections()
    assert closing == ["a", "b", "b closed"]
    assert "'a': stuck" in caplog.text


async def test_slats_are_put_back_only_after_the_cover_stopped(peer, started):  # noqa: F811
    """The neighbour answers before its cover starts to move, so still at first does not count as stopped."""
    commands = []

    async def receive(topic, payload):
        commands.append((topic.removeprefix(f"{P}/cmd/cover/c2/"), payload.upper()))

    peer.bus.manager.receive_message = receive
    config = {"remote_outputs": [_entry("blind", "c2", "cover")]}
    async with serving(peer.app) as port:
        manager = await started(config | {"remote_devices": [_device(port)]})
        blind = manager.covers.get_cover("blind")
        await until(lambda: blind.available)
        await _act(manager, action="cover", boneio_cover="blind", action_cover="CLOSE", restore_tilt=True)
        await asyncio.sleep(0.8)                          # it reverses, and waits before it does
        peer.publish(f"{P}/cover/c2/state", "closing", retain=True)
        await until(lambda: blind.state == "closing")
        await asyncio.sleep(1.3)
        assert commands == [("set", "CLOSE")]
        peer.publish(f"{P}/cover/c2/pos", {"position": 0, "tilt": 0}, retain=True)
        peer.publish(f"{P}/cover/c2/state", "closed", retain=True)
        await until(lambda: len(commands) == 2 and not manager._pending_tilt_restores)
        assert commands[-1] == ("tilt", "70")


async def test_a_cover_out_of_reach_is_not_taken_for_a_still_one(peer, started, monkeypatch):  # noqa: F811
    monkeypatch.setattr("boneio.core.manager.remote.COVER_START_SECONDS", 0.05)
    config = {"remote_outputs": [_entry("blind", "c2", "cover")]}
    async with serving(peer.app) as port:
        manager = await started(config | {"remote_devices": [_device(port)]})
        remote = manager.remote_devices
        await until(lambda: _live(manager))
        assert await remote.wait_for_cover_idle("cellar", "c2", timeout=0.2, poll_interval=0.02)
        assert remote.get_cover_state("cellar", "nope") is None
        await remote.get_device("cellar").disconnect()
        assert remote.get_cover_state("cellar", "c2") is None
        assert not await remote.wait_for_cover_idle("cellar", "c2", timeout=0.1, poll_interval=0.02)


async def test_interlock_and_momentary_hold_for_an_output_of_the_neighbour(peer, started):  # noqa: F811
    peer.fake._outputs["out2"]["state"] = "OFF"
    peer.publish(f"{P}/output/out2", {"state": "OFF"}, retain=True)
    config = {"remote_outputs": [_entry("up", "out1", interlock_group="gate", momentary_turn_on="300ms"),
                                 _entry("down", "out2", interlock_group="gate")]}
    async with serving(peer.app) as port:
        manager = await started(config | {"remote_devices": [_device(port)]})
        up, down = manager.outputs.get_output("up"), manager.outputs.get_output("down")
        await until(lambda: up.available and down.available)
        assert await up.async_turn_on() is True
        assert await down.async_turn_on() is False
        await until(lambda: up.state == "OFF")
        assert peer.commands == [("output/out1/set", "ON"), ("output/out1/set", "OFF")]
        assert await down.async_turn_on() is True


# ── one command, one event ───────────────────────────────────────────────


@pytest.mark.parametrize("when", ["before the answer", "after the answer"])
async def test_one_command_is_one_event(peer, started, monkeypatch, when):  # noqa: F811
    config = {"remote_outputs": [_entry("lamp", "out1"), _entry("strip", "out3", "light")]}
    obey = peer.bus.manager.receive_message

    async def later(topic, payload):
        asyncio.get_running_loop().call_later(0.1, lambda: asyncio.ensure_future(obey(topic, payload)))

    async with serving(peer.app) as port:
        manager = await started(config | {"remote_devices": [_device(port)]})
        lamp, strip = manager.outputs.get_output("lamp"), manager.outputs.get_output("strip")
        await until(lambda: lamp.available and strip.available)
        if when == "after the answer":
            peer.bus.manager.receive_message = later
        manager._event_bus.reset_mock()
        await lamp.async_turn_on()
        await asyncio.sleep(0.15)
        await lamp.async_turn_off()
        await asyncio.sleep(0.15)
        await strip.async_set_brightness(77)
        await asyncio.sleep(0.15)
        assert [(e.id, e.state, e.brightness) for e in _events(manager)] == [
            ("lamp", "ON", None), ("lamp", "OFF", None), ("strip", "ON", 77)]
        assert len(peer.commands) == 3


async def test_what_the_neighbour_reports_wins_over_what_was_asked(peer, started):  # noqa: F811
    """An interlock over there: the command is taken, and the output is told to be off."""
    async def refuse(topic, payload):
        peer.publish(f"{P}/output/out1", {"state": "ON"}, retain=True)
        await asyncio.sleep(0.05)
        peer.publish(f"{P}/output/out1", {"state": "OFF"}, retain=True)
        await asyncio.sleep(0.05)

    config = {"remote_outputs": [_entry("lamp", "out1")]}
    async with serving(peer.app) as port:
        manager = await started(config | {"remote_devices": [_device(port)]})
        lamp = manager.outputs.get_output("lamp")
        await until(lambda: lamp.available)
        peer.bus.manager.receive_message = refuse
        await lamp.async_turn_on()
        assert lamp.state == "OFF"


async def test_a_light_registered_on_a_live_link_keeps_the_brightness_it_was_told(peer, started):  # noqa: F811
    config = {"remote_outputs": [_entry("strip", "out3", "light")]}
    async with serving(peer.app) as port:
        manager = await started(config | {"remote_devices": [_device(port)]})
        await until(lambda: manager.outputs.get_output("strip").available)
        await manager._reload_remote_outputs()
        strip = manager.outputs.get_output("strip")
        assert strip.supports_brightness and (strip.state, strip._brightness) == ("ON", 128)


# ── what it costs others ─────────────────────────────────────────────────


def test_without_such_a_device_nothing_is_imported_or_read(tmp_path):
    code = """
import asyncio, sys
from unittest.mock import MagicMock
sys.modules['gpiod'] = sys.modules['gpiod.line'] = MagicMock()
from boneio.core.manager.remote import RemoteDeviceManager
from boneio.core.remote.controller_store import ControllerStore
ControllerStore._ensure_loaded = lambda self: 1 / 0
devices = [{'id': 'blk_1', 'protocol': 'mqtt', 'mqtt': {}}]
async def main():
    store = ControllerStore.beside(sys.argv[1])
    manager = RemoteDeviceManager(remote_devices_config=devices, controllers=store)
    assert not manager.startup_imports_backends
    await manager.initialize()
    await manager.reload(devices)
    assert manager.get_device('blk_1')
    await manager.stop_all_connections()
asyncio.run(main())
assert 'aioboneio' not in sys.modules and 'boneio.core.remote.boneio_api' not in sys.modules
"""
    subprocess.run([sys.executable, "-c", code, str(tmp_path / "config.yaml")], check=True, timeout=60)


async def test_the_first_such_device_is_imported_off_the_loop(peer, monkeypatch):  # noqa: F811
    """Added to a running controller, too, and while the outputs of the others are still there."""
    config = {"remote_devices": [{"id": "other"}], "remote_outputs": [_entry("relay", "0", device_id="other")]}
    manager = _controller(config, peer.store)
    remote, order = manager.remote_devices, []
    monkeypatch.setattr("boneio.core.manager.remote.asyncio.to_thread", AsyncMock(
        side_effect=lambda _import, module: order.append((module, manager.outputs.get_output("relay") is not None))))
    create = remote._create_device
    monkeypatch.setattr(remote, "_create_device", lambda config: order.append("created") or create(config))
    monkeypatch.setattr(remote, "_start_boneio_api_connections", AsyncMock(return_value=[]))
    config["remote_devices"] = [{"id": "other", "name": "Other", "protocol": "mqtt"}, _device(1)]
    await manager._reload_remote_devices()
    assert order == [("boneio.core.remote.boneio_api", True), "created", "created"]


@pytest.mark.parametrize("block", [None, {"host": "10.0.0.9"}])
async def test_a_device_without_its_address_does_not_stop_the_others(peer, caplog, block):  # noqa: F811
    caplog.set_level(logging.ERROR)
    manager = RemoteDeviceManager(controllers=peer.store)
    broken = _device(1) | {"id": "broken", "boneio_api": block}
    await manager._configure_devices([broken, _device(1)])
    assert list(manager.get_all_devices()) == ["cellar"]
    assert "'broken'" in caplog.text

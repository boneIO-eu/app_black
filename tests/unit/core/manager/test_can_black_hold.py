"""A button of another boneIO Black held down, as its master sees it over CAN.

The slave sends a ``long`` frame for every report of a hold, with no duration.
The master's ``CANopenManager``, ``BlackDevice``, registrar, ``InputManager``,
event bus and action runner are real; what an action sends is counted. The
last tests have a real slave on a virtual bus, the others give the master the
frames, each with the time it arrived.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from boneio.components.input import GpioEventButton
from boneio.core.events import EventBus
from boneio.core.manager import canopen
from boneio.core.manager.canopen import CANopenManager
from boneio.core.manager.inputs import InputManager
from boneio.core.manager.manager import Manager
from boneio.core.remote.can import BlackDevice, EdgeInput4Device
from boneio.hardware.can.node import NodeKind
from tests.unit.core.manager.test_can_slave_description import SLAVE_SERIAL, make_slave, wait_for

SINGLE, DOUBLE, TRIPLE, LONG = 3, 4, 5, 6
GOES_ON = 0x02


def _run(name: str, **more) -> dict:
    return {"action": "mqtt", "topic": "run", "action_mqtt_msg": name, **more}


ACTIONS = {"long": [_run("gate"), _run("dim", repeat=True, repeat_interval=200)],
           "single": [_run("single")], "double": [_run("double")], "triple": [_run("triple")]}


class Master:
    """A master with one remote input on IN_05 of a slave (or input 1 of an Edge Input 4)."""

    def __init__(self, kind: NodeKind = NodeKind.BLACK, channel: str = "unused", actions: dict = ACTIONS) -> None:
        manager = self.manager = Manager.__new__(Manager)
        manager._pending_delayed_actions = {}
        manager.sun, manager.templates, manager._config_helper = None, MagicMock(), MagicMock()
        manager._config_helper.topic_prefix = "boneio/here"
        manager._config_helper.network_info = {"mac": ""}
        manager._event_bus = EventBus(asyncio.get_running_loop())
        manager._state_manager = MagicMock()
        self.sent: list = []
        manager.send_message = lambda topic, payload, retain=False: self.sent.append((topic, payload))
        manager.inputs = InputManager(manager, [], [])
        self.kind, self.number = kind, 5 if kind is NodeKind.BLACK else 1
        self.actions = actions
        self.make_device()
        facade = MagicMock(remote_devices=manager.remote_devices, inputs=manager.inputs)
        facade.config_helper.network_info = {"mac": ""}
        manager.canopen = self.mgr = CANopenManager(manager=facade, config={
            "enabled": True, "channel": channel, "node_id": 1, "mode": "master", "auto_setup": False,
            "restart_on_error": False})
        self.now, self.seq = 1000.0, 0
        self.register()

    def make_device(self) -> None:
        cls = BlackDevice if self.kind is NodeKind.BLACK else EdgeInput4Device
        device = cls(id="salon", name="Salon", serial=int(SLAVE_SERIAL, 16))
        self.manager.remote_devices = SimpleNamespace(get_device=lambda _: device,
                                                      get_all_devices=lambda: {"salon": device},
                                                      add_device=lambda _: None)

    def register(self) -> None:
        self.manager.inputs.unregister_remote_inputs()
        self.manager.inputs.register_remote_inputs(self.manager.remote_devices, [{
            "id": "button", "name": "Button", "remote_source": "can", "device_id": "salon",
            "input_id": str(self.number), "mode": "event", "enable_triple_click": True, "actions": self.actions}])

    def recognised(self) -> None:
        """The slave as recognised, for frames given by hand."""
        self.mgr._now = lambda: self.now
        self.mgr._on_heartbeat(11, "OPERATIONAL")
        node = self.mgr.nodes[11]
        node.kind, node.serial = self.kind, SLAVE_SERIAL

    def frame(self, code: int, after: float = 0.0, lost: int = 0, flags: int = 0) -> None:
        self.now += after
        self.seq = (self.seq + 1 + lost) & 0xFF
        last = [flags] if self.kind is NodeKind.BLACK else []
        self.mgr._on_pdo(0x28B, bytes([self.number, code, self.seq, *last]))

    def hold(self, reports: int = 7, after: float = 2.0) -> None:
        self.frame(LONG, after)
        for _ in range(reports - 1):
            self.frame(LONG, 0.2)

    async def ran(self) -> list:
        await asyncio.sleep(0.03)
        return [payload for topic, payload in self.sent if topic == "run"]

    def told(self) -> list:
        return [json.loads(payload)["event_type"] for topic, payload in self.sent if topic.endswith("/input/button")]


@pytest.fixture
async def master():
    """``await master(...)``: a started master."""
    made = []

    async def start(*args, by_hand=True, **kwargs):
        one = Master(*args, **kwargs)
        await one.manager._event_bus.start()
        made.append(one)
        if by_hand:
            one.recognised()
        return one

    yield start
    for one in made:
        for key in list(one.manager._pending_delayed_actions):
            one.manager.cancel_delayed_actions(key)
        await one.manager._event_bus.stop()


async def test_a_hold_runs_a_plain_action_once_and_a_repeating_one_every_time(master):
    m = await master()
    m.hold(7)
    assert await m.ran() == ["gate", *["dim"] * 7]
    assert m.told() == ["long"]


async def test_a_second_hold_as_early_as_can_be_is_another(master):
    """Let go right after a report, pressed again 0.2 s later, and held for the 0.4 s of a long press."""
    m = await master()
    m.hold(3)
    m.hold(3, after=0.61)
    assert (await m.ran()).count("gate") == 2
    assert m.told() == ["long", "long"]


async def test_a_report_that_comes_late_is_still_of_the_hold(master):
    m = await master()
    for after in (2.0, 0.55, 0.05, 0.59, 0.01, 0.2):
        m.frame(LONG, after)
    assert (await m.ran()).count("gate") == 1


@pytest.mark.parametrize("lost", [1, 2, 4])
async def test_lost_reports_do_not_make_a_second_press(master, lost):
    m = await master()
    m.hold(3)
    m.frame(LONG, 0.2 * (lost + 1) + 0.05, lost=lost)
    m.frame(LONG, 0.2)
    assert (await m.ran()).count("gate") == 1


async def test_a_press_long_after_lost_frames_is_one(master):
    m = await master()
    m.hold(3)
    m.frame(LONG, 3.0, lost=2)
    assert (await m.ran()).count("gate") == 2


@pytest.mark.parametrize(("after", "gates"), [(2.5, 1), (2.7, 2), (30.0, 2)])
async def test_what_lost_frames_allow_has_an_end(master, after, gates):
    """The count is of all the slave's inputs, and one that restarted unheard leaves any number."""
    m = await master()
    m.hold(3)
    m.frame(LONG, after, lost=250)
    assert (await m.ran()).count("gate") == gates


@pytest.mark.parametrize(("after", "lost", "gates"), [
    (5.0, 0, 1), (29.0, 0, 1), (31.0, 0, 2),              # late by as long as a hold can last
    (2.9, 1, 1), (3.1, 1, 2),                             # the lost one may have been the first of another hold
])
async def test_a_report_marked_as_going_on_does_whatever_its_delay(master, after, lost, gates):
    m = await master()
    m.hold(2)
    m.frame(LONG, after, lost=lost, flags=GOES_ON)
    m.frame(LONG, 0.2, flags=GOES_ON)
    assert (await m.ran()).count("gate") == gates


async def test_a_lost_first_report_is_missed_though_another_input_was_heard_since(master):
    """The gap shows in the other input's frame, before the report it matters for."""
    m = await master()
    m.hold(2)
    m.number = 6
    m.frame(SINGLE, 9.8, lost=1)
    m.number = 5
    m.frame(LONG, 0.2, flags=GOES_ON)
    m.frame(LONG, 0.2, flags=GOES_ON)
    assert (await m.ran()).count("gate") == 2


async def test_a_report_lost_before_another_input_s_frame_still_gives_its_time(master):
    m = await master()
    m.hold(2)
    m.number = 6
    m.frame(SINGLE, 0.3, lost=1)
    m.number = 5
    m.frame(LONG, 0.4)
    assert (await m.ran()).count("gate") == 1


async def test_a_report_without_the_mark_after_one_with_it_is_another_press(master):
    """However soon: a slave that was held up sends the end of one hold just before the next."""
    m = await master()
    m.hold(2)
    m.frame(LONG, 0.2, flags=GOES_ON)
    m.frame(LONG, 0.1)
    m.frame(LONG, 0.2, flags=GOES_ON)
    assert (await m.ran()).count("gate") == 2


async def test_a_hold_whose_first_report_was_never_heard_runs(master):
    m = await master()
    m.frame(LONG, 1, lost=1, flags=GOES_ON)
    m.frame(LONG, 0.2, flags=GOES_ON)
    assert (await m.ran()).count("gate") == 1


async def test_another_press_between_two_holds_ends_the_first(master):
    m = await master()
    m.frame(LONG, 1)
    m.frame(SINGLE, 0.01)
    m.frame(LONG, 0.01)
    assert await m.ran() == ["gate", "dim", "single", "gate", "dim"]


async def test_the_other_buttons_of_the_slave_have_holds_of_their_own(master):
    m = await master()
    m.frame(LONG, 1)
    m.number = 6
    m.frame(SINGLE, 0.1)
    m.number = 5
    m.frame(LONG, 0.1)
    assert (await m.ran()).count("gate") == 1


async def test_clicks_are_as_before(master):
    m = await master()
    for code in (SINGLE, SINGLE, DOUBLE, TRIPLE):
        m.frame(code, 0.05)
    assert await m.ran() == ["single", "single", "double", "triple"]


async def test_a_delayed_action_is_scheduled_once_a_hold(master):
    m = await master(actions={"long": [_run("gate", delay=0.02, delay_cancel_on=["long"])]})
    m.hold(5)
    await asyncio.sleep(0.05)
    assert await m.ran() == ["gate"]


async def test_each_long_of_an_edge_input_is_a_press(master):
    """It sends one a hold, so any two are two, however close."""
    m = await master(NodeKind.EDGE_INPUT4)
    m.hold(3)
    assert (await m.ran()).count("gate") == 3


async def test_a_reload_during_a_hold_does_not_run_it_again(master):
    m = await master()
    m.hold(3)
    await m.ran()
    m.make_device()                                       # remote_devices reloaded too
    m.mgr._manager.remote_devices = m.manager.remote_devices
    m.register()
    m.manager.inputs._broadcast_all_input_states()
    m.frame(LONG, 0.2)
    m.frame(LONG, 0.2)
    assert (await m.ran()).count("gate") == 1


async def test_a_master_started_during_a_hold_runs_it_once(master):
    """It cannot know how the hold began, and the first long press it hears has to work."""
    m = await master()
    m.seq = 77
    m.hold(5, after=0.2)
    assert (await m.ran()).count("gate") == 1


# ── a real slave ─────────────────────────────────────────────────────────


@pytest.fixture
async def pair(master, monkeypatch):
    """A slave with a real button on IN_05 and a master, on one virtual bus."""
    monkeypatch.setattr(CANopenManager, "CLIENT_INTERFACE", "virtual")
    monkeypatch.setattr(CANopenManager, "COLLISION_LISTEN_SECONDS", 0.05)
    monkeypatch.setattr(CANopenManager, "CLASSIFY_SDO_TIMEOUT", 0.3)
    monkeypatch.setattr(CANopenManager, "SWEEP_LISTEN_SECONDS", 0.05)
    monkeypatch.setattr(CANopenManager, "LSS_INTERVAL", 3600.0)
    channel = f"test-{uuid.uuid4().hex}"
    slave = make_slave(channel)
    events = slave._manager.event_bus = EventBus(asyncio.get_running_loop())
    with patch("boneio.components.input.event.get_gpio_manager"):
        button = GpioEventButton(pin="P8_34", name="Hall", id="hall_button", boneio_input="in_05", actions={},
                                 input_type="input", event_bus=events)
    slave._manager.inputs.get_all_inputs.return_value = {"hall_button": button}
    await events.start()
    m = await master(by_hand=False, channel=channel)
    assert await slave.start()
    assert await m.mgr.start()
    await wait_for(lambda: 11 in m.mgr.nodes and m.mgr.nodes[11].kind is NodeKind.BLACK)
    frames = []
    m.mgr._client.add_pdo_callback(lambda cob_id, data: frames.append(data) if cob_id == 0x28B else None)
    yield SimpleNamespace(master=m, press=button._detector.handle_raw_state, events=events, frames=frames)
    await m.mgr.stop()
    await slave.stop()
    await events.stop()


async def test_a_real_button_held_and_held_again(pair):
    pair.press(True)
    await asyncio.sleep(1.5)
    pair.press(False)
    await asyncio.sleep(0.25)
    ran = await pair.master.ran()
    assert ran.count("gate") == 1 and ran.count("dim") >= 6
    pair.press(True)
    await asyncio.sleep(0.7)
    pair.press(False)
    assert (await pair.master.ran()).count("gate") == 2


async def _held_through_a_stall(pair, seconds: float) -> list:
    """What a 1.5 s hold runs when something else on the slave's event bus waits, from just before a report on."""
    async def busy(_event):
        await asyncio.sleep(seconds)

    pair.events.add_event_listener("sensor", "", "busy", busy)
    pair.press(True)
    await asyncio.sleep(0.95)
    pair.events.trigger_event(SimpleNamespace(event_type="sensor", entity_id="x"))
    await asyncio.sleep(0.55)
    pair.press(False)
    await asyncio.sleep(max(0.1, seconds - 0.45))
    assert len(pair.frames) >= 6
    return await pair.master.ran()


async def test_a_stalled_slave_s_hold_is_one(pair):
    assert (await _held_through_a_stall(pair, 1.0)).count("gate") == 1
    assert [frame[3] for frame in pair.frames] == [0] + [GOES_ON] * (len(pair.frames) - 1)
    pair.press(True)
    await asyncio.sleep(0.5)
    pair.press(False)
    assert (await pair.master.ran()).count("gate") == 2


async def test_a_short_stall_of_a_slave_that_marks_nothing_is_one_hold(pair, monkeypatch):
    monkeypatch.setattr(canopen, "BLACK_INPUT_GOES_ON", 0)
    assert (await _held_through_a_stall(pair, 0.35)).count("gate") == 1
    assert {frame[3] for frame in pair.frames} == {0}


async def test_a_released_master_reads_the_frames_as_before(pair):
    """How 1.7.0.dev1 to dev7 read a frame; 1.6 takes none on this COB-ID."""
    def released(data):
        number, code, _seq, flags = data
        return (number, bool(code), bool(flags & 0x01)) if code in (0, 1) else (number, code)

    pair.press(True)
    await asyncio.sleep(0.9)
    pair.press(False)
    await asyncio.sleep(0.3)
    pair.press(True)
    await asyncio.sleep(0.07)
    pair.press(False)
    await asyncio.sleep(0.3)
    read = [released(frame) for frame in pair.frames]
    assert read == [(5, LONG)] * (len(read) - 1) + [(5, SINGLE)] and len(read) >= 4
    assert [frame[2] for frame in pair.frames] == list(range(1, len(read) + 1))


async def test_a_frame_counts_from_when_it_came_not_from_when_it_was_read(pair):
    """The frames wait while the loop is busy: here the second for 0.8 s, though it came 0.2 s after the first."""
    m = pair.master
    client = m.mgr._client
    clock = SimpleNamespace(now=500.0)
    m.mgr._now = lambda: clock.now
    with patch("boneio.hardware.can.client.time", SimpleNamespace(monotonic=lambda: clock.now)):
        client._on_frame(0x28B, bytearray([5, LONG, 1, 0]), 0.0)
        clock.now += 0.2
        await asyncio.sleep(0.01)
        client._on_frame(0x28B, bytearray([5, LONG, 2, 0]), 0.0)
        clock.now += 0.8
        await asyncio.sleep(0.01)
    assert (await m.ran()).count("gate") == 1

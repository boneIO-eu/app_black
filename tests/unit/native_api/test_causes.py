"""What started a change, as the state and event messages of the native API name it."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from boneio.components.cover.time_based import TimeBasedCover
from boneio.components.cover.venetian import VenetianCover
from boneio.components.group.output_group import OutputGroup
from boneio.components.output.basic import BasicOutput
from boneio.components.output.remote import RemoteOutputBase
from boneio.components.sensor.virtual_energy import VirtualEnergySensor
from boneio.const import INPUT, INPUT_SENSOR, OFF, ON
from boneio.core import cause
from boneio.core.cause import caused, current
from boneio.core.events.bus import EventBus, utcnow
from boneio.core.manager.inputs import InputManager
from boneio.core.manager.manager import Manager
from boneio.core.manager.sensors import SensorManager
from boneio.core.utils.timeperiod import TimePeriod
from boneio.models import InputState
from boneio.models.events import InputEvent

from .conftest import A_KEY, received

PREFIX = "boneio/blk_test01"
TOGGLE_OUT1 = {"action": "output", "pin": "out1", "action_to_execute": "async_toggle"}


class Relay(BasicOutput):
    """An output with no hardware: its pin is its state."""

    def __init__(self, bus, event_bus=None, **kwargs):
        super().__init__(id="out1", event_bus=event_bus or MagicMock(), topic_prefix=PREFIX,
                         message_bus=bus.composite, **kwargs)

    @property
    def is_active(self) -> bool:
        return self._state == ON

    def turn_on(self, timestamp=None) -> None:
        self._state = ON
        if not timestamp:
            self._execute_momentary_turn(momentary_type=ON)

    def turn_off(self, timestamp=None) -> None:
        self._state = OFF
        if not timestamp:
            self._execute_momentary_turn(momentary_type=OFF)


class Button:
    """An input as InputManager reads it."""

    input_type = INPUT
    mqtt_sequences: dict = {}

    def __init__(self, actions: dict, id: str = "in1", name: str = "Hall button"):
        self.id, self.name, self._actions = id, name, actions

    def get_actions_of_click(self, click_type: str) -> list:
        return self._actions.get(click_type, [])

    def should_publish_sequence_to_mqtt(self, sequence_type: str) -> bool:
        return False


def _manager(bus, output: BasicOutput) -> MagicMock:
    """A manager whose own execute_actions runs, sending through the native API's bus."""
    manager = MagicMock()
    manager._config_helper.topic_prefix = PREFIX
    manager.send_message = bus.composite.send_message
    manager._pending_delayed_actions = {}
    manager.outputs.get_output.return_value = output
    manager._resolve_entity_state.return_value = None
    for name in ("execute_actions", "_execute_single_action", "_run_delayed_action"):
        setattr(manager, name, getattr(Manager, name).__get__(manager, Manager))
    return manager


def _inputs(manager, *buttons: Button) -> InputManager:
    inputs = InputManager.__new__(InputManager)
    inputs._manager = manager
    inputs._inputs = {button.id: button for button in buttons}
    inputs._long_press_mqtt_last_ts = {}
    inputs._holds = {}
    inputs._held_sequences = {}
    inputs._muted_until = {}
    return inputs


def _press(click_type: str = "single", input_id: str = "in1", publish_only: bool = False,
           duration: float | None = None) -> InputEvent:
    state = InputState(name=input_id, state=click_type, type=INPUT, pin="P8_30", timestamp=0.0,
                       boneio_input=input_id, area=None)
    return InputEvent(entity_id=input_id, click_type=click_type, duration=duration, state=state,
                      publish_only=publish_only)


def _connected(bus):
    bus.announce("switch_output")
    bus.announce("event_input")
    client = bus.connect()
    received(client)
    return client


# Inputs and their actions.


async def test_an_input_s_event_and_the_states_its_actions_change_share_its_cause(bus):
    client = _connected(bus)
    inputs = _inputs(_manager(bus, Relay(bus)), Button({"single": [TOGGLE_OUT1]}))

    await inputs.handle_input_event(_press())
    await asyncio.sleep(0.01)  # turning on publishes from a task of its own

    event, state = received(client)
    assert (event["type"], state["type"]) == ("event", "state")
    assert state["cause"] == {"kind": "input", "seq": event["seq"], "id": "in1", "name": "Hall button",
                              "event_type": "single"}
    assert current() is None


async def test_a_long_press_s_actions_carry_it_as_their_cause(bus):
    client = _connected(bus)
    inputs = _inputs(_manager(bus, Relay(bus)), Button({"long": [TOGGLE_OUT1]}))

    await inputs.handle_input_event(_press("long", duration=0.6))
    await asyncio.sleep(0.01)

    state = received(client)[-1]
    assert state["type"] == "state"
    assert state["cause"]["kind"] == "input" and state["cause"]["event_type"] == "long"


async def test_a_delayed_action_keeps_the_cause_of_the_press_that_scheduled_it(bus):
    client = _connected(bus)
    inputs = _inputs(_manager(bus, Relay(bus)), Button({"single": [{**TOGGLE_OUT1, "delay": 0.05}]}))

    await inputs.handle_input_event(_press())
    (event,) = received(client)
    await asyncio.sleep(0.15)

    (state,) = received(client)
    assert state["cause"]["kind"] == "input" and state["cause"]["seq"] == event["seq"]


async def test_a_state_sync_of_an_input_has_no_cause(bus):
    bus.announce("binary_input_area")
    client = bus.connect()
    received(client)
    inputs = _inputs(_manager(bus, Relay(bus)), Button({}, id="in2", name="Window"))
    inputs._inputs["in2"].input_type = INPUT_SENSOR

    with caused("mqtt"):  # whatever runs when the sync is handled
        await inputs.handle_input_event(_press("pressed", input_id="in2", publish_only=True))

    (state,) = received(client)
    assert "cause" not in state


async def test_each_press_has_its_own_number_and_the_event_bus_worker_is_left_with_none(bus):
    client = _connected(bus)
    inputs = _inputs(_manager(bus, Relay(bus)), Button({"single": [TOGGLE_OUT1]}, name="in1"))
    events = EventBus(loop=asyncio.get_running_loop())
    events.add_event_listener(event_type="input", entity_id="", listener_id="input_manager",
                              target=inputs.handle_input_event)
    after: list = []
    events.add_event_listener(event_type="input", entity_id="", listener_id="after",
                              target=lambda event: after.append(current()))
    await events.start()
    try:
        causes = []
        for _ in range(2):
            events.trigger_event(_press())
            await events._event_queue.join()
            await asyncio.sleep(0.01)
            event, state = received(client)
            assert state["cause"]["seq"] == event["seq"]
            causes.append(state["cause"])
    finally:
        await events.stop()

    assert causes[0]["seq"] != causes[1]["seq"]
    assert "name" not in causes[0]  # the input's name is only its id
    assert after == [None, None]


# Commands, and what republishes.


async def test_a_native_api_command_is_caused_by_the_api(bus):
    bus.announce("switch_output")
    seen = []
    bus.manager.receive_message.side_effect = lambda topic, payload: seen.append(current())

    await bus.native.command(A_KEY, bus.entity_id("switch_output"), "turn_on", {})

    assert [cause["kind"] for cause in seen] == ["api"]


async def test_only_a_command_from_the_broker_is_caused_by_mqtt():
    from aiomqtt import Topic

    from boneio.core.messaging.mqtt import MQTTClient

    helper = MagicMock(ha_discovery=False, ha_discovery_prefix="homeassistant", ha_types=[],
                       serial_number="blk_test01", subscribe_topic=f"{PREFIX}/cmd/+/+/#", cmd_topic_prefix=f"{PREFIX}/cmd/",
                       topic_prefix=PREFIX,
                       receive_boneio_autodiscovery=False)
    client = MQTTClient(host="localhost", config_helper=helper, port=1883, username="boneio", password="boneio")
    seen = {}

    async def remember(topic, payload, **kwargs):
        seen[topic] = current()

    await client.subscribe_and_listen("zigbee2mqtt/lamp", remember)  # a remote device's state
    command, remote, status = f"{PREFIX}/cmd/output/out1/set", "zigbee2mqtt/lamp", "homeassistant/status"

    async def messages():
        for topic in (command, remote, status):
            yield SimpleNamespace(topic=Topic(topic), payload=b"ON")

    with caused("panel"):
        await client.handle_messages(messages(), remember)

    assert seen[command]["kind"] == "mqtt"
    assert seen[remote] is None and seen[status] is None

    # A native API command handed to this bus keeps the cause it came with.
    client._manager = SimpleNamespace(receive_message=remember)
    with caused("api"):
        await client.deliver(command, "ON")
    assert seen[command]["kind"] == "api"


async def test_republishing_states_is_caused_by_nothing():
    from boneio.core.manager.covers import CoverManager
    from boneio.core.manager.outputs import OutputManager

    seen = []

    async def remember(*args, **kwargs):
        seen.append(current())

    output = SimpleNamespace(id="out1", output_type="switch", adjustable_duration_enabled=False,
                             async_send_state=remember)
    cover = SimpleNamespace(state="open", json_position={}, send_state=lambda *args: seen.append(current()))
    outputs = SimpleNamespace(_outputs={"out1": output}, _configured_output_groups={},
                              _manager=SimpleNamespace(loop=asyncio.get_running_loop()))

    with caused("mqtt"):
        OutputManager._broadcast_all_states(outputs)
        CoverManager._broadcast_all_states(SimpleNamespace(_covers={"c1": cover}, _groups={}, _broadcast_group_states=lambda: None))
        await OutputManager._delayed_send_state(outputs, output)
    await asyncio.sleep(0)  # the broadcast sends from tasks

    assert seen == [None] * 3


async def test_a_resend_of_every_state_is_caused_by_nothing(bus):
    client = _connected(bus)
    relay = Relay(bus)
    await relay.async_send_state()
    received(client)
    relay._state = ON  # found on, e.g. after the expander was repaired
    manager = MagicMock(canopen=None)
    manager._config_helper.topic_prefix = PREFIX
    manager.send_message = bus.composite.send_message
    manager.outputs.get_all_outputs.return_value = {"out1": relay}
    manager.outputs.get_all_output_groups.return_value = {}
    manager.virtual_switches.republish_states = AsyncMock()
    manager._resend_all_states = Manager._resend_all_states.__get__(manager, Manager)

    with caused("mqtt"):
        await Manager.resend_states(manager)

    (state,) = received(client)
    assert state["state"] == {"on": True} and "cause" not in state


async def test_the_panel_s_controls_are_caused_by_the_panel():
    from boneio.components.cover.venetian import VenetianCover
    from boneio.models.actions import CoverAction, CoverPosition, CoverTilt
    from boneio.webui.routes import covers, outputs, tools

    seen = []

    def remember(*args, **kwargs):
        seen.append(current()["kind"])

    def acting(mock, *names):
        for name in names:
            setattr(mock, name, AsyncMock(side_effect=remember))
        return mock

    output = acting(MagicMock(is_remote=True), "async_turn_on", "async_turn_off", "async_set_brightness")
    manager = acting(MagicMock(), "execute_actions")
    acting(manager.outputs, "toggle_output")
    manager.outputs.get_all_outputs.return_value = {"out1": output}
    manager.outputs.get_output.return_value = output
    manager.outputs.get_output_group.return_value = acting(MagicMock(), "async_toggle")
    manager.virtual_switches = {"away": acting(MagicMock(), "async_toggle")}
    manager.covers.get_controllable.return_value = acting(MagicMock(spec=VenetianCover, kind="venetian"),
                                                   "open", "set_cover_position", "set_tilt")
    manager.parse_actions.return_value = {"single": [TOGGLE_OUT1]}

    await outputs.toggle_output("out1", manager)
    await outputs.toggle_virtual_switch("away", manager)
    await outputs.turn_on_output("out1", manager)
    await outputs.turn_off_output("out1", manager)
    await outputs.toggle_group("hall", manager)
    await outputs.set_output_brightness("out1", {"brightness": 128}, manager)
    await covers.cover_action("c1", CoverAction(action="open"), manager)
    await covers.set_cover_position("c1", CoverPosition(position=40), manager)
    await covers.set_cover_tilt("c1", CoverTilt(tilt=70), manager)
    await tools.test_action(tools.TestActionRequest(action={"action": "output"}), manager)

    assert seen == ["panel"] * 10


# Timers and the interlock.


class _Remote:
    """What a remote output's momentary turn and interlock use of it; what it is told to do is recorded."""

    _schedule_momentary = RemoteOutputBase._schedule_momentary
    _momentary_callback = RemoteOutputBase._momentary_callback
    _enforce_interlock_off = RemoteOutputBase._enforce_interlock_off

    def __init__(self):
        self._id = self._name = "gate"
        self._output_id, self._message_bus = "relay1", None
        self._loop = asyncio.get_running_loop()
        self._momentary_action = self._momentary_due = None
        self._device_manager = SimpleNamespace(control_output=self._remember)
        self.seen: list = []

    async def _remember(self, **kwargs):
        self.seen.append(current())
        return True

    async def async_turn_off(self):
        await self._remember()

    def _resolve_device_manager(self):
        return self._device_manager


async def test_an_output_switched_on_by_a_press_goes_off_by_its_timer_with_a_number_of_its_own(bus):
    client = _connected(bus)
    relay = Relay(bus, momentary_turn_on=TimePeriod(milliseconds=50))
    inputs = _inputs(_manager(bus, relay), Button({"single": [TOGGLE_OUT1]}))

    await inputs.handle_input_event(_press())
    await asyncio.sleep(0.01)
    event, on = received(client)
    await asyncio.sleep(0.15)
    (off,) = received(client)

    assert on["state"] == {"on": True}
    assert on["cause"]["kind"] == "input" and on["cause"]["seq"] == event["seq"]
    assert off["state"] == {"on": False}
    assert off["cause"]["kind"] == "timer" and off["cause"]["seq"] != event["seq"]


async def test_a_local_timer_is_caused_by_the_timer_wherever_it_was_armed(bus):
    client = _connected(bus)
    relay = Relay(bus, momentary_turn_on=TimePeriod(milliseconds=50))
    relay._state = ON
    with caused("input", id="in1"):
        relay._execute_momentary_turn(momentary_type=ON)  # on the loop, inside a press
    await asyncio.sleep(0.15)

    (off,) = received(client)
    assert off["cause"]["kind"] == "timer"


async def test_a_remote_timer_is_caused_by_the_timer_not_by_the_press_that_armed_it():
    remote = _Remote()
    with caused("input", id="in1"):
        press = current()
        remote._schedule_momentary(ON, utcnow() + timedelta(milliseconds=50))
    await asyncio.sleep(0.15)

    (turn_off,) = remote.seen
    assert turn_off["kind"] == "timer" and turn_off["seq"] != press["seq"]


async def test_the_interlock_turning_a_remote_output_off_is_caused_by_the_interlock():
    remote = _Remote()
    with caused("mqtt"):
        await remote._enforce_interlock_off()

    (turn_off,) = remote.seen
    assert turn_off["kind"] == "interlock"


# Across the event bus: a group's state follows its member's change.


async def _grouped(bus):
    """out1 in group g2, on a running event bus; a client hears both."""
    bus.announce("switch_output")
    bus.announce("group_switch")
    client = bus.connect()
    received(client)
    events = EventBus(loop=asyncio.get_running_loop())
    member = Relay(bus, event_bus=events)
    OutputGroup(members=[member], id="g2", event_bus=events, topic_prefix=PREFIX, message_bus=bus.composite)
    await events.start()
    return client, events, member


async def _settled(events) -> None:
    """The member publishes from a task, its event goes through the queue, the group publishes from a task."""
    await asyncio.sleep(0.01)
    await events._event_queue.join()
    await asyncio.sleep(0.01)


async def test_a_group_s_state_carries_the_cause_of_its_member_s_change(bus):
    client, events, member = await _grouped(bus)
    try:
        with caused("panel"):
            await member.async_turn_on()
        await _settled(events)
    finally:
        await events.stop()

    states = {m["entity"]: m for m in received(client)}
    out1, g2 = states[bus.entity_id("switch_output")], states[bus.entity_id("group_switch")]
    assert (out1["state"], g2["state"]) == ({"on": True}, {"on": True})
    assert out1["cause"]["kind"] == "panel" and g2["cause"] == out1["cause"]


async def test_the_event_bus_worker_keeps_no_cause_once_an_event_is_handled(bus):
    client, events, member = await _grouped(bus)

    def careless(event):
        cause._cause.set({"kind": "mqtt", "seq": 0})  # set and never reset
        raise RuntimeError("a listener that fails")

    events.add_event_listener(event_type="group", entity_id="", listener_id="careless", target=careless)
    try:
        with caused("panel"):
            await member.async_turn_on()
        await _settled(events)
        assert events._worker_task.get_context().run(current) is None
        received(client)

        await member.async_turn_off()
        await _settled(events)
    finally:
        await events.stop()

    states = {m["entity"]: m for m in received(client)}
    assert states[bus.entity_id("group_switch")]["state"] == {"on": False}
    assert all("cause" not in m for m in states.values())


# A cover's move: its states come from its thread.


def _time_based(**kwargs):
    return TimeBasedCover(id="c1", restored_state={"position": 0}, **kwargs)


def _venetian(**kwargs):
    return VenetianCover(id="c2", tilt_duration=TimePeriod(milliseconds=50),
                         actuator_activation_duration=TimePeriod(milliseconds=0),
                         restored_state={"position": 0, "tilt": 0}, **kwargs)


async def _moved(client, cover) -> list[dict]:
    """The states a client hears until the cover stands still, drained often since states coalesce."""
    heard = []
    while cover._movement_thread.is_alive():
        cover._last_update_time = 0  # the next poll sends the position, not only once a second
        await asyncio.sleep(0.01)
        heard += received(client)
    await asyncio.sleep(0.01)
    return heard + received(client)


@pytest.mark.parametrize(("name", "make"), [("cover", _time_based), ("cover_tilt", _venetian)])
async def test_every_state_of_a_cover_s_move_carries_the_cause_of_the_command_that_moves_it(bus, name, make):
    bus.announce(name)
    relays = [MagicMock(async_send_state=AsyncMock()) for _ in range(2)]
    # Not the state a cover sends half a second after it starts: it is no move's.
    with patch.object(asyncio.get_running_loop(), "call_soon_threadsafe"):
        cover = make(open_relay=relays[0], close_relay=relays[1], state_save=MagicMock(), event_bus=MagicMock(),
                     message_bus=bus.composite, topic_prefix=PREFIX,
                     open_time=TimePeriod(milliseconds=200), close_time=TimePeriod(milliseconds=200))
    cover.send_state(cover.state, cover.json_position)
    client = bus.connect()
    received(client)

    with caused("input", id="in1"):
        press = current()
        await cover.open()
    opened = await _moved(client, cover)

    with caused("input", id="in1"):
        await cover.close()
    await asyncio.sleep(0.05)
    received(client)
    with caused("panel"):
        panel = current()
        await cover.stop()
    stopped = await _moved(client, cover)

    await cover.close()
    uncaused = await _moved(client, cover)

    assert len(opened) >= 3 and opened[-1]["state"]["position"] == 100
    assert [m.get("cause") for m in opened] == [press] * len(opened)
    assert stopped and [m.get("cause") for m in stopped] == [panel] * len(stopped)
    assert len(uncaused) >= 3 and uncaused[-1]["state"]["position"] == 0
    assert all("cause" not in m for m in uncaused)


# What outlives a command does not keep its cause.


def _energy(bus, events, output) -> VirtualEnergySensor:
    """A 100 W energy sensor on ``output``, told of its changes as SensorManager tells it."""
    sensor = VirtualEnergySensor(id="heater", name="Heater", output=output, message_bus=bus.composite,
                                 event_bus=events, loop=asyncio.get_running_loop(), topic_prefix=PREFIX,
                                 sensor_type="power", power_usage=100.0)
    sensor._sending.set()
    events.add_event_listener(event_type="output", entity_id=output.id, listener_id="virtual_energy_heater",
                              target=lambda event: SensorManager._on_output_state_change(None, event, sensor))
    return sensor


async def _pressed_with_energy(bus, **relay_kwargs):
    """in1 toggles out1, which has an energy sensor, on a running event bus; the press is handled."""
    events = EventBus(loop=asyncio.get_running_loop())
    relay = Relay(bus, event_bus=events, **relay_kwargs)
    sensor = _energy(bus, events, relay)
    inputs = _inputs(_manager(bus, relay), Button({"single": [TOGGLE_OUT1]}))
    events.add_event_listener(event_type="input", entity_id="", listener_id="input_manager",
                              target=inputs.handle_input_event)
    await events.start()
    events.trigger_event(_press())
    await _settled(events)
    return events, sensor


async def test_nothing_a_handled_press_leaves_running_keeps_its_cause(bus):
    bus.announce("switch_output")
    events, sensor = await _pressed_with_energy(bus, momentary_turn_on=TimePeriod(seconds=30))
    try:
        assert sensor._virtual_sensors_task is not None  # the press left the energy readings running
        mine = asyncio.current_task()
        kept = {task.get_name(): task.get_context().get(cause._cause) for task in asyncio.all_tasks() if task is not mine}
        # Timers armed by the press run later in the context they were armed in.
        loop = asyncio.get_running_loop()
        assert loop._scheduled  # the momentary turn-off is waiting
        kept.update({f"timer {handle._callback!r}": handle._context.get(cause._cause) for handle in loop._scheduled})
    finally:
        sensor.stop_tracking()
        await events.stop()

    assert {name: c for name, c in kept.items() if c is not None} == {}


async def test_the_energy_readings_of_an_output_a_press_switched_on_have_no_cause(bus):
    bus.announce("switch_output")
    bus.announce("energy")
    client = bus.connect()
    received(client)
    events, sensor = await _pressed_with_energy(bus)
    try:
        states = {m["entity"]: m for m in received(client) if m["type"] == "state"}
    finally:
        sensor.stop_tracking()
        await events.stop()

    assert states[bus.entity_id("switch_output")]["cause"]["kind"] == "input"
    energy = states[bus.entity_id("energy")]
    assert energy["state"]["value"] == 100.0 and "cause" not in energy


async def test_a_device_connection_opened_inside_a_cause_runs_with_none(monkeypatch):
    from boneio.core.remote import esphome

    seen = []

    class Reconnecting:
        def __init__(self, **kwargs):
            pass

        async def start(self):
            seen.append(current())
            # A report from the device, later: delivered in the context the connection started in.
            asyncio.get_running_loop().call_later(0.01, lambda: seen.append(current()))

    monkeypatch.setattr(esphome, "ESPHOME_API_AVAILABLE", True)
    monkeypatch.setattr(esphome, "APIClient", lambda **kwargs: object(), raising=False)
    monkeypatch.setattr(esphome, "ReconnectLogic", Reconnecting, raising=False)
    device = esphome.ESPHomeRemoteDevice(id="esp1", name="ESP", host="192.0.2.9")

    with caused("input", id="in1"):
        await device.start_connection()
    await asyncio.sleep(0.05)

    assert seen == [None, None]


# One hold, one cause.


async def test_a_hold_s_repeats_carry_the_cause_of_its_first_long_press(bus):
    client = _connected(bus)
    repeat = {**TOGGLE_OUT1, "repeat": True, "repeat_interval": 500}
    inputs = _inputs(_manager(bus, Relay(bus)), Button({"long": [repeat], "single": [TOGGLE_OUT1]}))

    async def press(click_type, duration=None):
        await inputs.handle_input_event(_press(click_type, duration=duration))
        await asyncio.sleep(0.01)
        return received(client)

    event, first = await press("long", 0.6)
    (repeated,) = await press("long", 1.6)  # the hold goes on: no event of its own in the default mode
    single, after = await press("single")
    next_hold, _ = await press("long", 0.6)

    assert repeated["state"] != first["state"]
    assert first["cause"]["seq"] == repeated["cause"]["seq"] == event["seq"]
    assert single["seq"] != event["seq"] and after["cause"]["seq"] == single["seq"]
    assert next_hold["seq"] not in (event["seq"], single["seq"])

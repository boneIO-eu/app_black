"""What started a change, as the state and event messages of the native API name it."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

from boneio.components.output.basic import BasicOutput
from boneio.const import INPUT, INPUT_SENSOR, OFF, ON
from boneio.core.cause import current
from boneio.core.events.bus import EventBus
from boneio.core.manager.inputs import InputManager
from boneio.core.manager.manager import Manager
from boneio.models import InputState
from boneio.models.events import InputEvent

from .conftest import received

PREFIX = "boneio/blk_test01"
TOGGLE_OUT1 = {"action": "output", "pin": "out1", "action_to_execute": "async_toggle"}


class Relay(BasicOutput):
    """An output with no hardware: its pin is its state."""

    def __init__(self, bus, **kwargs):
        super().__init__(id="out1", event_bus=MagicMock(), topic_prefix=PREFIX, message_bus=bus.composite, **kwargs)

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
    inputs._muted_until = {}
    return inputs


def _press(click_type: str = "single", input_id: str = "in1", publish_only: bool = False) -> InputEvent:
    state = InputState(name=input_id, state=click_type, type=INPUT, pin="P8_30", timestamp=0.0,
                       boneio_input=input_id, area=None)
    return InputEvent(entity_id=input_id, click_type=click_type, duration=None, state=state,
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

"""Contracts between device events and the WebSocket API."""

from dataclasses import fields
from typing import get_args
from unittest.mock import AsyncMock, Mock

import pytest

from boneio.core.cause import caused
from boneio.models import control, state
from boneio.webui.websocket_manager import WebSocketManager, _PANEL_EVENTS


def test_control_models_match_the_panel_fields():
    assert set(_PANEL_EVENTS) == set(get_args(control.ControlEvent))
    for internal, panel in _PANEL_EVENTS.items():
        assert internal.event_type == panel.model_fields["event_type"].default
        assert {f.name for f in fields(internal)} | {"event_type"} == set(panel.model_fields)
        snapshot = next(f.type for f in fields(internal) if f.name == "state")
        assert {f.name for f in fields(snapshot)} == set(panel.model_fields["state"].annotation.model_fields)


def test_input_actions_require_a_valid_click_and_publish_flag():
    state = control.InputState(
        name="Button", state="on", type="event", pin="P8_7", timestamp=0, boneio_input="IN_01"
    )
    with pytest.raises(ValueError):
        control.InputEvent(entity_id="IN_01", state=state, click_type="unknown")
    with pytest.raises(TypeError):
        control.InputEvent(entity_id="IN_01", state=state, publish_only="false")
    with pytest.raises(TypeError):
        control.InputEvent(entity_id="IN_01", state={})


_COVER = {"id": "c", "name": "c", "state": "open", "current_operation": "idle", "kind": "time"}
_OUTPUT = {"id": "o", "name": "o", "state": "ON", "type": "light", "expander_id": None, "pin": "3"}
_SENSOR = {"id": "s", "name": "s", "state": 1, "unit": None, "timestamp": 1}


@pytest.mark.parametrize("model, values", [
    ("CoverState", _COVER | {"position": None}),
    ("CoverState", _COVER | {"position": 54.5}),
    ("CoverState", _COVER | {"position": 1, "tilt": None}),
    ("OutputState", _OUTPUT | {"name": None}),
    ("OutputState", _OUTPUT | {"pin": 3}),
    ("OutputState", _OUTPUT | {"brightness": 1.5}),
    ("GroupState", {"id": "g", "name": "g", "state": None, "type": "switch"}),
    ("SensorState", _SENSOR | {"name": None}),
    ("SensorState", _SENSOR | {"state": []}),
    ("HostSensorState", {"id": "h", "name": "h", "state": 1}),
])
def test_a_wrong_value_is_refused_where_the_state_is_built(model, values):
    """Same refusals as the panel's model, which only runs with a panel open."""
    with pytest.raises(ValueError):
        getattr(state, model)(**values)
    with pytest.raises((TypeError, ValueError)):
        getattr(control, model)(**values)


def test_a_computed_position_becomes_a_whole_number():
    position = control.CoverState(**_COVER, position=54.0).position
    assert (position, type(position)) == (54, int)


async def test_live_events_keep_both_clicks_and_exclude_private_cause():
    manager = WebSocketManager()
    connection = Mock()
    manager.active_connections.append(connection)
    manager._send_one = AsyncMock(return_value=None)
    state = control.InputState(
        name="Button", state="on", type="event", pin="CAN", timestamp=1, boneio_input="IN_01", remote=True
    )
    click = control.InputEvent(entity_id="IN_01", click_type="single", state=state, publish_only=True)
    await manager.broadcast_state(click)
    await manager.broadcast_state(click)
    groups = []
    with caused("input", id="IN_01"):
        output = control.OutputEvent(
            entity_id="O",
            state=control.OutputState(
                id="O", name="Relay", state="on", type="switch", expander_id=None, pin=None,
                interlock_groups=groups,
            ),
        )
    groups.append("new")
    assert output.cause["id"] == "IN_01"
    await manager.broadcast_state(output)
    await manager._senders[connection]
    first, second, last = [call.args[1] for call in manager._send_one.await_args_list]
    assert first == second
    assert first["state"]["remote"] and first["publish_only"] and first["click_type"] == "single"
    assert last["state"]["interlock_groups"] == []
    assert "cause" not in last


def test_snapshot_payloads_match_the_public_models():
    from dataclasses import asdict

    common = dict(id="x", name="Example", state="on")
    events = [
        control.CoverEvent(entity_id="x", state=control.CoverState(
            **common, position=50, current_operation="idle", kind="blind", members=["a", "b"], available=False,
        )),
        control.GroupEvent(entity_id="x", state=control.GroupState(**common, type="switch")),
        control.HostEvent(entity_id="x", state=control.HostSensorState(**common)),
        control.SensorEvent(entity_id="x", state=control.SensorState(
            **common, unit=None, timestamp=0, attributes={"online": True},
        )),
    ]
    for event in events:
        panel = _PANEL_EVENTS[type(event)]
        expected = panel(entity_id=event.entity_id, state=asdict(event.state))
        assert panel.model_validate(event, from_attributes=True).model_dump() == expected.model_dump()

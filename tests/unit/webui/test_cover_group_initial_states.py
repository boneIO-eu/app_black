"""A connecting panel gets the cover groups, and a reload sends them again."""

from unittest.mock import AsyncMock, MagicMock

from starlette.websockets import WebSocketState

from boneio.components.cover.group import CoverGroup
from boneio.webui.app import send_initial_states
from tests.unit.core.test_cover_group import member


def make_group(members):
    return CoverGroup(
        id="g", name="G", members=list(members), event_bus=MagicMock(), resolve=members.get,
        run_command=AsyncMock(), topic_prefix="boneio", message_bus=MagicMock(), area="salon",
    )


async def dump(groups, alarms=()):
    snapshot = MagicMock()
    snapshot.alarms_message.return_value = {"event_type": "controller_alarms", "alarms": list(alarms)}
    snapshot._startup_complete = True
    snapshot.inputs.get_inputs_list.return_value = []
    snapshot.outputs.get_all_outputs.return_value = {}
    snapshot.outputs.get_all_output_groups.return_value = {}
    snapshot.covers.get_all_covers.return_value = {}
    snapshot.covers.get_all_cover_groups.return_value = groups
    snapshot.virtual_switches.all.return_value = []
    snapshot.modbus.get_all_coordinators.return_value = {}
    sent = []
    websocket = MagicMock()
    websocket.application_state = WebSocketState.CONNECTED

    async def send_json(payload):
        sent.append(payload)

    websocket.send_json = send_json
    assert await send_initial_states(websocket, snapshot) is True
    return sent


async def test_dump_sends_group_state_with_members_and_tilt_before_states_sent():
    group = make_group({"a": member(40, tilt=20, kind="venetian"), "b": member(60, tilt=40, kind="venetian")})
    sent = await dump({"g": group})
    states = [p for p in sent if p.get("state", {}).get("id") == "g"]
    assert len(states) == 1
    state = states[0]["state"]
    assert state["members"] == ["a", "b"] and state["kind"] == "venetian"
    assert state["position"] == 50 and state["tilt"] == 30 and state["area"] == "salon"
    assert sent.index(states[0]) < sent.index({"event_type": "states_sent"})


async def test_dump_tells_the_controllers_alarms_also_that_there_are_none():
    """A panel that was away when an alarm ended would show it for good."""
    for alarms in ([], [{"id": "supply_alert"}]):
        assert {"event_type": "controller_alarms", "alarms": alarms} in await dump({}, alarms)


async def test_dump_sends_unavailable_group_at_its_members_last_position():
    group = make_group({"a": member(40, available=False), "b": member(60, available=False)})
    sent = await dump({"g": group})
    (state,) = [p["state"] for p in sent if p.get("state", {}).get("id") == "g"]
    assert state["available"] is False and state["position"] == 50 and state["current_operation"] == "idle"


async def test_busy_snapshot_lets_pending_callbacks_run_before_completion(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from boneio.webui import app as panel

    # Simulate a slow controller without making the test sleep.
    times = iter((0.0, 0.001, 0.04, 0.041))
    clock = SimpleNamespace(time=lambda: next(times, 0.042))
    monkeypatch.setattr(panel, "asyncio", SimpleNamespace(get_running_loop=lambda: clock, sleep=asyncio.sleep))
    group = make_group({"a": member(40)})
    seen = []
    asyncio.get_running_loop().call_soon(seen.append, "timer")
    result = await dump({"a": group, "b": group})
    assert seen == ["timer"]
    assert result[-1] == {"event_type": "states_sent"}

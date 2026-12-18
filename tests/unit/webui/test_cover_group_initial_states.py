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


async def dump(groups):
    snapshot = MagicMock()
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


async def test_dump_sends_unavailable_group_at_its_members_last_position():
    group = make_group({"a": member(40, available=False), "b": member(60, available=False)})
    sent = await dump({"g": group})
    (state,) = [p["state"] for p in sent if p.get("state", {}).get("id") == "g"]
    assert state["available"] is False and state["position"] == 50 and state["current_operation"] == "idle"

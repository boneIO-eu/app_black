"""CoverGroup: shared state of several covers and fan-out of commands."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from boneio.components.cover.group import CoverGroup
from boneio.const import CLOSING, IDLE, OPENING


def member(position=0, tilt=0, kind="time", op=IDLE, available=True):
    return SimpleNamespace(
        position=position,
        tilt_position=tilt,
        kind=kind,
        current_operation=op,
        is_open=position > 0,
        available=available,
    )


def make(members, **kw):
    objs = dict(members)
    bus = MagicMock()
    run = AsyncMock()
    group = CoverGroup(
        id="g",
        name="G",
        members=list(objs),
        event_bus=bus,
        resolve=objs.get,
        run_command=run,
        topic_prefix="boneio",
        message_bus=MagicMock(),
        **kw,
    )
    return group, objs, run, bus


def test_position_is_rounded_mean():
    assert make({"a": member(0), "b": member(50), "c": member(100)})[0].position == 50
    assert make({"a": member(0), "b": member(33)})[0].position == 17


def test_unavailable_member_ignored():
    g = make({"a": member(50), "b": member(0, available=False)})[0]
    assert g.position == 50
    assert g.available is True


def test_all_unavailable_group_unavailable():
    g = make({"a": member(available=False)})[0]
    assert g.available is False


def test_tilt_only_when_all_venetian():
    g = make({"a": member(kind="venetian"), "b": member(kind="time")})[0]
    assert g.has_tilt is False
    assert g.kind == "time"
    g = make({"a": member(kind="venetian"), "b": member(kind="venetian", tilt=40)})[0]
    assert g.has_tilt is True
    assert g.kind == "venetian"
    assert g.json_position == {"position": 0, "tilt": 20}


def test_unresolved_member_is_skipped_then_counted():
    objs = {"a": member(100)}
    g = CoverGroup(
        id="g", name="G", members=["a", "b"], event_bus=MagicMock(), resolve=objs.get,
        run_command=AsyncMock(), topic_prefix="boneio", message_bus=MagicMock(),
    )
    assert g.position == 100
    objs["b"] = member(0)
    g.recompute()
    assert g.position == 50


def test_operation_majority_and_tie():
    g = make({"a": member(op=OPENING), "b": member(op=OPENING), "c": member(op=CLOSING)})[0]
    assert g.current_operation == OPENING
    g = make({"a": member(op=OPENING), "b": member(op=CLOSING)})[0]
    assert g.current_operation == OPENING
    assert make({"a": member(op=CLOSING), "b": member()})[0].current_operation == CLOSING
    assert make({"a": member()})[0].current_operation == IDLE


def test_run_sends_to_available_only_and_survives_error():
    a, b, c = member(), member(), member(available=False)
    g, _, run, _ = make({"a": a, "b": b, "c": c})
    run.side_effect = [RuntimeError("boom"), None]
    asyncio.run(g.run("OPEN", {"x": 1}))
    assert [call.args[0] for call in run.call_args_list] == [a, b]
    assert run.call_args.args[1:] == ("OPEN", {"x": 1}, None)


def test_toggle_from_group_state():
    g, objs, run, _ = make({"a": member(40)})
    asyncio.run(g.toggle())
    assert run.call_args.args[1] == "CLOSE"
    objs["a"].position = 0
    g.recompute()
    asyncio.run(g.toggle())
    assert run.call_args.args[1] == "OPEN"
    objs["a"].current_operation = OPENING
    g.recompute()
    asyncio.run(g.toggle())
    assert run.call_args.args[1] == "STOP"


def test_tilt_refused_for_mixed_group():
    g, _, run, _ = make({"a": member(kind="venetian"), "b": member()})
    asyncio.run(g.set_tilt(30))
    asyncio.run(g.tilt_open())
    run.assert_not_called()


def test_restore_tilt_passed_to_members():
    g, _, run, _ = make({"a": member()})
    asyncio.run(g.run("OPEN", None, True))
    assert run.call_args.args[3] is True
    asyncio.run(g.open())
    assert run.call_args.args[3] is None
    asyncio.run(g.set_cover_position(30))
    assert run.call_args.args[1:] == ("SET_POSITION", {"position": 30}, None)


def test_on_tilt_change_called_when_capability_flips():
    changed = MagicMock()
    g, objs, _, _ = make({"a": member(kind="venetian")}, on_tilt_change=changed)
    g.recompute()
    changed.assert_not_called()
    objs["a"].kind = "time"
    g.recompute()
    changed.assert_called_once()


def test_state_event_carries_members():
    g, objs, _, bus = make({"a": member(10)})
    g.recompute()
    event = bus.trigger_event.call_args.args[0]
    assert event.state.members == ["a"]
    assert event.state.position == 10
    bus.trigger_event.reset_mock()
    g.recompute()
    bus.trigger_event.assert_not_called()
    objs["a"].position = 20
    g.recompute()
    bus.trigger_event.assert_called_once()


def _actions(run):
    return [(c.args[1], c.args[2], c.args[3]) for c in run.call_args_list]


def test_run_toggle_uses_group_state():
    g, _, run, _ = make({"a": member(0), "b": member(100)})
    asyncio.run(g.run("TOGGLE", None, True))
    assert _actions(run) == [("CLOSE", {}, True)] * 2


def test_run_toggle_open_and_close():
    g, objs, run, _ = make({"a": member(0), "b": member(100)})
    asyncio.run(g.run("TOGGLE_OPEN", None, False))
    asyncio.run(g.run("TOGGLE_CLOSE", None, True))
    assert _actions(run) == [("OPEN", {}, False)] * 2 + [("CLOSE", {}, True)] * 2
    run.reset_mock()
    objs["a"].current_operation = CLOSING
    g.recompute()
    asyncio.run(g.run("TOGGLE_OPEN", None, True))
    assert _actions(run) == [("STOP", {}, True)] * 2


def test_run_smart_toggle_uses_group_position():
    g, _, run, _ = make({"a": member(0), "b": member(100)})
    asyncio.run(g.run("SMART_TOGGLE", {"always_open_till": 50}, True))
    assert _actions(run) == [("OPEN", {}, True)] * 2
    run.reset_mock()
    g._last_operation = OPENING  # above the threshold, last move was up -> close
    asyncio.run(g.run("SMART_TOGGLE", {"always_open_till": 40}, None))
    assert _actions(run) == [("CLOSE", {}, None)] * 2

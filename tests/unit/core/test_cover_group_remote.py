"""Cover groups with a real RemoteCoverOutput member: tilt capability, tilt mean, availability."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from boneio.components.cover.group import CoverGroup
from boneio.components.cover.remote import RemoteCoverOutput
from boneio.const import CLOSING, IDLE
from boneio.core.events import EventBus
from tests.unit.core.test_cover_group import member


def remote(bus, id="r", **kw):
    return RemoteCoverOutput(
        id=id, name=id, device_id="dev", cover_id=id, remote_source="esphome_api",
        event_bus=bus, message_bus=MagicMock(), topic_prefix="boneio", **kw,
    )


def device(entries, attr="covers"):
    return SimpleNamespace(**{attr: entries}, register_cover_callback=MagicMock(), _cover_states={})


def group_of(bus, objs):
    return CoverGroup(
        id="g", name="G", members=list(objs), event_bus=bus, resolve=objs.get, run_command=AsyncMock(),
        topic_prefix="boneio", message_bus=MagicMock(),
    )


def test_remote_member_with_discovered_tilt_makes_a_tilting_group():
    bus = EventBus(loop=MagicMock())
    r = remote(bus)
    r._device_manager = device([{"id": "r", "supports_tilt": True}])
    r._register_state_callback()
    assert r.supports_tilt is True
    g = group_of(bus, {"r": r, "v": member(kind="venetian")})
    assert g.has_tilt and g.kind == "venetian"


def test_remote_member_without_tilt_keeps_the_group_without():
    bus = EventBus(loop=MagicMock())
    r = remote(bus)
    r._device_manager = device([{"id": "r", "supports_tilt": False}])
    r._register_state_callback()
    assert group_of(bus, {"r": r, "v": member(kind="venetian")}).has_tilt is False


def test_kind_in_the_device_entry_is_used_when_supports_tilt_is_absent():
    bus = EventBus(loop=MagicMock())
    r = remote(bus)
    r._device_manager = device([{"id": "r", "kind": "venetian"}], attr="_covers_list")
    r._register_state_callback()
    assert r.supports_tilt is True


def test_a_tilt_in_the_state_does_not_make_a_roller_tilt():
    # ESPHome sends tilt 0.0 for every cover, slats or not.
    bus = EventBus(loop=MagicMock())
    r = remote(bus)
    r._device_manager = device([{"id": "r", "supports_tilt": False}])
    r._register_state_callback()
    r.on_remote_state_change({"position": 1.0, "tilt": 0.0, "current_operation": 0})
    assert r.supports_tilt is False
    assert group_of(bus, {"r": r, "s": remote(bus, id="s")}).has_tilt is False


def test_can_entry_says_tilt_under_its_own_key():
    bus = EventBus(loop=MagicMock())
    r = remote(bus)
    r._device_manager = device([{"id": "r", "name": "R", "tilt": True}])
    assert r.supports_tilt is True
    r._device_manager = device([{"id": "r", "name": "R", "tilt": False}])
    assert r.supports_tilt is False


def test_a_device_described_after_startup_is_picked_up():
    bus = EventBus(loop=MagicMock())
    r = remote(bus)
    r._device_manager = device([])
    r._register_state_callback()
    assert r.supports_tilt is False
    r._device_manager.covers.append({"id": "r", "tilt": True})
    assert r.supports_tilt is True


def test_zigbee_cover_tilts_when_its_entity_has_the_tilt_feature():
    bus = EventBus(loop=MagicMock())
    r = remote(bus)
    entities = {"r": SimpleNamespace(features=("position", "tilt"))}
    r._device_manager = SimpleNamespace(entity=entities.get, covers=[])
    assert r.supports_tilt is True
    entities["r"] = SimpleNamespace(features=("position",))
    assert r.supports_tilt is False


def test_group_tilt_is_the_mean_over_members_and_remote_members_included():
    bus = EventBus(loop=MagicMock())
    r = remote(bus, supports_tilt=True)
    r.on_remote_state_change({"position": 1.0, "tilt": 0.6, "current_operation": 0})
    g = group_of(bus, {"r": r, "v": member(100, tilt=20, kind="venetian")})
    assert g.tilt_position == 40
    assert g.json_position == {"position": 100, "tilt": 40}


def test_remote_going_offline_recomputes_its_group():
    bus = EventBus(loop=MagicMock())
    r = remote(bus)
    r.on_remote_state_change({"position": 0.5, "current_operation": 2})
    still = member(0)
    g = group_of(bus, {"r": r, "s": still})
    sent = []
    g.send_state = lambda state, pos: sent.append(state)
    g.recompute()
    assert g.current_operation == CLOSING and sent[-1] == CLOSING
    events = []
    bus.trigger_event = events.append
    r.on_device_availability_change(False)
    assert [e.entity_id for e in events] == ["r"]
    assert events[-1].state.available is False
    assert "g" in bus._event_listeners["cover"]["r"]  # the group listens for exactly this event
    g.recompute()
    assert g.current_operation == IDLE
    assert sent[-1] != CLOSING
    r.on_device_availability_change(False)
    assert len(events) == 1


def test_coming_online_before_any_state_tells_it_with_an_unknown_state():
    bus = EventBus(loop=MagicMock())
    r = remote(bus)
    events = []
    bus.trigger_event = events.append
    r.on_device_availability_change(True)
    assert r.available is True
    # Told, as no state may follow; never as a closed cover.
    [event] = events
    assert (event.state.available, event.state.state, event.state.timestamp) == (True, "unknown", 0)

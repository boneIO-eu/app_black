"""A remote cover is a motor: a command goes now or not at all, STOP always goes, and no state outlives its reason."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from boneio.const import IDLE, OPEN, OPENING, UNKNOWN
from boneio.core.discovery import BlackDiscoveryPublisher
from boneio.core.manager.action_conditions import _StateCondition
from boneio.core.messaging import mqtt as mqtt_bus
from boneio.core.messaging.composite import CompositeMessageBus
from boneio.core.messaging.local import LocalMessageBus
from boneio.core.native_api.entities import Field, _value
from boneio.core.remote import esphome
from boneio.core.remote import mqtt as mqtt_device
from boneio.core.utils import conditions
from tests.unit.core.test_remote_cover_mqtt import (  # noqa: F401
    PEER,
    POS_TOPIC,
    STATE_TOPIC,
    broker,
    config,
    controller,
    entry,
    here,
    shown,
    start,
)
from tests.unit.webui.test_remote_cover_card import esp, house, mqtt, post

ONLINE_TOPIC = f"{PEER}/state"
OPEN_URL = "/api/covers/far_blind/action"
GROUP = [{"id": "all", "covers": ["far_blind"], "name": "All"}]
HA_STATE = "boneio/blk_here/cover/all/state"


def commands(broker) -> list:  # noqa: F811
    return [(topic, payload) for topic, payload in broker.sent if topic.startswith(f"{PEER}/cmd/")]


async def ticks(broker) -> None:  # noqa: F811
    for _ in range(5):
        await asyncio.sleep(0)
        await broker.settle()


# ── nothing late ─────────────────────────────────────────────────────────


async def test_a_command_without_a_connection_is_refused_and_never_sent(broker, caplog):  # noqa: F811
    client = broker.client("boneio/blk_here")
    bus = CompositeMessageBus()
    bus.add_bus(client)
    bus.add_bus(MagicMock(state=True, broker_connected=None, send_command=MagicMock(return_value=False)))  # Loxone is up
    manager = controller(config(cover_group=GROUP), bus)
    await start(manager)
    cover = manager.covers.get_cover("far_blind")
    assert cover.available is True  # the peer may be there; this controller cannot tell

    caplog.set_level(logging.WARNING)
    assert await post(manager, OPEN_URL, {"action": "open"}) == 500
    assert await post(manager, "/api/covers/far_blind/set_position", {"position": 30}) == 500
    assert await post(manager, "/api/covers/all/action", {"action": "open"}) == 500
    assert await manager.run_cover_command(cover, "CLOSE") is False
    assert len([r for r in caplog.records if "no connection to the MQTT broker" in r.getMessage()]) == 1

    await broker.connect(client)
    await ticks(broker)
    assert commands(broker) == []
    assert await post(manager, OPEN_URL, {"action": "open"}) == 200
    await ticks(broker)
    assert commands(broker) == [(f"{PEER}/cmd/cover/blind/set", "OPEN")]


async def test_a_command_that_waited_behind_a_broken_connection_is_dropped(broker, here, monkeypatch):  # noqa: F811
    now = [100.0]
    monkeypatch.setattr(mqtt_bus, "monotonic", lambda: now[0])
    manager = controller(config(), here)
    await start(manager)
    release = asyncio.Event()
    publish = here.publish

    async def hanging(**message):
        await release.wait()
        await publish(**message)

    here.publish = hanging
    here.send_message("some/state", "1")  # the broker does not take this one
    await asyncio.sleep(0)
    assert await post(manager, OPEN_URL, {"action": "open"}) == 200  # nobody knows yet
    now[0] += 60
    release.set()
    await ticks(broker)
    assert ("some/state", "1") in broker.sent and commands(broker) == []


async def test_a_stop_that_waited_still_goes_out(broker, here, monkeypatch):  # noqa: F811
    """It starts nothing, however late."""
    now = [100.0]
    monkeypatch.setattr(mqtt_bus, "monotonic", lambda: now[0])
    manager = controller(config(), here)
    await start(manager)
    release, publish = asyncio.Event(), here.publish

    async def hanging(**message):
        await release.wait()
        await publish(**message)

    here.publish = hanging
    here.send_message("some/state", "1")
    await asyncio.sleep(0)
    for action in ("close", "stop"):
        assert await post(manager, OPEN_URL, {"action": action}) == 200
    now[0] += 60
    release.set()
    await ticks(broker)
    assert commands(broker) == [(f"{PEER}/cmd/cover/blind/set", "STOP")]


async def test_a_full_queue_refuses_a_command(broker, here):  # noqa: F811
    manager = controller(config(), here)
    await start(manager)
    here.publish_queue.full = lambda: True
    assert await post(manager, OPEN_URL, {"action": "open"}) == 500


async def test_without_mqtt_the_cover_is_not_available_and_takes_nothing():
    bus = CompositeMessageBus()
    bus.add_bus(LocalMessageBus())
    manager = controller(config(), bus)
    await start(manager)
    assert manager.covers.get_cover("far_blind").available is False
    assert await post(manager, OPEN_URL, {"action": "open"}) == 500


# ── a late will, and STOP ────────────────────────────────────────────────


async def test_the_will_of_the_session_before_does_not_make_a_peer_that_is_back_unavailable(broker, here):  # noqa: F811
    manager = controller(config(cover_group=GROUP), here)
    await start(manager)
    cover = manager.covers.get_cover("far_blind")
    await broker.publish(ONLINE_TOPIC, "online", retain=True)
    await broker.publish(STATE_TOPIC, "closing", retain=True)
    manager.heard.clear()
    await broker.publish(ONLINE_TOPIC, "offline")
    await ticks(broker)
    assert cover.available is True and cover.current_operation == "closing"
    assert all(event.state.available for event in manager.heard)  # not even for a moment


async def test_a_clean_stop_soon_after_the_start_is_believed(broker, here):  # noqa: F811
    manager = controller(config(), here)
    await start(manager)
    await broker.publish(ONLINE_TOPIC, "online", retain=True)
    await broker.publish(ONLINE_TOPIC, "offline", retain=True)
    await ticks(broker)
    assert manager.covers.get_cover("far_blind").available is False


async def test_a_will_after_a_power_cut_of_both_is_asked_about(broker, here, monkeypatch):  # noqa: F811
    """The peer was back first: this controller hears only its kept "online", then the will of its old session."""
    monkeypatch.setattr(mqtt_device, "ANSWER_SECONDS", 0.01)
    broker.retained[ONLINE_TOPIC] = "online"
    manager = controller(config(), here)
    await start(manager)
    await broker.publish(ONLINE_TOPIC, "offline")
    await asyncio.sleep(0.05)
    assert manager.covers.get_cover("far_blind").available is True


async def test_a_will_long_after_the_start_is_believed(broker, here, monkeypatch):  # noqa: F811
    now = [1000.0]
    monkeypatch.setattr(mqtt_device, "monotonic", lambda: now[0])
    manager = controller(config(), here)
    await start(manager)
    await broker.publish(ONLINE_TOPIC, "online", retain=True)
    now[0] += 3600
    await broker.publish(ONLINE_TOPIC, "offline")
    assert manager.covers.get_cover("far_blind").available is False


async def test_offline_is_believed_when_the_broker_holds_nothing_about_it(broker, here, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mqtt_device, "ANSWER_SECONDS", 0.01)
    manager = controller(config(), here)
    await start(manager)
    await broker.publish(ONLINE_TOPIC, "online")
    await broker.publish(ONLINE_TOPIC, "offline")
    await asyncio.sleep(0.05)
    assert manager.covers.get_cover("far_blind").available is False


async def test_stop_of_a_group_goes_to_every_member_reachable_or_not(broker, here, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mqtt_device, "WILL_SECONDS", 0.0)
    cfg = config(entry(), entry("gate", "far_gate"), cover_group=[{"id": "all", "covers": ["far_blind", "far_gate"]}])
    manager = controller(cfg, here)
    await start(manager)
    group = manager.covers.get_cover_group("all")
    await broker.publish(ONLINE_TOPIC, "offline")
    await ticks(broker)
    assert group.available is False
    broker.sent.clear()
    assert await post(manager, "/api/covers/all/action", {"action": "close"}) == 500  # nobody to send it to
    assert await post(manager, "/api/covers/all/action", {"action": "stop"}) == 200
    await ticks(broker)
    assert commands(broker) == [(f"{PEER}/cmd/cover/{c}/set", "STOP") for c in ("blind", "gate")]
    assert await manager.run_cover_command(group, "CLOSE") is False
    assert await manager.run_cover_command(group, "STOP") is True


# ── the end of a movement ────────────────────────────────────────────────


async def test_a_movement_whose_end_was_missed_ends(broker, here, monkeypatch):  # noqa: F811
    """A 1.4 controller retains nothing: what it said while the broker was away is never said again."""
    monkeypatch.setitem(mqtt_device.SILENT_SECONDS, "boneio_black", 0.05)
    manager = controller(config(cover_group=GROUP), here)
    await start(manager)
    cover, group = manager.covers.get_cover("far_blind"), manager.covers.get_cover_group("all")
    await broker.publish(STATE_TOPIC, OPENING)
    await broker.publish(POS_TOPIC, '{"position": 40}')
    for _ in range(4):  # it says so every second while it moves
        await asyncio.sleep(0.03)
        await broker.publish(STATE_TOPIC, OPENING)
        assert cover.current_operation == OPENING
    broker.disconnect(here)
    await broker.connect(here)
    await asyncio.sleep(0.1)
    await ticks(broker)
    assert (cover.current_operation, cover.state, group.state) == (IDLE, OPEN, OPEN)
    broker.sent.clear()
    await group.toggle()
    await ticks(broker)
    assert commands(broker) == [(f"{PEER}/cmd/cover/blind/set", "CLOSE")]


async def test_a_gate_tells_only_changes_and_is_waited_for_longer(broker, here, monkeypatch):  # noqa: F811
    monkeypatch.setitem(mqtt_device.SILENT_SECONDS, "boneio_black", 0.01)
    manager = controller(config(), here)
    await start(manager)
    await broker.publish(STATE_TOPIC, "closed")
    await broker.publish(STATE_TOPIC, OPENING)  # no position with it
    await asyncio.sleep(0.05)
    assert manager.covers.get_cover("far_blind").current_operation == OPENING


async def test_no_timer_is_left_behind(broker, here, monkeypatch):  # noqa: F811
    monkeypatch.setitem(mqtt_device.SILENT_SECONDS, "boneio_black", 0.02)
    cfg = config()
    manager = controller(cfg, here)
    await start(manager)
    await broker.publish(POS_TOPIC, '{"position": 40}')
    await broker.publish(STATE_TOPIC, OPENING)
    old = manager.covers.get_cover("far_blind")
    cfg["remote_outputs"] = []
    await manager._reload_remote_outputs()
    count = len(manager.heard)
    await asyncio.sleep(0.05)
    assert len(manager.heard) == count and old.current_operation == OPENING


async def test_home_assistant_hears_that_a_group_stopped_at_an_unknown_position(broker, here):  # noqa: F811
    manager = controller(config(cover_group=GROUP), here)
    await start(manager)
    await ticks(broker)
    # Its MQTT cover takes the payload "None" for unknown, and as the end of a movement.
    assert broker.retained[HA_STATE] == "None"
    cover = manager.covers.get_cover("far_blind")
    for operation, state in ((1, OPENING), (0, "None")):
        cover.on_remote_state_change({"position": None, "current_operation": operation})
        await ticks(broker)
        assert broker.retained[HA_STATE] == state
    assert "boneio/blk_here/cover/all/pos" not in broker.retained
    assert manager.covers.get_cover_group("all").state == UNKNOWN
    # The same words reach Home Assistant over the native API, which knows no state then.
    field = Field("state", HA_STATE, None, "text", None)
    assert _value({}, field, broker.retained[HA_STATE]) is None


async def test_a_peer_s_group_that_says_none_is_unknown(broker, here):  # noqa: F811
    manager = controller(config(), here)
    await start(manager)
    await broker.publish(STATE_TOPIC, OPENING)
    await broker.publish(STATE_TOPIC, "None", retain=True)
    assert shown(manager.covers.get_cover("far_blind")) == (True, UNKNOWN, 0)


# ── conditions ───────────────────────────────────────────────────────────


async def test_an_unheard_cover_counts_as_closed_in_a_condition_and_the_log_says_so_once(broker, here, caplog):  # noqa: F811
    manager = controller(config(entry(), entry("gate", "far_gate"), cover_group=GROUP), here)
    await start(manager)
    conditions._taken_for_closed.clear()

    def holds(expected, entity_id="far_blind"):
        compiled = _StateCondition("cover", entity_id, expected).evaluate(manager._resolve_entity_state)
        plain = {"type": "state", "entity": "cover", "entity_id": entity_id, "state": expected}
        assert conditions._check_state_condition(plain, manager._resolve_entity_state) is compiled
        return compiled

    assert [holds("is_closed"), holds("is_open"), holds("is_closed"), holds("is_closed", "all")] == [True, False, True, True]
    said = [r.getMessage() for r in caplog.records if "taken for closed" in r.getMessage()]
    assert len(said) == 2 and "far_blind" in said[0] and "all" in said[1]
    await broker.publish(STATE_TOPIC, OPEN, retain=True)
    assert [holds("is_closed"), holds("is_open")] == [False, True]


# ── slats put back after a movement ──────────────────────────────────────


@pytest.fixture
def blind(monkeypatch):
    monkeypatch.setattr(esphome, "ESPHOME_API_AVAILABLE", True)
    far = esp(supports_tilt=True)
    manager, cover = house(far)
    far._cover_states["blind"] = {"position": 0.8, "tilt": 0.4, "current_operation": 0}
    return far, manager, cover


@pytest.mark.parametrize("path, body", [
    ("/api/covers/far/action", {"action": "open"}), ("/api/covers/far/action", {"action": "stop"}),
    ("/api/covers/far/set_position", {"position": 90}),
    ("/api/remote-devices/esp/cover/blind/action", {"action": "OPEN"})])
async def test_a_new_command_drops_the_slats_still_to_be_put_back(blind, path, body):
    far, manager, cover = blind
    await manager.run_cover_command(cover, "CLOSE", {}, True)
    restore = manager._pending_tilt_restores["esp:blind"]
    assert await post(manager, path, body) == 200
    await asyncio.wait([restore], timeout=1)
    assert restore.done() and manager._pending_tilt_restores == {}
    assert not any("tilt" in sent for sent in far.sent())


async def test_the_next_restore_can_be_dropped_too(blind):
    _, manager, cover = blind
    await manager.run_cover_command(cover, "CLOSE", {}, True)
    await asyncio.sleep(0)
    await manager.run_cover_command(cover, "OPEN", {}, True)
    second = manager._pending_tilt_restores["esp:blind"]
    await asyncio.sleep(0.01)  # the first has cleaned up after itself
    assert manager._pending_tilt_restores == {"esp:blind": second}
    await manager.run_cover_command(cover, "CLOSE")
    await asyncio.wait([second], timeout=1)
    assert second.done()


async def test_nothing_is_put_back_after_a_command_that_was_not_taken(blind):
    far, manager, cover = blind
    far.connect = AsyncMock(return_value=False)
    assert await manager.run_cover_command(cover, "CLOSE", {}, True) is False
    assert manager._pending_tilt_restores == {}


# ── the devices' own route ───────────────────────────────────────────────


@pytest.mark.parametrize("body, sent", [
    ({"action": "STOP", "position": 50}, ("set", "STOP")), ({"action": "OPEN", "tilt_position": 5}, ("set", "OPEN")),
    ({"action": "SET_POSITION", "position": 0}, ("pos", "0")), ({"action": "TILT", "tilt_position": 100}, ("tilt", "100"))])
async def test_a_value_goes_only_with_the_action_that_takes_it(body, sent):
    far = mqtt()
    manager, _ = house(far)
    assert await post(manager, "/api/remote-devices/peer/cover/blind/action", body) == 200
    assert far.sent() == [(f"boneio/peer/cmd/cover/blind/{sent[0]}", sent[1])]


@pytest.mark.parametrize("body", [
    {"action": "SET_POSITION", "position": 500}, {"action": "SET_POSITION", "position": -1},
    {"action": "TILT", "tilt_position": -5}, {"action": "TILT", "tilt_position": 101}])
async def test_a_value_out_of_range_is_refused(body):
    far = mqtt()
    manager, _ = house(far)
    assert await post(manager, "/api/remote-devices/peer/cover/blind/action", body) in (400, 422)
    assert far.sent() == []


# ── a save of remote_devices ─────────────────────────────────────────────


async def test_a_save_of_the_devices_forgets_nothing_that_was_known(broker, here):  # noqa: F811
    """A 1.4 controller retains nothing, so nobody would say it again."""
    manager = controller(config(cover_group=GROUP), here)
    await start(manager)
    await broker.publish(POS_TOPIC, '{"position": 40, "tilt": 10}')
    await ticks(broker)
    before = manager.covers.get_cover("far_blind")
    assert before.kind == "venetian"
    manager.publish_ha_discovery.reset_mock()
    manager.heard.clear()

    await manager._reload_remote_devices()
    await ticks(broker)
    cover = manager.covers.get_cover("far_blind")
    assert cover is not before
    assert (*shown(cover), cover.tilt, cover.kind) == (True, OPEN, 40, 10, "venetian")
    manager.publish_ha_discovery.assert_not_called()  # the group had slats all along
    assert {event.state.state for event in manager.heard} <= {OPEN}


async def test_what_a_peer_told_of_itself_is_there_after_a_save(broker, here):  # noqa: F811
    manager = controller(config(), here)
    await start(manager)
    peer_ = manager.remote_devices.get_device("blk_peer")
    manager.remote_devices.handle_discovery_message(
        f"{PEER}/discovery/covers", '[{"id": "blind", "name": "Blind", "kind": "venetian", "supports_tilt": true}]')
    manager.remote_devices.handle_discovery_message(f"{PEER}/discovery/outputs", '[{"id": "lamp", "name": "Lamp"}]')
    await manager._reload_remote_devices()
    again = manager.remote_devices.get_device("blk_peer")
    assert again is not peer_ and (again.covers, again.outputs) == (peer_.covers, peer_.outputs)
    assert manager.covers.get_cover("far_blind").kind == "venetian"


async def test_an_entry_moved_to_another_cover_takes_nothing_along(broker, here):  # noqa: F811
    cfg = config()
    manager = controller(cfg, here)
    await start(manager)
    await broker.publish(POS_TOPIC, '{"position": 40, "tilt": 10}')
    cfg["remote_outputs"] = [entry("gate")]
    await manager._reload_remote_devices()
    cover = manager.covers.get_cover("far_blind")
    assert (cover.state, cover.kind, cover.last_timestamp) == (UNKNOWN, "cover", 0)


# ── what other controllers are offered ───────────────────────────────────


async def test_covers_of_other_devices_are_not_offered_to_other_controllers(broker, here):  # noqa: F811
    manager = controller(config(), here)
    await start(manager)
    manager.covers._covers["own"] = SimpleNamespace(name="Own", kind="time")
    listed = BlackDiscoveryPublisher._build_covers(SimpleNamespace(_manager=manager))
    assert [cover["id"] for cover in listed] == ["own"]


async def test_a_remote_output_offered_to_another_controller_can_be_driven_from_there(broker, here):  # noqa: F811
    lamp = {"id": "far_lamp", "remote_source": "mqtt", "device_id": "blk_peer", "output_id": "lamp", "output_type": "switch"}
    manager = controller(config(lamp), here)
    await start(manager)
    manager._config_helper.cmd_topic_prefix = "boneio/blk_here/cmd/"
    manager._config_helper.ha_discovery_prefix = "homeassistant"
    manager._config_helper.receive_boneio_autodiscovery = False
    assert "far_lamp" in [o["id"] for o in BlackDiscoveryPublisher._build_outputs(SimpleNamespace(_manager=manager))]
    await manager.receive_message("boneio/blk_here/cmd/output/far_lamp/set", "ON")
    await ticks(broker)
    assert commands(broker) == [(f"{PEER}/cmd/output/lamp/set", "ON")]



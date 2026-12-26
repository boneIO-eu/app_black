"""Covers of another device over MQTT, from its topics to the cover and its group.

Both controllers are real MQTT clients on one in-memory broker, which keeps
retained messages and replays them on every subscribe. The other controller
publishes through its own cover objects, so its topics and payloads are the
real ones.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiomqtt import MqttError

from boneio.components.cover.time_based import TimeBasedCover
from boneio.components.cover.venetian import VenetianCover
from boneio.const import CLOSED, CLOSING, IDLE, OPEN, OPENING, UNKNOWN
from boneio.core.events import EventBus
from boneio.core.manager.action_conditions import _StateCondition
from boneio.core.manager.covers import CoverManager
from boneio.core.manager.manager import Manager
from boneio.core.manager.outputs import OutputManager
from boneio.core.manager.remote import RemoteDeviceManager
from boneio.core.manager.remote_input_registrar import RemoteInputRegistrar
from boneio.core.messaging.composite import CompositeMessageBus
from boneio.core.messaging.dispatch import topic_matches
from boneio.core.messaging.local import LocalMessageBus
from boneio.core.messaging.mqtt import MQTTClient
from boneio.core.utils import TimePeriod
from boneio.core.utils.conditions import _check_state_condition
from boneio.integration.interlock import SoftwareInterlockManager

PEER = "boneio/blk_peer"
STATE_TOPIC, POS_TOPIC = f"{PEER}/cover/blind/state", f"{PEER}/cover/blind/pos"


class Broker:
    """Retained messages, a replay on every subscribe, one copy per client and filter.

    A client publishes through its own queue, as it does in a session.
    """

    def __init__(self):
        self.retained: dict[str, str] = {}
        self.filters: dict[MQTTClient, set[str]] = {}
        self.sent: list[tuple[str, str]] = []
        self._queue: list[tuple[str, str, bool]] = []
        self._publishing: dict[MQTTClient, asyncio.Task] = {}

    def client(self, prefix: str) -> MQTTClient:
        helper = MagicMock(ha_discovery=False, ha_types=[], subscribe_topic=f"{prefix}/cmd/+/+/#", publish_own=True,
                           cmd_topic_prefix=f"{prefix}/cmd/", topic_prefix=prefix, receive_boneio_autodiscovery=False)
        client = MQTTClient(host="localhost", config_helper=helper, port=1883)

        async def subscribe(topics):
            if client not in self.filters:
                raise MqttError("not connected")
            for topic_filter in topics:
                self.filters[client].add(topic_filter)
                for topic, payload in list(self.retained.items()):
                    if topic_matches(topic, topic_filter):
                        await client.deliver(topic, payload, retained=True)

        async def unsubscribe(topics):
            if client not in self.filters:
                raise MqttError("not connected")
            self.filters[client] -= set(topics)

        async def publish(topic, payload="", retain=False, qos=0):
            self._queue.append((topic, payload, retain))

        client.subscribe, client.unsubscribe, client.publish = subscribe, unsubscribe, publish
        return client

    async def connect(self, client: MQTTClient) -> None:
        """A new session: what the client listens on is subscribed again, and what waited goes out."""
        self.filters[client] = set()
        client._connection_established = True
        client.publish_queue.set_connected(True)
        self._publishing[client] = asyncio.create_task(client._handle_publish())
        await client.subscribe(topics=list(client._mqtt_energy_listeners))

    def disconnect(self, client: MQTTClient) -> None:
        self.filters.pop(client, None)
        client._connection_established = False
        client.publish_queue.set_connected(False)
        self._publishing.pop(client).cancel()

    def close(self) -> None:
        for client in list(self._publishing):
            self.disconnect(client)

    async def publish(self, topic: str, payload: str, retain: bool = False) -> None:
        self._queue.append((topic, payload, retain))
        await self.settle()

    async def settle(self) -> None:
        while True:
            for client in list(self._publishing):
                await client.publish_queue.join()
            if not self._queue:
                return
            topic, payload, retain = self._queue.pop(0)
            self.sent.append((topic, payload))
            if retain:
                self.retained[topic] = payload
                if not payload:
                    del self.retained[topic]
            for client, filters in list(self.filters.items()):
                if any(topic_matches(topic, f) for f in filters):
                    await client.deliver(topic, payload)


def entry(cover_id: str = "blind", entry_id: str = "far_blind", device_id: str = "blk_peer", **more) -> dict:
    return {"id": entry_id, "remote_source": "mqtt", "device_id": device_id, "output_id": cover_id,
            "output_type": "cover", **more}


def device(device_id: str = "blk_peer", device_type: str = "boneio_black") -> dict:
    return {"id": device_id, "name": device_id, "protocol": "mqtt", "device_type": device_type}


def config(*entries: dict, devices: list[dict] | None = None, **more) -> dict:
    return {"remote_devices": devices or [device()], "remote_outputs": list(entries or [entry()]), **more}


def controller(cfg: dict, bus) -> Manager:
    """A manager with its real covers, remote devices, outputs and inputs, as built before any device."""
    manager = Manager.__new__(Manager)
    manager._pending_delayed_actions, manager._pending_tilt_restores = {}, {}
    manager._reload_reasons, manager._reloaded = {}, set()
    manager.sun = manager.canopen = None
    manager._event_bus, manager._message_bus = EventBus(loop=MagicMock()), bus
    manager.heard = []
    manager._event_bus.trigger_event = lambda event: (
        manager.heard.append(event),
        [asyncio.ensure_future(listener.target(event)) for listener in
         manager._event_bus._event_listeners.get("cover", {}).get(event.entity_id, {}).values()],
    )
    manager._topic_prefix = "boneio/blk_here"
    manager._config_helper = MagicMock(topic_prefix="boneio/blk_here", native_api_enabled=False)
    manager._config_helper.get_autodiscovery_topics_for_id.return_value = []
    manager._config_helper.get_config.return_value = cfg
    manager.publish_ha_discovery = MagicMock()
    outputs = manager.outputs = OutputManager.__new__(OutputManager)
    outputs._manager = manager
    outputs._outputs, outputs._configured_output_groups = {}, {}
    outputs._interlock_manager = SoftwareInterlockManager()
    outputs.rebind_dependents = lambda: []
    manager.covers = CoverManager(manager=manager, cover_config=[])
    manager.remote_devices = RemoteDeviceManager(message_bus=bus, remote_devices_config=cfg["remote_devices"])
    registrar = RemoteInputRegistrar(manager=manager)
    inputs: dict = {}
    manager.inputs = SimpleNamespace(
        _inputs=inputs, _remote_registrar=registrar, get_input=inputs.get,
        unregister_remote_inputs=lambda: registrar.unregister_all(inputs), _broadcast_all_input_states=lambda: None,
        register_remote_inputs=lambda devices, cfg, errors: registrar.register_all(inputs, devices, cfg, errors),
    )
    manager.register_remote_outputs()
    manager.covers._configure_cover_groups()
    return manager


async def start(manager: Manager) -> None:
    await manager.remote_devices.initialize(delay_seconds=0)
    await manager.register_remote_inputs()
    await asyncio.sleep(0)


def peer_cover(bus, cls=TimeBasedCover, cover_id="blind", position=0, ms=300, **more):
    relays = {}
    for name in ("open_relay", "close_relay"):
        relays[name] = MagicMock(id=name)
        relays[name].async_send_state = AsyncMock()
    return cls(id=cover_id, name=cover_id, state_save=MagicMock(), event_bus=MagicMock(), message_bus=bus,
               topic_prefix=PEER, open_time=TimePeriod(milliseconds=ms), close_time=TimePeriod(milliseconds=ms),
               restored_state={"position": position, "tilt": 0}, **relays, **more)


@pytest.fixture
async def broker():
    broker = Broker()
    yield broker
    broker.close()


@pytest.fixture
async def here(broker):
    client = broker.client("boneio/blk_here")
    await broker.connect(client)
    return client


@pytest.fixture
async def peer(broker):
    client = broker.client(PEER)
    await broker.connect(client)
    return client


def shown(cover) -> tuple:
    return cover.available, cover.state, cover.position


# ── another boneIO Black ─────────────────────────────────────────────────


async def test_the_retained_state_of_a_peer_is_shown_after_the_start(broker, here, peer):
    peer.send_message(f"{PEER}/state", "online", retain=True)
    peer_cover(peer, VenetianCover, position=40, tilt_duration=TimePeriod(milliseconds=50),
               actuator_activation_duration=TimePeriod(milliseconds=0)).send_state(OPEN, {"position": 40, "tilt": 70})
    await broker.settle()
    manager = controller(config(), here)
    await start(manager)

    cover = manager.covers.get_cover("far_blind")
    assert shown(cover) == (True, OPEN, 40)
    assert cover.tilt == 70 and cover.is_open is True and cover.is_closed is False
    assert cover.last_timestamp > 0


@pytest.mark.parametrize("connected_first", [True, False])
async def test_a_cover_moved_on_the_other_controller_moves_here(broker, peer, connected_first):
    client = broker.client("boneio/blk_here")
    manager = controller(config(), client)
    if connected_first:
        await broker.connect(client)
        await start(manager)
    else:
        await start(manager)
        await broker.connect(client)
    cover = manager.covers.get_cover("far_blind")
    blind = peer_cover(peer, position=0)

    await blind.open()
    await broker.settle()
    assert cover.state == OPENING and cover.current_operation == OPENING
    await asyncio.to_thread(blind._movement_thread.join)
    await asyncio.sleep(0)
    await broker.settle()
    assert shown(cover) == (True, OPEN, 100) and cover.current_operation == IDLE

    await blind.close()
    await broker.settle()
    assert cover.state == CLOSING and cover.position > 0
    await asyncio.to_thread(blind._movement_thread.join)
    await asyncio.sleep(0)
    await broker.settle()
    assert shown(cover) == (True, CLOSED, 0) and cover.is_closed is True


async def test_every_step_of_a_move_is_told_once_and_in_order(broker, here, peer):
    manager = controller(config(), here)
    await start(manager)
    manager.heard.clear()
    for state, position in ((OPENING, 0), (OPENING, 30), (OPENING, 30), (OPEN, 55)):
        peer.send_message(STATE_TOPIC, state, retain=True)
        peer.send_message(POS_TOPIC, json.dumps({"position": position}), retain=True)
    await broker.settle()
    told = [(e.state.state, e.state.position) for e in manager.heard]
    # The first before its position was known; a repeated step is no change.
    assert told == [(OPENING, 0), (OPENING, 0), (OPENING, 30), (OPEN, 30), (OPEN, 55)]


async def test_offline_makes_it_unavailable_and_online_available(broker, here, peer):
    manager = controller(config(), here)
    await start(manager)
    cover = manager.covers.get_cover("far_blind")
    await broker.publish(f"{PEER}/state", "online", retain=True)
    peer_cover(peer, position=30).send_state(OPENING, {"position": 30})
    await broker.settle()
    assert cover.current_operation == OPENING

    manager.heard.clear()
    await broker.publish(f"{PEER}/state", "offline", retain=True)
    await asyncio.sleep(0.01)
    assert cover.available is False and cover.current_operation == IDLE  # nobody sees it move any more
    assert manager.heard[-1].state.available is False
    await broker.publish(f"{PEER}/state", "online", retain=True)
    assert shown(cover) == (True, OPEN, 30)
    assert manager.heard[-1].state.available is True


async def test_a_peer_offline_at_the_start_is_unavailable(broker, here):
    broker.retained = {f"{PEER}/state": "offline", STATE_TOPIC: OPEN, POS_TOPIC: '{"position": 80}'}
    manager = controller(config(), here)
    await start(manager)
    assert shown(manager.covers.get_cover("far_blind")) == (False, OPEN, 80)


async def test_a_peer_that_sends_states_only_is_available(broker, here, peer):
    manager = controller(config(), here)
    await start(manager)
    peer_cover(peer, position=20).send_state(OPEN, {"position": 20})
    await broker.settle()
    assert shown(manager.covers.get_cover("far_blind")) == (True, OPEN, 20)


async def test_states_sent_long_after_offline_mean_the_peer_is_back(broker, here, peer, monkeypatch):
    """The will of a session cut off by a power loss comes after the peer started again and said online."""
    from boneio.core.remote import mqtt as module

    now = [1000.0]
    monkeypatch.setattr(module, "monotonic", lambda: now[0])
    manager = controller(config(), here)
    await start(manager)
    cover = manager.covers.get_cover("far_blind")
    await broker.publish(f"{PEER}/state", "offline")
    now[0] += 1
    await broker.publish(STATE_TOPIC, OPEN, retain=True)  # still in flight as it shut down
    assert cover.available is False
    now[0] += 60
    await broker.publish(STATE_TOPIC, CLOSED, retain=True)
    assert cover.available is True


async def test_a_move_cut_off_by_a_power_loss_is_not_shown_as_going_on(broker, here):
    broker.retained = {STATE_TOPIC: OPENING, POS_TOPIC: '{"position": 35}'}
    manager = controller(config(), here)
    await start(manager)
    cover = manager.covers.get_cover("far_blind")
    assert shown(cover) == (True, OPEN, 35) and cover.current_operation == IDLE


@pytest.mark.parametrize("payload", ["", "null", "[]", "NaN", '{"position": null}', '{"position": "wide"}',
                                     '{"position": NaN}', '{"position": true}', "ajar", '{"position": 1e999}'])
async def test_a_payload_that_tells_nothing_changes_nothing(broker, here, payload):
    manager = controller(config(), here)
    await start(manager)
    cover = manager.covers.get_cover("far_blind")
    for topic in (STATE_TOPIC, POS_TOPIC):
        await broker.publish(topic, payload)
    assert shown(cover) == (True, UNKNOWN, 0)
    await broker.publish(POS_TOPIC, '{"position": 60}')
    for topic in (STATE_TOPIC, POS_TOPIC, f"{PEER}/state"):
        await broker.publish(topic, payload)
    assert shown(cover) == (True, OPEN, 60)


async def test_a_position_out_of_range_is_cut_to_it(broker, here):
    manager = controller(config(), here)
    await start(manager)
    await broker.publish(POS_TOPIC, '{"position": 140, "tilt": -3}')
    cover = manager.covers.get_cover("far_blind")
    assert (cover.position, cover.tilt) == (100, 0)


async def test_a_command_is_sent_once_and_assumes_nothing(broker, here):
    manager = controller(config(), here)
    await start(manager)
    cover = manager.covers.get_cover("far_blind")
    await broker.publish(STATE_TOPIC, CLOSED, retain=True)
    await broker.publish(POS_TOPIC, '{"position": 0}', retain=True)
    broker.sent.clear()
    await manager.run_cover_command(cover, "OPEN")
    await broker.settle()
    assert broker.sent == [(f"{PEER}/cmd/cover/blind/set", "OPEN")]
    assert shown(cover) == (True, CLOSED, 0) and cover.current_operation == IDLE


# ── ESPHome and generic devices ──────────────────────────────────────────


async def test_an_esphome_cover_with_a_position(broker, here):
    broker.retained = {"esp/status": "online", "esp/cover/gate/state": "open", "esp/cover/gate/position/state": "40",
                       "esp/cover/gate/tilt/state": "25"}
    manager = controller(config(entry("gate", "far_gate", "esp"), devices=[device("esp", "esphome")]), here)
    await start(manager)
    cover = manager.covers.get_cover("far_gate")
    assert shown(cover) == (True, OPEN, 40) and cover.tilt == 25
    await broker.publish("esp/status", "offline", retain=True)
    await asyncio.sleep(0.01)
    assert cover.available is False


async def test_an_esphome_cover_without_a_position(broker, here):
    manager = controller(config(entry("gate", "far_gate", "esp"), devices=[device("esp", "esphome")]), here)
    await start(manager)
    cover = manager.covers.get_cover("far_gate")
    assert shown(cover) == (True, UNKNOWN, 0)
    seen = []
    for word in ("open", "closing", "unknown", "closed"):
        await broker.publish("esp/cover/gate/state", word, retain=True)
        seen.append(shown(cover)[1:])
    # "unknown": stopped halfway, and it does not know where.
    assert seen == [(OPEN, 100), (CLOSING, 100), (UNKNOWN, 0), (CLOSED, 0)]


async def test_a_generic_device_is_available_and_its_position_unknown(broker, here):
    manager = controller(config(entry("gate", "far_gate", "box"), devices=[device("box", "generic")]), here)
    await start(manager)
    assert shown(manager.covers.get_cover("far_gate")) == (True, UNKNOWN, 0)
    assert here._mqtt_energy_listeners.keys() == {"+/bridge/state"}


# ── before any state ─────────────────────────────────────────────────────


async def test_before_any_state_a_condition_takes_it_for_closed(broker, here):
    manager = controller(config(), here)
    await start(manager)
    cover = manager.covers.get_cover("far_blind")
    assert shown(cover) == (True, UNKNOWN, 0)
    assert cover.is_open is None and cover.is_closed is False and cover.last_timestamp == 0

    def holds(expected):
        condition = {"type": "state", "entity": "cover", "entity_id": "far_blind", "state": expected}
        compiled = _StateCondition("cover", "far_blind", expected).evaluate(manager._resolve_entity_state)
        assert _check_state_condition(condition, manager._resolve_entity_state) == compiled
        return compiled

    assert [holds("is_open"), holds("is_closed")] == [False, True]
    await broker.publish(STATE_TOPIC, OPEN, retain=True)
    assert [holds("is_open"), holds("is_closed")] == [True, False]


async def test_the_panel_hears_that_an_unheard_cover_can_be_reached(broker, here):
    manager = controller(config(), here)
    assert manager.covers.get_cover("far_blind").available is False  # its device is not set up yet
    manager.heard.clear()
    await start(manager)
    state = manager.heard[-1].state
    assert (state.available, state.state, state.timestamp) == (True, UNKNOWN, 0)


async def test_a_group_counts_only_the_covers_it_has_heard(broker, here):
    cfg = config(entry(), entry("gate", "far_gate"), cover_group=[{"id": "all", "covers": ["far_blind", "far_gate"]}])
    manager = controller(cfg, here)
    await start(manager)
    group = manager.covers.get_cover_group("all")
    await broker.settle()
    assert group.available is True and group.state == UNKNOWN and group.is_open is None
    assert broker.retained["boneio/blk_here/cover/all/availability"] == "online"
    assert broker.retained["boneio/blk_here/cover/all/state"] == "None"
    assert "boneio/blk_here/cover/all/pos" not in broker.retained

    await broker.publish(STATE_TOPIC, CLOSED, retain=True)
    await broker.publish(POS_TOPIC, '{"position": 0}', retain=True)
    await asyncio.sleep(0)
    await broker.settle()
    assert group.state == CLOSED and group.is_open is False
    assert broker.retained["boneio/blk_here/cover/all/state"] == CLOSED
    await broker.publish(POS_TOPIC, '{"position": 80}', retain=True)
    await asyncio.sleep(0)
    assert (group.state, group.position) == (OPEN, 80)  # not 40: the other one is not at 0

    broker.sent.clear()
    await group.run("CLOSE")
    await broker.settle()
    commands = [topic for topic, _ in broker.sent if "/cmd/" in topic]
    assert commands == [f"{PEER}/cmd/cover/blind/set", f"{PEER}/cmd/cover/gate/set"]


async def test_a_toggled_group_of_unheard_covers_opens(broker, here):
    manager = controller(config(entry(), cover_group=[{"id": "all", "covers": ["far_blind"]}]), here)
    await start(manager)
    await broker.settle()
    broker.sent.clear()
    await manager.covers.get_cover_group("all").toggle()
    await broker.settle()
    assert broker.sent == [(f"{PEER}/cmd/cover/blind/set", "OPEN")]


async def test_a_group_follows_a_peer_going_offline(broker, here):
    manager = controller(config(entry(), cover_group=[{"id": "all", "covers": ["far_blind"]}]), here)
    await start(manager)
    await broker.publish(f"{PEER}/state", "offline")
    await asyncio.sleep(0)
    await broker.settle()
    assert manager.covers.get_cover_group("all").available is False
    assert broker.retained["boneio/blk_here/cover/all/availability"] == "offline"


# ── life cycle ───────────────────────────────────────────────────────────


def filters(client) -> set[str]:
    return {topic for topic in client._mqtt_energy_listeners if topic != "+/bridge/state"}


async def test_a_reload_of_the_outputs_keeps_the_state_and_subscribes_nothing_again(broker, here, peer):
    cfg = config()
    manager = controller(cfg, here)
    await start(manager)
    peer_cover(peer, position=30).send_state(OPENING, {"position": 30})
    await broker.settle()
    before = manager.covers.get_cover("far_blind")
    here.subscribe = AsyncMock()

    await manager._reload_remote_outputs()
    cover = manager.covers.get_cover("far_blind")
    assert cover is not before and shown(cover) == (True, OPENING, 30)
    here.subscribe.assert_not_awaited()
    await broker.publish(POS_TOPIC, '{"position": 90}', retain=True)
    assert (before.position, cover.position) == (30, 90)

    cfg["remote_outputs"] = []
    await manager._reload_remote_outputs()
    assert filters(here) == set() and broker.filters[here] == {"+/bridge/state"}


async def test_a_reload_of_the_devices_starts_from_what_the_broker_holds(broker, here, peer):
    cfg = config()
    manager = controller(cfg, here)
    await start(manager)
    old = manager.remote_devices.get_device("blk_peer")
    peer.send_message(f"{PEER}/state", "online", retain=True)
    peer_cover(peer, position=30).send_state(OPEN, {"position": 30})
    await broker.settle()

    await manager._reload_remote_devices()
    new = manager.remote_devices.get_device("blk_peer")
    assert new is not old and shown(manager.covers.get_cover("far_blind")) == (True, OPEN, 30)
    owners = {owner.__self__ for topic in filters(here) for owner in here._mqtt_energy_listeners[topic]}
    assert owners == {new}

    cfg["remote_devices"], cfg["remote_outputs"] = [], []
    await manager._reload_remote_devices()
    assert filters(here) == set() and broker.filters[here] == {"+/bridge/state"}


async def test_an_entry_moved_to_another_cover_lets_go_of_the_first(broker, here):
    cfg = config()
    manager = controller(cfg, here)
    await start(manager)
    await broker.publish(STATE_TOPIC, OPEN, retain=True)
    cfg["remote_outputs"] = [entry("gate")]
    await manager._reload_remote_outputs()
    assert filters(here) == {f"{PEER}/state", f"{PEER}/cover/gate/state", f"{PEER}/cover/gate/pos"}
    assert manager.covers.get_cover("far_blind").state == UNKNOWN

    # What was heard before it was let go is not taken for the state when it is back.
    broker.retained[STATE_TOPIC], broker.retained[POS_TOPIC] = CLOSED, '{"position": 0}'
    cfg["remote_outputs"] = [entry()]
    await manager._reload_remote_outputs()
    assert manager.covers.get_cover("far_blind").state == CLOSED


async def test_a_reconnect_takes_what_changed_meanwhile(broker, here):
    manager = controller(config(), here)
    await start(manager)
    cover = manager.covers.get_cover("far_blind")
    await broker.publish(STATE_TOPIC, OPEN, retain=True)
    await broker.publish(POS_TOPIC, '{"position": 70}', retain=True)
    broker.disconnect(here)
    await broker.publish(STATE_TOPIC, CLOSED, retain=True)
    await broker.publish(POS_TOPIC, '{"position": 0}', retain=True)
    assert cover.position == 70
    await broker.connect(here)
    assert shown(cover) == (True, CLOSED, 0)


async def test_without_a_broker_nothing_is_heard_and_a_reload_leaves_nothing(broker):
    client = broker.client("boneio/blk_here")  # never connected
    cfg = config()
    manager = controller(cfg, client)
    await start(manager)
    assert manager.covers.get_cover("far_blind").state == UNKNOWN
    await manager._reload_remote_devices()
    cfg["remote_outputs"] = []
    await manager._reload_remote_outputs()
    assert filters(client) == set()


async def test_a_subscription_that_fails_does_not_stop_the_next(broker, here, caplog):
    subscribe, failed = here.subscribe, []

    async def failing(topics):
        if topics == [POS_TOPIC]:
            failed.append(topics)
            raise MqttError("no answer")
        await subscribe(topics)

    here.subscribe = failing
    manager = controller(config(), here)
    await start(manager)
    assert failed and POS_TOPIC in caplog.text
    await broker.publish(STATE_TOPIC, CLOSED)
    assert manager.covers.get_cover("far_blind").state == CLOSED


async def test_two_entries_for_one_cover_both_follow_it(broker, here):
    cfg = config(entry(), entry(entry_id="far_blind_2"))
    manager = controller(cfg, here)
    await start(manager)
    await broker.publish(POS_TOPIC, '{"position": 45}', retain=True)
    assert [manager.covers.get_cover(i).position for i in ("far_blind", "far_blind_2")] == [45, 45]

    cfg["remote_outputs"] = [entry(entry_id="far_blind_2")]
    await manager._reload_remote_outputs()
    await broker.publish(POS_TOPIC, '{"position": 50}', retain=True)
    assert manager.covers.get_cover("far_blind_2").position == 50


async def test_a_remote_input_on_the_same_topic_and_the_cover_do_not_disturb_each_other(broker, here):
    remote_input = {"id": "blind_open", "remote_source": "mqtt", "device_id": "blk_peer", "input_id": "x",
                    "topic": STATE_TOPIC, "payload_on": "open"}
    cfg = config(remote_inputs=[remote_input])
    manager = controller(cfg, here)
    await start(manager)
    await broker.publish(STATE_TOPIC, OPEN, retain=True)
    assert manager.inputs.get_input("blind_open").is_active is True
    assert manager.covers.get_cover("far_blind").state == OPEN

    cfg["remote_outputs"] = []
    await manager._reload_remote_outputs()
    assert filters(here) == {STATE_TOPIC} <= broker.filters[here]
    await broker.publish(STATE_TOPIC, CLOSED, retain=True)
    assert manager.inputs.get_input("blind_open").is_active is False


async def test_two_reloads_at_once_leave_only_what_the_last_needs(broker, here):
    cfg = config()
    manager = controller(cfg, here)
    await start(manager)
    slow = here.subscribe

    async def subscribe(topics):
        await asyncio.sleep(0.01)
        await slow(topics)

    here.subscribe = subscribe
    cfg["remote_outputs"] = [entry("gate")]
    first = asyncio.create_task(manager._reload_remote_outputs())
    await asyncio.sleep(0)
    cfg["remote_outputs"] = [entry("door")]
    await asyncio.gather(first, manager._reload_remote_outputs())
    assert filters(here) == {f"{PEER}/state", f"{PEER}/cover/door/state", f"{PEER}/cover/door/pos"}


async def test_stopping_lets_go_of_every_topic(broker, here):
    manager = controller(config(), here)
    await start(manager)
    assert filters(here)
    await manager.remote_devices.stop_all_connections()
    assert filters(here) == set()


@pytest.mark.parametrize("composite", [False, True])
async def test_on_a_bus_without_a_broker_and_on_a_composite_one(broker, here, composite):
    bus = CompositeMessageBus() if composite else LocalMessageBus()
    if composite:
        bus.add_bus(here)
    cfg = config()
    manager = controller(cfg, bus)
    await start(manager)
    cover = manager.covers.get_cover("far_blind")
    assert shown(cover) == (composite, UNKNOWN, 0)  # without a broker nothing can reach it
    await bus.deliver(STATE_TOPIC, CLOSED)
    assert shown(cover) == (composite, CLOSED, 0)
    cfg["remote_outputs"] = []
    await manager._reload_remote_outputs()
    listeners = here._mqtt_energy_listeners if composite else bus._listeners
    assert listeners.keys() == {"+/bridge/state"}


async def test_outputs_of_the_device_work_as_before(broker, here):
    """An MQTT device does not tell its outputs' states: TOGGLE goes out as such, whatever its covers tell."""
    output = {"id": "far_lamp", "remote_source": "mqtt", "device_id": "blk_peer", "output_id": "lamp",
              "output_type": "switch", "on_disconnect": "turn_off"}
    manager = controller(config(entry(), output), here)
    await start(manager)
    lamp = manager.outputs.get_output("far_lamp")
    await lamp.async_turn_on()
    await broker.publish(f"{PEER}/state", "offline")
    assert lamp.available is True and lamp.state == "ON"
    broker.sent.clear()
    await lamp.async_toggle()
    await broker.settle()
    assert (f"{PEER}/cmd/output/lamp/set", "TOGGLE") in broker.sent

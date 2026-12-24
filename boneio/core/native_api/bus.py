"""The native API's view of the controller, kept as a bus of the composite.

Everything the controller publishes passes through ``send_message``. This bus
keeps the last payload of the controller's topics as a broker keeps retained
ones, describes every entity from its discovery payload, and turns what
changes into protocol messages for its clients. It publishes nothing and
delivers nothing: a client's command goes to the composite's ``deliver``, as
if the broker had sent it.

``send_message`` runs for every message the controller publishes, so a topic
no entity reads costs a dict lookup, and with no client nothing is decoded or
serialised.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Hashable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from boneio.core import cause as cause_context
from boneio.core.auth import client_permissions
from boneio.core.auth.api_keys import ApiKey, KeyScope
from boneio.core.messaging.basic import MessageBus
from boneio.core.native_api.commands import CommandError, encode
from boneio.core.native_api.entities import (
    Entity,
    Skipped,
    available,
    controller_device,
    decode_state,
    describe,
    offered,
    parse_discovery_topic,
)
from boneio.integration.homeassistant import set_meta
from boneio.version import __version__

if TYPE_CHECKING:
    from boneio.core.config.config_helper import ConfigHelper
    from boneio.core.manager import Manager

_LOGGER = logging.getLogger(__name__)

#: The protocol version this server speaks, and the oldest it still serves.
VERSION = 1
MIN_VERSION = 1
#: Messages a client may have queued; one more and it is closed as too slow.
MAX_QUEUE = 1000
#: How long an entity stays gone before it is removed: a reload announces it again sooner.
QUIET_SECONDS = 30.0
#: How often another controller is told this one's clock.
CLOCK_SECONDS = 30.0
#: Messages a new subscribe does not take away: they answer the client, not the stream.
_NOT_STREAM = ('{"type":"result"', '{"type":"ready"', '{"type":"permissions"')
#: Discovery payloads that remove an entity; Modbus sends the empty string.
_EMPTY = (None, "", b"")


#: The client messages, beyond those every version-1 server takes, that this one takes.
ACCEPTS = ("client_areas",)


def serialize(message: Mapping[str, Any]) -> str:
    """A protocol message as the text of one frame."""
    return json.dumps(message, separators=(",", ":"))


def clock_ms() -> int:
    """This controller's clock for the times it tells another: monotonic, so never set, and new after a restart."""
    return int(time.monotonic() * 1000)


class Client:
    """One socket's outbox, and who is on the other end; the socket's sender task drains it.

    Stream messages reach a client only once it has subscribed. States
    coalesce per entity, everything else is queued in order and never
    dropped: a queue that would pass MAX_QUEUE marks the client overflowed
    instead, and the socket closes.
    """

    def __init__(self, key_id: str = "", address: str = "", scope: KeyScope = KeyScope.INTEGRATION) -> None:
        self.key_id = key_id                         # the API key the socket was opened with
        self.address = address                       # the client's address, as the proxy forwarded it
        self.scope = scope                           # the kind of that key: which entities it is told of
        self.since = time.time()                     # when it connected
        self.filter: frozenset[str] | None = None   # entity ids, None = all
        self.subscribed = False
        self.queue: deque[str] = deque()
        self.states: dict[str, str] = {}             # entity id -> latest serialized "state"
        self.wake = asyncio.Event()
        self.overflowed = False                      # the socket closes 4008
        self.closing = False                         # the controller is stopping: the socket closes 1001
        self.areas: list[str] | None = None          # the client's own area names, from ``client_areas``
        self.clock_at = 0                            # by ``clock_ms``, when it is to be told the clock next

    def wants(self, entity_id: str) -> bool:
        return self.subscribed and (self.filter is None or entity_id in self.filter)

    def push(self, text: str) -> None:
        if len(self.queue) >= MAX_QUEUE:
            self.overflowed = True
        else:
            self.queue.append(text)
        self.wake.set()

    def push_state(self, entity_id: str, text: str) -> None:
        self.states[entity_id] = text
        self.wake.set()

    def drain(self) -> list[str]:
        """Everything waiting, queue first, then states; both are left empty."""
        out = [*self.queue, *self.states.values()]
        self.queue.clear()
        self.states.clear()
        self.wake.clear()
        return out


class NativeApiBus(MessageBus):
    """The controller's entities, devices, areas and states, for the native API's clients.

    Invariants:
    - a payload is kept for every topic under the controller's prefix that was
      published retained or that an entity reads; an event's never;
    - an entity is removed only QUIET_SECONDS after the topic that announced
      it last was emptied, and only if nothing announced it meanwhile;
    - ``_sent`` is what the clients were last told of each entity. It is kept
      current on every change while there is a client, forgotten for an entity
      that changes while there is none, and every subscribe
      rewrites it for the entities its snapshot holds; a snapshot taken for
      anyone else leaves it alone;
    - a device is known while some entity names it, as its device or its via-device;
    - a client is told of an entity only while ``offered`` says so for the kind
      of its key, and of a device only while such an entity names it. An entity
      that comes into a client's view is new to it, and one that leaves it is
      removed for it, whatever the other clients see;
    - another controller is told when each event and state was made, by
      ``clock_ms``, and that clock itself, as an entity only its snapshot has:
      ``_entities`` and ``_sent`` know neither.
    """

    def __init__(self, helper: ConfigHelper) -> None:
        self._helper = helper
        self._prefix = f"{helper.topic_prefix}/"
        self._cmd_prefix = helper.cmd_topic_prefix
        self._discovery_prefix = helper.ha_discovery_prefix
        self._discovery_head = f"{helper.ha_discovery_prefix}/"
        self._serial = helper.serial_number
        self._clock_id = f"{self._serial}_clock"
        self.ready = False
        self.clients: set[Client] = set()
        self._deliver: Callable[[str, str], Awaitable[None]] | None = None
        self._last: dict[str, Any] = {}                  # topic -> last payload
        self._entities: dict[str, Entity] = {}
        self._index: dict[str, list[str]] = {}           # topic -> ids of the entities reading it
        self._events: dict[str, list[str]] = {}          # topic -> ids of the event entities firing on it
        self._holders: dict[str, set[str]] = {}          # device id -> ids of the entities naming it
        self._devices: dict[str, dict[str, Any]] = {}    # every device but the controller
        self._sent: dict[str, tuple[Any, bool]] = {}     # entity id -> (state, available)
        self._causes: dict[str, dict[str, Any]] = {}     # entity id -> cause of the last change sent
        self._retained: set[str] = set()                 # kept topics that were published retained
        self._discovery_topic: dict[str, str] = {}       # entity id -> the topic that announced it last
        self._announced: dict[str, str] = {}             # that topic -> entity id
        self._pending: dict[str, asyncio.TimerHandle] = {}   # entity id -> its removal
        self._areas_sent = dict(helper.areas)
        self._warned: set[str] = set()
        _LOGGER.info("Native API enabled")

    @property
    def entities(self) -> tuple[Entity, ...]:
        """Every entity Home Assistant is offered now."""
        return tuple(e for e in self._entities.values() if offered(e, KeyScope.INTEGRATION))

    # MessageBus: a bus that records, never a broker.

    @property
    def state(self) -> bool:
        """Never connected: the composite's state speaks of brokers, and this is none."""
        return False

    async def start_client(self) -> None:
        """Nothing to connect to."""

    def set_manager(self, manager: Manager) -> None:
        """Commands go to the manager's bus, the composite, which hands them to every listener."""
        self._deliver = manager.message_bus.deliver

    async def announce_offline(self) -> None:
        """The controller is stopping: no removal is left pending, and every client is told to close."""
        for handle in self._pending.values():
            handle.cancel()
        self._pending.clear()
        for client in self.clients:
            client.closing = True
            client.wake.set()

    async def subscribe_and_listen(
        self,
        topic: str,
        callback: Callable[..., Awaitable[None]],
        *,
        retain_aware: bool = False,
        owner: Hashable | None = None,
    ) -> None:
        """Nothing is delivered by this bus."""

    async def unsubscribe_and_stop_listen(self, topic: str, owner: Hashable) -> None:
        """Nothing is delivered by this bus."""

    def send_message(
        self,
        topic: str,
        payload: Any,
        retain: bool = False,
        qos: int = 0,
    ) -> None:
        """Record a message the controller published; nothing is published."""
        if topic.startswith(self._prefix):
            events = self._events.get(topic)
            if events is not None:
                if self.clients:
                    self._fire(events, payload)
                return
            readers = self._index.get(topic)
            if (retain or readers) and not topic.startswith(self._cmd_prefix):
                previous = self._last.get(topic)
                self._last[topic] = dict(payload) if isinstance(payload, dict) else payload
                if retain:
                    self._retained.add(topic)
                if readers and self.clients:
                    self._refresh(readers)
                elif readers and self._last[topic] != previous:
                    # No client: nothing is decoded; the cause follows the published payload.
                    cause = cause_context.current()
                    for reader in readers:
                        self._sent.pop(reader, None)   # nobody was told of this
                        if cause is None:
                            self._causes.pop(reader, None)
                        else:
                            self._causes[reader] = cause
            return
        if topic.startswith(self._discovery_head):
            self._discovery(topic, payload)

    def announce_hidden(self, topic: str, payload: Mapping[str, Any] | None) -> None:
        """Announce an entity the configuration hides from Home Assistant; None takes the announcement back.

        ``topic`` is the one it would be announced on otherwise. It is told to
        this bus alone: neither the broker nor the discovery cache knows it.
        The announcement is kept apart from one Home Assistant gets on that
        topic, which may be another entity's of the same id.
        """
        self._discovery(topic, None if payload is None else set_meta(dict(payload), hidden=True), f"{topic}#hidden")

    # Clients.

    def mark_ready(self) -> None:
        """Start-up is over: every client hears it once, subscribed or not."""
        if self.ready:
            return
        self.ready = True
        text = serialize({"type": "ready"})
        for client in self.clients:
            client.push(text)

    def hello(self, key: ApiKey) -> dict[str, Any]:
        """The first message of a connection opened with ``key``, which says what that key may do."""
        return {
            "type": "hello",
            "version": VERSION,
            "min_version": MIN_VERSION,
            "serial": self._serial,
            "name": self._helper.name,
            "model": "boneIO Black",
            "device_type": self._helper.device_type,
            "app_version": __version__,
            "ready": self.ready,
            "permissions": key.effective_permissions(),
            "accepts": list(ACCEPTS),
        }

    def announce_permissions(self, key: ApiKey) -> None:
        """Tell the connections opened with ``key``, subscribed or not, what the key may do now; no other."""
        text = serialize({"type": "permissions", "permissions": key.effective_permissions()})
        for client in self.clients:
            if client.key_id == key.id:
                client.push(text)

    def subscribe(self, client: Client, entities: Iterable[str] | None) -> None:
        """Start the client's stream afresh: its snapshot first, then what changes.

        What was queued for the old stream goes; answers to the client's own
        messages stay, after the snapshot.
        """
        client.filter = None if entities is None else frozenset(entities)
        client.subscribed = True
        client.clock_at = 0
        kept = [text for text in client.queue if text.startswith(_NOT_STREAM)]
        client.queue.clear()
        client.states.clear()
        snapshot = self.snapshot(client.filter, client.scope)
        for entity in snapshot["entities"]:
            if entity["id"] == self._clock_id:
                continue
            self._sent[entity["id"]] = (entity["state"], entity["available"])
        client.push(serialize(snapshot))
        for text in kept:
            client.push(text)

    async def command(self, key: ApiKey, entity_id: str, command: str, args: Mapping[str, Any]) -> None:
        """Hand the command of a client with ``key`` to the controller, as caused by the API. Raises KeyError and CommandError.

        An entity the key's kind is not offered is as unknown as one that does not exist.
        An alarm panel needs the key's ``alarm`` permission, an update or a button its ``system``,
        anything else its ``control``.
        One of another controller whose ``before`` is over by ``clock_ms`` as it would be handed on is not.
        """
        entity = self._entities[entity_id]
        if not offered(entity, key.scope):
            raise KeyError(entity_id)
        action = client_permissions.command_action(entity.platform)
        if not key.effective_permissions().get(action, False):
            raise CommandError("not_permitted", f"The key's permissions turn off {action}")
        topic, payload = encode(entity, command, args)
        before = args.get("before") if key.scope == KeyScope.CONTROLLER else None
        if type(before) is int and clock_ms() > before:
            raise CommandError("too_late")
        with cause_context.caused("api"):
            await self._deliver(topic, payload)

    def snapshot(
        self, entities: Iterable[str] | None = None, scope: KeyScope = KeyScope.INTEGRATION
    ) -> dict[str, Any]:
        """What a key of ``scope`` is offered now, or only ``entities`` of that, as a subscribing client gets it.

        It tells no client anything: what a subscribe told is recorded by ``subscribe``.
        """
        wanted = None if entities is None else frozenset(entities)
        parsed: dict[str, Any] = {}
        described = []
        devices = set()
        for entity in self._entities.values():
            if (wanted is not None and entity.id not in wanted) or not offered(entity, scope):
                continue
            state = decode_state(entity, self._last, parsed)
            avail = available(entity, self._last)
            described.append(entity.public | {"state": state, "available": avail})
            devices.add(entity.device["id"])
            if entity.via:
                devices.add(entity.via["id"])
        if scope == KeyScope.CONTROLLER and (wanted is None or self._clock_id in wanted):
            described.append(self._clock())
        return {
            "type": "snapshot",
            "areas": self._areas(),
            "devices": [controller_device(self._helper)]
            + [d for d in self._devices.values() if d["id"] in devices],
            "entities": described,
        }

    def _clock(self) -> dict[str, Any]:
        """The clock as an entity of a snapshot."""
        return {
            "id": self._clock_id,
            "config_id": None,
            "platform": "sensor",
            "device": self._serial,
            "name": "Clock",
            "source": "system",
            "dynamic": False,
            "area": None,
            "commands": [],
            "unit": "ms",
            "clock": True,
            "state": {"value": clock_ms()},
            "available": True,
        }

    def due_clock(self, client: Client) -> bool:
        """Whether the client is to be told the clock now; it then is not for CLOCK_SECONDS, or until it subscribes again."""
        now = clock_ms()
        if client.scope != KeyScope.CONTROLLER or not client.wants(self._clock_id) or now < client.clock_at:
            return False
        client.clock_at = now + round(CLOCK_SECONDS * 1000)
        return True

    def clock_message(self) -> str:
        """The clock's ``state`` message, to be sent at once: it says what the clock is now."""
        return serialize(
            {"type": "state", "entity": self._clock_id, "state": {"value": clock_ms()}, "available": True})

    def _areas(self) -> list[dict[str, str]]:
        return [{"id": area_id, "name": name} for area_id, name in self._helper.areas.items()]

    def _viewers(self, entity: Entity) -> set[KeyScope]:
        """The kinds of client connected now that the entity is offered to."""
        return {scope for scope in {client.scope for client in self.clients} if offered(entity, scope)}

    def _broadcast(
        self, message: Mapping[str, Any], entity_id: str | None = None, scopes: set[KeyScope] | None = None
    ) -> None:
        """Queue one message for every subscribed client, of ``scopes`` if given, that wants it, serialised once."""
        text = None
        for client in self.clients:
            if scopes is not None and client.scope not in scopes:
                continue
            if client.wants(entity_id) if entity_id else client.subscribed:
                text = text or serialize(message)
                client.push(text)

    def _push_state(self, entity: Entity, parsed: dict[str, Any]) -> None:
        """Tell the clients offered the entity its state, if it is not what they were last told."""
        current = (decode_state(entity, self._last, parsed), available(entity, self._last))
        if self._sent.get(entity.id) == current:
            return
        self._sent[entity.id] = current
        cause = cause_context.current()
        if cause is None:
            self._causes.pop(entity.id, None)
        else:
            self._causes[entity.id] = cause
        texts: dict[bool, str] = {}
        for client in self.clients:
            if client.wants(entity.id) and offered(entity, client.scope):
                timed = client.scope == KeyScope.CONTROLLER
                if timed not in texts:
                    texts[timed] = _state_text(entity.id, *current, timed, cause)
                client.push_state(entity.id, texts[timed])

    def last_cause(self, entity_id: str) -> dict[str, Any] | None:
        """The cause of the last state change sent for the entity; None when that change had none."""
        cause = self._causes.get(entity_id)
        return None if cause is None else dict(cause)

    def _refresh(self, readers: list[str]) -> None:
        parsed: dict[str, Any] = {}
        for entity_id in readers:
            self._push_state(self._entities[entity_id], parsed)

    def _fire(self, entity_ids: list[str], payload: Any) -> None:
        """An event entity's event, from what was published on its topic."""
        if isinstance(payload, (bytes, bytearray)):
            payload = payload.decode("utf-8", "replace")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                return
        if not isinstance(payload, Mapping) or not isinstance(payload.get("event_type"), str):
            return
        event_type = payload["event_type"]
        attributes = {key: value for key, value in payload.items() if key != "event_type"}
        at = clock_ms()
        cause = cause_context.current()
        for entity_id in entity_ids:
            entity = self._entities[entity_id]
            if event_type in entity.public["event_types"]:
                message = {"type": "event", "entity": entity_id, "event_type": event_type, "attributes": attributes}
                if cause is not None and cause["kind"] == "input":
                    message["seq"] = cause["seq"]
                viewers = self._viewers(entity)
                self._broadcast(message, entity_id, viewers - {KeyScope.CONTROLLER})
                if KeyScope.CONTROLLER in viewers:
                    timed = message | {"attributes": attributes | {"at": at}}
                    self._broadcast(timed, entity_id, {KeyScope.CONTROLLER})

    # The registry.

    def _discovery(self, topic: str, payload: Any, announced_as: str | None = None) -> None:
        """What a discovery topic carried; ``announced_as`` tells its announcement from another on the same topic."""
        parsed_topic = parse_discovery_topic(topic, self._discovery_prefix, self._serial)
        if parsed_topic is None:
            return
        if payload in _EMPTY:
            self._schedule_removal(self._announced.get(announced_as or topic))
            return
        if not isinstance(payload, Mapping):
            return
        try:
            entity = describe(parsed_topic[0], payload, self._helper)
        except Skipped as err:
            unique_id = str(payload.get("unique_id"))
            if err.reason == "template" and unique_id not in self._warned:
                self._warned.add(unique_id)
                _LOGGER.warning("Native API skips %s", err)
            else:
                _LOGGER.debug("Native API skips %s (%s): %s", topic, err.reason, err)
            return
        # The areas first: a client hears of an area before of an entity in it.
        if self._helper.areas != self._areas_sent:
            self._areas_sent = dict(self._helper.areas)
            self._broadcast({"type": "areas", "areas": self._areas()})
        self._upsert(entity, announced_as or topic)

    def _upsert(self, entity: Entity, topic: str) -> None:
        if (removal := self._pending.pop(entity.id, None)) is not None:
            removal.cancel()
        previous_topic = self._discovery_topic.get(entity.id)
        if previous_topic != topic:
            # An entity moving to another topic (an input changing kind) is not
            # removed when its old topic is emptied.
            self._forget_topic(previous_topic, entity.id)
            self._discovery_topic[entity.id] = topic
            self._announced[topic] = entity.id
        old = self._entities.get(entity.id)
        if old == entity:
            return
        before = set() if old is None else self._viewers(old)
        after = self._viewers(entity)
        devices = _device_ids(old) | _device_ids(entity)
        told = self._told_devices(devices)
        if old is not None:
            self._unlink(old)
        self._entities[entity.id] = entity
        self._link(entity)
        if gone := before - after:
            self._broadcast_removed(entity.id, gone)
        self._rebuild(devices, told)
        if old is None:
            self._sent.pop(entity.id, None)
        if old is None or (old.hidden and not entity.hidden):
            self._causes.pop(entity.id, None)
        new = after - before
        self._broadcast({"type": "entity_added", "entity": entity.public}, entity.id, new)
        if old is not None and _described(old) != _described(entity):
            self._broadcast({"type": "entity_updated", "entity": entity.public}, entity.id, after & before)
        if self.clients:
            self._push_state(entity, {})
        # A state the other clients know already is news to those just told of the entity.
        for client in self.clients:
            if client.scope in new and client.wants(entity.id) and entity.id not in client.states:
                client.push_state(entity.id, _state_text(
                    entity.id, *self._sent[entity.id], client.scope == KeyScope.CONTROLLER))

    def withdraw(self, entity_id: str) -> None:
        """Remove an entity as if its topic was emptied, when that topic announces another one now."""
        if entity_id in self._entities:
            self._schedule_removal(entity_id)

    def _schedule_removal(self, entity_id: str | None) -> None:
        if entity_id is not None and entity_id not in self._pending:
            self._pending[entity_id] = asyncio.get_running_loop().call_later(
                QUIET_SECONDS, self._remove, entity_id
            )

    def _forget_topic(self, topic: str | None, entity_id: str) -> None:
        """The topic no longer announces the entity, unless it has announced another since."""
        if self._announced.get(topic) == entity_id:
            del self._announced[topic]

    def _remove(self, entity_id: str) -> None:
        """Forget an entity that stayed gone, and what only it kept; a device left without entities goes silently."""
        del self._pending[entity_id]
        entity = self._entities[entity_id]
        viewers, told = self._viewers(entity), self._told_devices(_device_ids(entity))
        del self._entities[entity_id]
        self._forget_topic(self._discovery_topic.pop(entity_id), entity_id)
        self._sent.pop(entity_id, None)
        self._causes.pop(entity_id, None)
        self._unlink(entity)
        for topic in _topics(entity) | _event_topics(entity):
            if topic not in self._index and topic not in self._retained:
                self._last.pop(topic, None)
        self._broadcast_removed(entity_id, viewers)
        self._rebuild(_device_ids(entity), told)

    def _broadcast_removed(self, entity_id: str, scopes: set[KeyScope]) -> None:
        """Tell the clients of ``scopes`` the entity is gone; a state still waiting for them goes with it."""
        for client in self.clients:
            if client.scope in scopes:
                client.states.pop(entity_id, None)
        self._broadcast({"type": "entity_removed", "entity": entity_id}, entity_id, scopes)

    def _link(self, entity: Entity) -> None:
        for topic in _topics(entity):
            self._index.setdefault(topic, []).append(entity.id)
        if entity.platform == "event" and (topic := entity.config.get("state_topic")):
            self._events.setdefault(topic, []).append(entity.id)
            if topic not in self._index:
                self._last.pop(topic, None)
        for device_id in _device_ids(entity):
            self._holders.setdefault(device_id, set()).add(entity.id)

    def _unlink(self, entity: Entity) -> None:
        for index, topics in ((self._index, _topics(entity)), (self._events, _event_topics(entity))):
            for topic in topics:
                ids = index[topic]
                ids.remove(entity.id)
                if not ids:
                    del index[topic]
        for device_id in _device_ids(entity):
            holders = self._holders[device_id]
            holders.discard(entity.id)
            if not holders:
                del self._holders[device_id]

    def _told_devices(self, device_ids: set[str]) -> dict[str, set[KeyScope]]:
        """The kinds of client connected now that see an entity naming each device, and so know the device."""
        scopes = {client.scope for client in self.clients}
        return {
            device_id: {
                scope for scope in scopes
                if any(offered(self._entities[entity_id], scope) for entity_id in self._holders.get(device_id, ()))
            }
            for device_id in device_ids
        }

    def _rebuild(self, device_ids: set[str], told: dict[str, set[KeyScope]]) -> None:
        """Make each device again from the entities naming it, and tell who sees it, parents first.

        A changed device is told to all who see it, an unchanged one to those
        who did not know it before (``told``, from ``_told_devices``). The
        entities' device dicts are partial, so they are merged; a child is
        named after its entity with the shortest id, the main one.
        """
        sees = self._told_devices(device_ids)
        for device_id in sorted(device_ids, key=lambda i: (self._kind(i) != "via", i)):
            holders = sorted(self._holders.get(device_id, ()), key=lambda i: (len(i), i))
            if not holders:
                self._devices.pop(device_id, None)
                continue
            device: dict[str, Any] = {}
            for entity_id in reversed(holders):
                entity = self._entities[entity_id]
                device |= entity.device if entity.device["id"] == device_id else entity.via
            if device["kind"] == "child":
                device["name"] = self._entities[holders[0]].device["name"]
            news = sees[device_id] if self._devices.get(device_id) != device else sees[device_id] - told[device_id]
            self._devices[device_id] = device
            self._broadcast({"type": "device_updated", "device": device}, scopes=news)

    def _kind(self, device_id: str) -> str | None:
        for entity_id in self._holders.get(device_id, ()):
            entity = self._entities[entity_id]
            return (entity.device if entity.device["id"] == device_id else entity.via)["kind"]
        return None


def _state_text(
    entity_id: str, state: dict[str, Any] | None, avail: bool, timed: bool, cause: Mapping[str, Any] | None = None
) -> str:
    """A ``state`` message; ``timed`` puts in the state, if there is one, when this is: ``at``, by ``clock_ms``."""
    if timed and state is not None:
        state = state | {"at": clock_ms()}
    message = {"type": "state", "entity": entity_id, "state": state, "available": avail}
    return serialize(message if cause is None else message | {"cause": cause})


def _device_ids(entity: Entity | None) -> set[str]:
    """The devices an entity names, but the controller, which is always there."""
    if entity is None:
        return set()
    ids = set() if entity.device["kind"] == "controller" else {entity.device["id"]}
    if entity.via:
        ids.add(entity.via["id"])
    return ids


def _topics(entity: Entity) -> set[str]:
    return {field.topic for field in entity.fields} | set(entity.availability)


def _event_topics(entity: Entity) -> set[str]:
    topic = entity.config.get("state_topic")
    return {topic} if entity.platform == "event" and topic else set()


def _described(entity: Entity) -> tuple[Any, ...]:
    """What a client is told of an entity, its state's shape included."""
    return entity.public, entity.device, entity.via, entity.fields, entity.availability

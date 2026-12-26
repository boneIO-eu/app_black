"""Another boneIO Black over its native API, as a remote device.

``BoneioApiDevice`` is a client of the neighbour's ``/api/native/ws``
(``docs/NATIVE_API.md``) through ``aioboneio``, with a key of the kind
``controller``. Entities are addressed by the neighbour's own configuration
ids, ``(kind, config_id)``: an output, a cover and an input may share an id.

Invariants:

- one task owns the client and its session, from ``start_connection`` to
  ``disconnect`` or to an error only a new pairing or another version mends. It
  makes every attempt to connect, but for a reconnect on purpose;
- after ``ATTEMPTS`` failures in a row the neighbour is looked for on the
  network by its serial, at most once in ``SEARCH_SECONDS``, and followed to
  where it is found. The configuration is not changed: ``is_at`` compares with
  the address there. An address is followed from the first ``hello`` with the
  right serial there, and from then on takes turns with the configured one while
  neither answers, each after its own waits. So does, until the next search that
  finds any, a found one that does not answer or is not ready or full: a
  controller is announced well before it listens. One whose certificate does not
  check, or that refuses the key, does not. The configured one goes first once
  its wait is over, so another delays it by one time-out at most. A neighbour
  that is full or says to wait is asked nowhere until that wait ends;
- what announces a serial is not to be believed: the key goes only to who has
  the stored certificate authority, and nothing met at a found address ends the
  attempts before its ``hello`` told the right serial. A neighbour trusted by its
  host name (no stored authority) is not followed, as its certificate does not
  name an address found so;
- an entity is available while the link is up, its snapshot is loaded, and the
  entity is there and available. Its state is passed on only then, before the
  availability;
- a reconnect the client makes on purpose, for a renewed key or a new address,
  is a loss only if it fails or takes longer than ``RECONNECT_SECONDS``, for a
  callback registered meanwhile too. An input is told of it at once, as a
  release may fall into it;
- a command goes out at most once, and all of it, the wait for such a reconnect
  included, takes no longer than ``COMMAND_TIMEOUT``;
- an entity a command was not sent to, or did not answer on a connection that
  has ended, is told available again once the neighbour can be reached, even if
  no loss was told;
- nothing late runs on either side. How late a message is, is told by the
  neighbour's own clock (``_NeighbourClock``). A press or an input's change over
  ``MAX_LATE`` old is passed on as late, and so is every later report of a hold
  whose beginning was; a late report of a hold that began in time is not. A command
  that starts something tells the neighbour until when to carry it out:
  ``COMMAND_GRACE`` after the wait for its answer. One that stops or turns off
  is carried out however late. With a neighbour that tells no times all is
  taken as fresh;
- a renewed key is stored only in place of the one it renews. Once the neighbour
  was paired again, the connection made with the key before is not one that
  ``goes_on``: a reload replaces it, whatever its state;
- neither the key nor the certificate authority, nor the text of an error that
  may hold one, is logged.

Importing this module imports ``aioboneio`` and ``aiohttp``, so it is imported
only when a device of this protocol is configured.
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
import ssl
import time
from collections import Counter
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import aiohttp
from aioboneio import (
    BoneIOError,
    CannotConnect,
    CertificateError,
    Client,
    CommandError,
    Connected,
    ControllerReady,
    Disconnected,
    Entity,
    EntityAdded,
    EntityRemoved,
    EntityUpdated,
    EventFired,
    Forbidden,
    InvalidAuth,
    Key,
    Message,
    RateLimited,
    SnapshotLoaded,
    StateChanged,
    UnsupportedVersion,
    authority,
    pinned_context,
)
from aioboneio import client as aioboneio_client

from boneio.const import (
    BINARY_SENSOR,
    CLOSED,
    CLOSING,
    COVER,
    DEFAULT_TILT_STEP,
    EVENT_ENTITY,
    HOLD_SECONDS,
    INPUT,
    LIGHT,
    OPENING,
    OUTPUT,
    SWITCH,
    VALVE,
    cover_actions,
)
from boneio.core.net.mdns import browse
from boneio.core.remote.base import RemoteDevice, RemoteDeviceProtocol, RemoteDeviceType
from boneio.core.remote.controller_store import ControllerStoreError
from boneio.core.utils.naming import serial_key

if TYPE_CHECKING:
    from boneio.core.messaging import MessageBus
    from boneio.core.remote.controller_store import ControllerStore

_LOGGER = logging.getLogger(__name__)

#: Seconds a command may take, from the call to the neighbour's answer.
COMMAND_TIMEOUT = 1.0
#: Seconds after an unanswered command in which the next ones fail at once, unless the neighbour is heard from.
FAIL_FAST_SECONDS = 5.0
#: Seconds a reconnect the client makes on purpose may take before it counts as a loss.
RECONNECT_SECONDS = 5.0
#: Failed attempts in a row after which the neighbour is looked for on the network.
ATTEMPTS = 3
#: Seconds from one such search to the next, at least.
SEARCH_SECONDS = 300.0
#: Most found addresses in use at a time. Each may take the 10 s time-out of an attempt, in which no other is tried.
MAX_FOUND = 3
#: Seconds the changes of the neighbour's entities are gathered for before the catalogue is stored.
CATALOGUE_DELAY = 2.0
#: Seconds after which no action runs any more for a press, or for a change of an input.
MAX_LATE = 2.0
#: Seconds a command that starts something may still be carried out in after the wait for its answer.
COMMAND_GRACE = 1.0
#: How much slower the neighbour's clock may run than this one's: far more than those of two controllers differ.
CLOCK_DRIFT = 0.001

_KINDS = {SWITCH: OUTPUT, LIGHT: OUTPUT, VALVE: OUTPUT, COVER: COVER, EVENT_ENTITY: INPUT, BINARY_SENSOR: INPUT}


class LinkState(StrEnum):
    """Where the connection stands, and what would mend it."""

    CONNECTING = "connecting"
    CONNECTED = "connected"
    OFFLINE = "offline"
    NOT_PAIRED = "not_paired"
    PAIR_AGAIN = "pair_again"
    CERTIFICATE_CHANGED = "certificate_changed"
    API_OFF = "api_off"
    FULL = "full"
    VERSION = "version"


#: What an attempt may end with, the most telling first: another address's silence does not hide it.
_TELLING = (LinkState.PAIR_AGAIN, LinkState.VERSION, LinkState.API_OFF, LinkState.FULL,
            LinkState.CERTIFICATE_CHANGED, LinkState.OFFLINE)

#: Serial -> how often that controller was seen to have restarted. Not kept by the device, which a reload replaces.
_restarts: Counter[str] = Counter()

#: No further attempt is made after these at a known address: that of the configuration, or one followed to.
_GIVEN_UP = frozenset({LinkState.NOT_PAIRED, LinkState.PAIR_AGAIN, LinkState.VERSION})

#: What a found address may answer while the neighbour there is still starting, or is full.
_MAY_START = frozenset({LinkState.OFFLINE, LinkState.API_OFF, LinkState.FULL})

#: A native API command and its arguments; _NOTHING when the entity is already where the action would put it.
Plan = tuple[str, dict[str, Any]]
_NOTHING: Plan = ("", {})


def _now_ms() -> float:
    return time.monotonic() * 1000


class _NeighbourClock:
    """The neighbour's clock on one connection, read from the times in what it sends; all in ms.

    The least time seen between a message made there and received here is what
    the two clocks are apart; a message that took longer is late by the rest.
    That least time may rise by CLOCK_DRIFT, as the clocks do not run alike.
    """

    __slots__ = ("_apart", "_seen")

    def __init__(self) -> None:
        self._apart: float | None = None
        self._seen = 0.0

    def _least(self, now: float) -> float | None:
        return None if self._apart is None else self._apart + (now - self._seen) * CLOCK_DRIFT

    def late(self, made: int, now: float) -> float:
        """How many seconds late a message ``made`` there is, received ``now``.

        It is taken into account from here on.
        """
        took, least = now - made, self._least(now)
        self._apart, self._seen = took if least is None else min(least, took), now
        return (took - self._apart) / 1000

    def read(self, now: float) -> float | None:
        """What the neighbour's clock says ``now``; None while it told nothing."""
        least = self._least(now)
        return None if least is None else now - least


@dataclass(slots=True, eq=False)
class _Listener:
    """The callbacks of one (kind, id), and what they were last told."""

    on_state: Callable[..., None] | None = None
    on_event: Callable[[str, float | None, int | None, bool], None] | None = None
    on_availability: Callable[[bool], None] | None = None
    #: None while that waits for the end of a reconnect on purpose.
    available: bool | None = False
    #: An input's last known state; None while it is not known.
    on: bool | None = None
    #: What ``on_state`` of an output or a cover was called with last; None after a loss.
    told: tuple[Any, ...] | None = None

    def forget(self) -> None:
        self.on = self.told = None


def _tls_context(ca: str | None) -> ssl.SSLContext | None:
    """Trust in the stored authority alone, or without one in the system's, with the host name checked. Reads files."""
    return pinned_context(authority(ca)) if ca is not None else ssl.create_default_context()


def _key_of(entity: Entity) -> tuple[str, str] | None:
    """(kind, config_id), or None for an entity not used here or one an older controller gives no config_id."""
    kind, config_id = _KINDS.get(entity.platform), entity.extra.get("config_id")
    return None if kind is None or config_id is None else (kind, str(config_id))


def _ids_of(client: Client) -> tuple[dict[tuple[str, str], str], set[tuple[str, str]]]:
    """(kind, config_id) -> the id of the first entity with it, and those more than one has."""
    ids: dict[tuple[str, str], str] = {}
    doubled = set()
    for entity in client.entities.values():
        key = _key_of(entity)
        if key is not None and ids.setdefault(key, entity.id) != entity.id:
            doubled.add(key)
    return ids, doubled


def _describe(client: Client, ids: dict[tuple[str, str], str]) -> dict[str, list[dict[str, Any]]]:
    """The catalogue: what can be done with each of the neighbour's entities, as plain JSON."""
    lists: dict[str, list[dict[str, Any]]] = {"outputs": [], "covers": [], "inputs": []}
    for (kind, config_id), entity_id in ids.items():
        entity = client.entities[entity_id]
        entry: dict[str, Any] = {"id": config_id, "name": entity.name or config_id}
        if kind == OUTPUT:
            entry["type"] = entity.platform
            if entity.platform == LIGHT:
                entry["supports_brightness"] = entity.brightness
        elif kind == COVER:
            entry["kind"] = "venetian" if entity.tilt else "time"
            entry["supports_tilt"] = entity.tilt
            entry["supports_position"] = entity.position
        else:
            entry["mode"] = "event" if entity.platform == EVENT_ENTITY else "binary_sensor"
            entry["device_class"] = entity.device_class
            if entity.platform == EVENT_ENTITY:
                entry["event_types"] = list(entity.event_types)
        lists[f"{kind}s"].append(entry)
    return lists


def catalogue_of(client: Client) -> dict[str, list[dict[str, Any]]]:
    """The catalogue of the controller a client is connected to."""
    return _describe(client, _ids_of(client)[0])


def _refused_as_full(error: BoneIOError) -> bool:
    """Whether the neighbour serves as many clients as it takes; the library tells that only in the error's text."""
    return isinstance(error, CannotConnect) and str(error).endswith("HTTP 503")


class _AnotherController(CannotConnect):
    """Who has the certificate and takes the key told another serial."""


def link_after(error: BoneIOError) -> LinkState:
    """The link an attempt to connect that ended with ``error`` leaves."""
    if isinstance(error, InvalidAuth):
        return LinkState.PAIR_AGAIN
    if isinstance(error, UnsupportedVersion):
        return LinkState.VERSION
    if isinstance(error, CertificateError):
        return LinkState.CERTIFICATE_CHANGED
    if isinstance(error, Forbidden):
        return LinkState.API_OFF
    return LinkState.FULL if _refused_as_full(error) else LinkState.OFFLINE


class BoneioApiDevice(RemoteDevice):
    """A paired boneIO Black, connected to over its native API.

    Args:
        id: Id of the remote device in the configuration.
        name: Human-readable name.
        host: Address of the neighbour in the configuration.
        port: Its HTTPS port there.
        serial: Its serial; another controller at that address is not used.
        store: Where its key, authority and catalogue are kept.
    """

    reports_before_answer = True

    def __init__(self, id: str, name: str, host: str, port: int, serial: str, store: ControllerStore) -> None:
        super().__init__(id, name, RemoteDeviceProtocol.BONEIO_API, RemoteDeviceType.BONEIO_BLACK)
        self.link = LinkState.OFFLINE
        self._link_at = time.monotonic()
        self._host = host
        self._port = port
        #: The address in use: that of the configuration, or one the neighbour was found at.
        self._at = (host, port)
        #: Where a hello told the right serial last, if that is not the address of the configuration.
        self._moved: tuple[str, int] | None = None
        #: What the last attempt at each address ended with, since the last connection.
        self._said: dict[tuple[str, int], LinkState] = {}
        #: When it was last looked for on the network.
        self._searched = -math.inf
        self._serial = serial
        self._store = store
        #: Id of the key in use.
        self._key_id: str | None = None
        self._task: asyncio.Task[None] | None = None
        #: ``_task``, and those before it that are still ending.
        self._tasks: set[asyncio.Task[None]] = set()
        #: Expires, and so ends the task, once the link is given up.
        self._attempts = asyncio.timeout(None)
        self._client: Client | None = None
        #: Done once the attempt or the connection under way is over: what else the client tells of it does not count.
        self._over: asyncio.Future[BoneIOError]
        #: Held while a renewed key is stored.
        self._storing = asyncio.Lock()
        #: Stops listening to the client.
        self._leave: Callable[[], None] | None = None
        #: Ends the time a reconnect on purpose may take.
        self._reconnecting: asyncio.TimerHandle | None = None
        #: Not set during such a reconnect.
        self._settled = asyncio.Event()
        self._settled.set()
        #: The client's entities are those of the open connection.
        self._loaded = False
        #: (kind, config_id) -> the entity's id in the API.
        self._ids: dict[tuple[str, str], str] = {}
        self._doubled: set[tuple[str, str]] = set()
        self._listeners: dict[tuple[str, str], _Listener] = {}
        #: Kind of the state callback registered last for an id, which is whose availability is registered next.
        self._registered: dict[str, str] = {}
        #: As stored, or as read last from the neighbour.
        self._catalogue: dict[str, list[dict[str, Any]]] = {}
        #: The lists of the live entities, until these change.
        self._live: dict[str, list[dict[str, Any]]] | None = None
        self._catalogue_changed = asyncio.Event()
        self._silent_until = 0.0
        #: The (kind, id) of listeners a command was not sent for since they were last told available.
        self._missed: set[tuple[str, str]] = set()
        #: The inputs warned of on this connection as not there.
        self._absent: set[str] = set()
        #: The same of a command that was sent and not answered on this connection.
        self._unanswered: set[tuple[str, str]] = set()
        #: Counts the commands sent.
        self._sent = 0
        #: Output -> the number of the last command sent that turns it on, until an answer or the next snapshot.
        #: The neighbour takes the commands of a connection in turn, so an answer settles those before it too. A
        #: snapshot does not quite: a command may outlast a loss and return shorter than itself.
        self._turning_on: dict[str, int] = {}
        #: The neighbour had finished starting when last heard; it does so once a run.
        self._was_ready = False
        #: The clock of the neighbour on this connection: after a restart it is another one.
        self._clock = _NeighbourClock()
        #: Input -> (number, whether its first report was in time, when it was heard) of its last press; a reload of
        #: the inputs keeps it.
        self._presses: dict[str, tuple[int, bool, float]] = {}
        #: When the neighbour last sent anything.
        self._heard = 0.0
        #: Entity id -> the brightness or tilt just asked for, until the entity's next state.
        self._assumed: dict[str, int] = {}

    def is_at(self, host: str, port: int, serial: str) -> bool:
        """Whether this is the device for that controller at that address in the configuration."""
        return (self._host, self._port, self._serial) == (host, port, serial)

    @property
    def serial(self) -> str:
        """The neighbour's serial, as the configuration has it."""
        return self._serial

    @property
    def reachable(self) -> bool:
        return self.link is LinkState.CONNECTED

    @property
    def since(self) -> datetime:
        """When the link came into its state, by the clock as it is now: that at the start may have been wrong."""
        return datetime.now(UTC) - timedelta(seconds=time.monotonic() - self._link_at)

    @property
    def followed(self) -> tuple[str, int] | None:
        """The address it is connected at, if that is not the one in the configuration."""
        return self._at if self.link is LinkState.CONNECTED and self._at != (self._host, self._port) else None

    @property
    def goes_on(self) -> bool:
        """Whether it is connected with the stored key, or connecting again on purpose, which is no loss yet."""
        up = self.link is LinkState.CONNECTED or (self.link is LinkState.CONNECTING and not self._settled.is_set())
        return up and self._key_id == self._store.key_id(self._serial)

    # Connection.

    async def start_connection(self) -> None:
        """Connect in the background, and keep connected; nothing if that is under way already.

        Every connection still ending is waited for in the background too, as its end clears what this one uses.
        """
        previous = self._task
        if previous is not None and not previous.done():
            if not previous.cancelling() and not self._given_up:
                return
            self._stop_listening()
        self._attempts = asyncio.timeout(None)
        self._set_link(LinkState.CONNECTING)
        self._task = asyncio.create_task(self._run(list(self._tasks)))
        self._tasks.add(self._task)
        self._task.add_done_callback(self._tasks.discard)

    async def disconnect(self, *, tell: bool = True) -> None:
        """End the connection, or the attempt at one, tell everything unavailable, and drop every callback.

        With ``tell`` false only inputs are told: this controller stops, the neighbour is not lost.

        All but the wait for the end is done at once, so a connection started meanwhile keeps its callbacks.
        """
        self._stop_listening()
        if not tell:
            self._listeners = {key: listener for key, listener in self._listeners.items() if key[0] == INPUT}
        self._lost()
        self._listeners.clear()
        self._registered.clear()
        self._missed.clear()
        self._unanswered.clear()
        self._set_link(LinkState.OFFLINE)
        # Cancelled once: a second cancel would cut its clean-up short.
        if self._task is not None and not self._task.cancelling():
            self._task.cancel()
        if self._tasks:
            await asyncio.wait([*self._tasks])

    def _stop_listening(self) -> None:
        if self._leave is not None:
            self._leave()
            self._leave = None

    async def _run(self, ending: list[asyncio.Task[None]]) -> None:
        if ending:
            await asyncio.wait(ending)
        with suppress(TimeoutError):
            async with self._attempts:
                await self._connect()

    async def _connect(self) -> None:
        """Hold a client until cancelled, or until ``_attempts`` expires."""
        prepared = await asyncio.to_thread(self._prepare)
        if isinstance(prepared, LinkState):
            self._set_link(prepared)
            return
        key, tls, pinned, self._catalogue = prepared
        self._key_id = key.id
        self._at, self._moved = (self._host, self._port), None
        self._said.clear()
        async with aiohttp.ClientSession() as session:
            try:
                client = Client(session, self._host, key, tls=tls, port=self._port, on_new_key=self._keep_key)
            except ValueError:
                _LOGGER.error("'%s' has no address to connect to: %s port %s", self.name, self._host, self._port)
                self._set_link(LinkState.OFFLINE)
                self._give_up()
                return
            self._over = asyncio.get_running_loop().create_future()
            self._leave = client.listen(self._on_message)
            self._client = client
            try:
                async with asyncio.TaskGroup() as tasks:
                    tasks.create_task(self._keep_catalogue(client))
                    await self._keep_connected(client, pinned)
            finally:
                await client.stop()
                self._lost()
                self._client = None

    def _prepare(self) -> tuple[Key, ssl.SSLContext | None, bool, dict[str, list[dict[str, Any]]]] | LinkState:
        """The key, trust, whether that is in a stored authority, and catalogue; or the link when it has to be paired.

        In a thread.
        """
        controller = self._store.get(self._serial)
        if controller is None:
            return LinkState.NOT_PAIRED
        try:
            tls, pinned = _tls_context(controller.ca), controller.ca is not None
            return Key.from_dict(controller.key), tls, pinned, controller.catalogue
        except BoneIOError as err:
            _LOGGER.warning("The stored pairing of '%s' cannot be used: %s", self.name, type(err).__name__)
            return LinkState.PAIR_AGAIN

    async def _keep_connected(self, client: Client, may_follow: bool) -> None:
        """Connect, and again after each loss, until the link is given up.

        The client is stopped between attempts, so a new address is no reconnect on purpose. Found addresses are
        tried one right after another, before the next turn of the known ones.
        """
        clock = asyncio.get_running_loop().time
        configured = self._at
        #: Found, and not tried yet.
        found: list[tuple[str, int]] = []
        #: Found, and may be the neighbour that is still starting: they take turns too.
        waiting: set[tuple[str, int]] = set()
        failures = 0
        #: Address -> how often it failed since the last connection, and when it may be tried again.
        failed: Counter[tuple[str, int]] = Counter()
        due: dict[tuple[str, int], float] = {}
        while True:
            self._over = asyncio.get_running_loop().create_future()
            try:
                await client.start()
                if self._over.done():
                    raise self._over.result()
                failures = 0
                for kept in (found, waiting, failed, due):
                    kept.clear()
                error = await self._over
            except BoneIOError as err:
                error = err
                failures += 1
                failed[self._at] += 1
            async with self._storing:
                # Stopped before that ends, the client would go on with the old key, and the store with the new one.
                pass
            await client.stop()
            proven = self._at in (configured, self._moved)
            if not self._given_up:
                self._failed(error, final=proven)
            if self._given_up:
                return
            pause = due[self._at] = clock() + aioboneio_client._delay(error, max(failed[self._at] - 1, 0))
            waiting.discard(self._at)
            if not proven and link_after(error) in _MAY_START and not isinstance(error, _AnotherController):
                waiting.add(self._at)
            busy = isinstance(error, RateLimited) or _refused_as_full(error)
            if busy or self._at == self._moved:
                # The neighbour was found: the rest are its other addresses, or not it.
                found.clear()
            if may_follow and failures >= ATTEMPTS:
                if not busy and not found and clock() - self._searched >= SEARCH_SECONDS:
                    self._searched = clock()
                    if announced := await self._search():
                        found = [at for at in announced if at not in waiting]
                        waiting.intersection_update(announced)
                    self._said = {at: link for at, link in self._said.items()
                                  if at in (configured, self._moved) or at in waiting}
                if found:
                    self._go_to(client, found.pop(0))
                    continue
                others = waiting if self._moved is None else waiting | {self._moved}
                if due.get(configured, 0.0) <= clock():
                    self._go_to(client, configured)
                else:
                    self._go_to(client, min((configured, *others), key=lambda at: due.get(at, 0.0)))
            if not busy:
                pause = due.get(self._at, 0.0)
            await asyncio.sleep(max(pause - clock(), 0.0))

    async def _search(self) -> list[tuple[str, int]]:
        """Where the neighbour's serial is announced, but for the known addresses. Nothing there is proven."""
        found = [
            (seen.host, seen.port)
            for seen in await browse()
            if seen.api and seen.https and serial_key(seen.serial) == serial_key(self._serial)
        ]
        found = [at for at in found if at not in ((self._host, self._port), self._moved)]
        # Any of too many, so that no flood of them hides the neighbour for good.
        return found if len(found) <= MAX_FOUND else random.sample(found, MAX_FOUND)

    def _go_to(self, client: Client, at: tuple[str, int]) -> None:
        self._at = at
        client.set_address(*at)

    def _failed(self, error: BoneIOError, *, final: bool = True) -> None:
        """Say what the attempt or the connection ended with. Unless ``final``, more are made whatever it was."""
        link = self._said[self._at] = link_after(error)
        self._set_link(min(self._said.values(), key=_TELLING.index))
        if final and link in _GIVEN_UP:
            self._give_up()

    @property
    def _given_up(self) -> bool:
        return self._attempts.when() is not None

    def _give_up(self) -> None:
        if not self._given_up:
            self._attempts.reschedule(asyncio.get_running_loop().time())

    def _set_link(self, link: LinkState) -> None:
        if link is self.link:
            return
        self.link, self._link_at = link, time.monotonic()
        self._note_reached(link is LinkState.CONNECTED)
        if link is LinkState.NOT_PAIRED:
            _LOGGER.warning("Remote device '%s' (%s): not paired; pair it in Settings > Connections > Remote devices",
                            self.id, self._host)
            return
        level = logging.INFO if link in (LinkState.CONNECTING, LinkState.CONNECTED) else logging.WARNING
        _LOGGER.log(level, "Link to boneIO Black '%s' (%s): %s", self.name, self._at[0], link)

    async def _keep_key(self, key: Key) -> None:
        """Store the renewed key; the client uses it once this returned."""
        if self._given_up or self._over.done():
            raise RuntimeError("the key was renewed by another controller")
        async with self._storing:
            await asyncio.to_thread(self._store.set_key, self._serial, key.to_dict(), self._key_id)
            self._key_id = key.id

    async def _keep_catalogue(self, client: Client) -> None:
        """Store what the neighbour has after each burst of changes, unless it is still starting."""
        while True:
            await self._catalogue_changed.wait()
            await asyncio.sleep(CATALOGUE_DELAY)
            self._catalogue_changed.clear()
            if not (self._loaded and client.ready):
                continue
            self._catalogue = self._live_lists(client)
            try:
                await asyncio.to_thread(self._store.set_catalogue, self._serial, self._catalogue)
            except (ControllerStoreError, KeyError) as err:
                _LOGGER.warning(
                    "Could not store the outputs, covers and inputs of '%s': %s", self.name, type(err).__name__)

    # What the neighbour says.

    def _on_message(self, message: Message) -> None:
        self._take(message)
        if self._loaded:
            for key in list(self._missed):
                self._tell_reachable(key)

    def _take(self, message: Message) -> None:
        over = self._given_up or self._over.done()
        if isinstance(message, Disconnected):
            if message.error is None and message.retrying and not over:
                self._reconnect()
                return
            self._lost()
            if over:
                return
            if message.error is not None:
                # Told only once a hello had the right serial, so it is the neighbour's own word.
                self._failed(message.error)
                self._over.set_result(message.error)
            else:
                self._set_link(LinkState.OFFLINE)
            return
        if over:
            return
        self._was_heard()
        if isinstance(message, Connected):
            configured = (self._host, self._port)
            if serial_key(message.hello.serial) != serial_key(self._serial):
                _LOGGER.warning(
                    "'%s' is another controller: %s, not %s", self._at[0], message.hello.serial, self._serial)
                if self._at == configured:
                    self._set_link(LinkState.PAIR_AGAIN)
                    self._give_up()
                else:
                    self._over.set_result(_AnotherController())
                return
            if self._at not in (configured, self._moved):
                _LOGGER.info("'%s' is now at %s:%s; the configuration has %s:%s", self.name, *self._at, *configured)
            self._moved = None if self._at == configured else self._at
            self._clock = _NeighbourClock()
            if self._was_ready and not message.hello.ready:
                _restarts[serial_key(self._serial)] += 1
            self._was_ready = message.hello.ready
        elif isinstance(message, SnapshotLoaded):
            self._end_reconnect()
            self._loaded = True
            self._said.clear()
            self._assumed.clear()
            self._turning_on.clear()
            for entity in self._client.entities.values() if self._client is not None else ():
                if entity.extra.get("clock") is True:
                    self._lateness(entity)
            self._index()
            self._set_link(LinkState.CONNECTED)
            for key, listener in list(self._listeners.items()):
                self._tell_state(key, listener, snapshot=True)
            self._tell_availability()
            self._absent.clear()
            self._warn_of_absent()
            self._catalogue_changed.set()
        elif isinstance(message, ControllerReady):
            self._was_ready = True
            self._warn_of_absent()
            self._catalogue_changed.set()
        elif isinstance(message, StateChanged):
            late = self._lateness(message.entity)
            self._assumed.pop(message.entity.id, None)
            key = _key_of(message.entity)
            if key is not None and self._ids.get(key) == message.entity.id and (listener := self._listeners.get(key)):
                self._tell_state(key, listener, late=late)
                self._tell_availability(key)
        elif isinstance(message, EventFired):
            self._tell_event(message, self._seconds_late(message.attributes.get("at")))
        elif isinstance(message, EntityAdded | EntityUpdated | EntityRemoved) and self._loaded:
            before = self._ids
            self._index()
            for key, listener in list(self._listeners.items()):
                if before.get(key) != self._ids.get(key):
                    listener.forget()
                    self._tell_state(key, listener)
            self._tell_availability()
            if isinstance(message, EntityUpdated) and (key := _key_of(message.entity)) is not None and key[0] == COVER:
                listener = self._listeners.get(key)
                if listener is not None and listener.available and listener.on_availability is not None:
                    self._tell(listener.on_availability, True)  # it may have slats now
            self._catalogue_changed.set()

    def _lateness(self, entity: Entity) -> float:
        """How many seconds late a state just received is; the clock's own is told by its value."""
        return self._seconds_late((entity.state or {}).get("value" if entity.extra.get("clock") is True else "at"))

    def _seconds_late(self, made: Any) -> float:
        """How many seconds late what was ``made`` then is; 0 without a time."""
        return self._clock.late(made, _now_ms()) if type(made) is int else 0.0

    def _was_heard(self) -> None:
        self._heard = asyncio.get_running_loop().time()
        self._silent_until = 0.0

    def _reconnect(self) -> None:
        """The client connects again on purpose: commands wait, and only inputs are told unless it takes too long."""
        self._set_link(LinkState.CONNECTING)
        self._loaded = False
        for key in [key for key in self._listeners if key[0] == INPUT]:
            self._tell_availability(key)
        self._settled.clear()
        # No answer comes any more, and the snapshot tells first what they did.
        self._missed |= self._unanswered
        self._unanswered.clear()
        if self._reconnecting is None:
            self._reconnecting = asyncio.get_running_loop().call_later(RECONNECT_SECONDS, self._lost)

    def _end_reconnect(self) -> None:
        if self._reconnecting is not None:
            self._reconnecting.cancel()
            self._reconnecting = None
        self._settled.set()

    def _lost(self) -> None:
        self._end_reconnect()
        self._unanswered.clear()
        self._loaded = False
        self._assumed.clear()
        for listener in self._listeners.values():
            listener.forget()
        self._tell_availability()

    def _index(self) -> None:
        """Find each entity by (kind, config_id) again; of two with the same the first stays."""
        self._ids, doubled = _ids_of(self._client) if self._client is not None else ({}, set())
        self._live = None
        for key in sorted(doubled - self._doubled):
            _LOGGER.warning("'%s' has two entities of the kind %s with the id '%s'; using the first", self.name, *key)
        self._doubled |= doubled

    def _entity(self, key: tuple[str, str]) -> Entity | None:
        """The entity as last told on the open connection."""
        if self._client is None or not self._loaded:
            return None
        return self._client.entities.get(self._ids.get(key, ""))

    # Callbacks.

    def _tell(self, callback: Callable[..., None], *args: Any) -> None:
        try:
            callback(*args)
        except Exception:
            _LOGGER.exception("A callback of remote device '%s' failed", self.name)

    def _tell_state(
        self, key: tuple[str, str], listener: _Listener, snapshot: bool = False, late: float = 0.0
    ) -> None:
        """Pass the entity's state on if it is available and its state is known; one from a snapshot, if it is news.

        An input's from a snapshot was not seen changing. ``late``: how many seconds late it is.
        """
        entity = self._entity(key)
        if entity is None or not entity.available:
            listener.forget()
            return
        if listener.on_state is None:
            return
        state = entity.state or {}
        on = state.get("open" if entity.platform == VALVE else "on")
        if key[0] == INPUT:
            if on != listener.on:
                # A state that becomes known was not seen changing.
                learnt, listener.on = snapshot or listener.on is None, on
                if on is not None:
                    too_late = late > MAX_LATE and not learnt
                    if too_late:
                        self._log_late(logging.INFO, "on" if on else "off", key[1], late)
                    self._tell(listener.on_state, on, learnt, too_late)
                elif listener.on_availability is not None:
                    self._tell(listener.on_availability, False)
            return
        if key[0] == COVER:
            cover = _cover_state(state)
            told = None if cover is None else (cover,)
        else:
            told = None if on is None else (on, state.get("brightness"))
        if told is not None and not (snapshot and told == listener.told):
            listener.told = told
            self._tell(listener.on_state, *told)

    def _tell_availability(self, only: tuple[str, str] | None = None) -> None:
        """Tell each listener, or that of ``only``, whether its entity is available, if that changed."""
        for key in [*self._listeners] if only is None else [only]:
            listener, available = self._listeners.get(key), self._available(key)
            if listener is None or listener.available == available:
                continue
            listener.available = available
            if available:
                self._missed.discard(key)
            if listener.on_availability is not None:
                self._tell(listener.on_availability, available)

    def _tell_reachable(self, key: tuple[str, str]) -> None:
        """Tell the listener of a command that was not sent, if its entity is available, that it is."""
        if not self._available(key):
            return
        self._missed.discard(key)
        if (listener := self._listeners.get(key)) is not None and listener.on_availability is not None:
            self._tell(listener.on_availability, True)

    def _available(self, key: tuple[str, str]) -> bool:
        entity = self._entity(key)
        return entity is not None and entity.available

    def _tell_event(self, message: EventFired, late: float) -> None:
        entity = self._client.entities.get(message.entity_id) if self._client is not None else None
        key = _key_of(entity) if entity is not None else None
        if key is None or self._ids.get(key) != message.entity_id:
            return
        listener = self._listeners.get(key)
        if listener is not None and listener.on_event is not None:
            duration = message.attributes.get("duration")
            duration = duration if isinstance(duration, int | float) else None
            # It counts from 1 again after a restart: the same number is then another press.
            seq = None if message.seq is None else (_restarts[serial_key(self._serial)] << 32) + message.seq
            too_late = self._too_late(key[1], message.event_type, seq, late)
            if too_late is not None:
                self._tell(listener.on_event, message.event_type, duration, seq, too_late)

    def _too_late(self, input_id: str, event_type: str, seq: int | None, late: float) -> bool | None:
        """Whether a report of a press is too late to act on, as every one is of a press whose first was.

        None for a late one of a press that was not: it tells nothing new.
        """
        number, passed, heard = self._presses.get(input_id, (None, False, 0.0))
        known = seq is not None and seq == number and self._heard - heard <= HOLD_SECONDS
        if not known:
            passed = late <= MAX_LATE
        if seq is not None:
            self._presses[input_id] = (seq, passed, self._heard)
        if passed and late <= MAX_LATE:
            return False
        self._log_late(logging.DEBUG if known else logging.WARNING, event_type, input_id, late)
        return None if passed else True

    def _log_late(self, level: int, what: str, input_id: str, late: float) -> None:
        _LOGGER.log(
            level, "'%s' of input '%s' of '%s' came %.1f s late; no action runs for it",
            what, input_id, self.name, late)

    def _register_state(self, kind: str, entity_id: str, callback: Callable[..., None]) -> None:
        key = (kind, entity_id)
        listener = self._listeners.setdefault(key, _Listener())
        if listener.on_state is not None:
            _LOGGER.warning(
                "%s '%s' of '%s' is used by more than one entry of remote_outputs: only the last of them follows it",
                kind.capitalize(), entity_id, self.name,
            )
        listener.on_state = callback
        listener.forget()
        self._registered[entity_id] = kind
        self._tell_state(key, listener)

    def _unregister(self, kind: str, entity_id: str) -> None:
        self._listeners.pop((kind, entity_id), None)
        self._missed.discard((kind, entity_id))
        self._unanswered.discard((kind, entity_id))
        if self._registered.get(entity_id) == kind:
            del self._registered[entity_id]

    def register_output_callback(self, entity_id: str, callback: Callable[[bool, int | None], None]) -> None:
        """``callback(is_on, brightness)`` on every state of the output, and at once if it is known.

        ``brightness`` is 0-255 or None.
        """
        self._register_state(OUTPUT, entity_id, callback)

    def unregister_output_callback(self, entity_id: str) -> None:
        """Drop the output's callbacks, that of its availability too."""
        self._unregister(OUTPUT, entity_id)

    def register_cover_callback(self, cover_id: str, callback: Callable[[dict[str, Any]], None]) -> None:
        """``callback(state)`` on every state of the cover, and at once if it is known.

        ``state`` has ``position`` and ``tilt`` (0.0-1.0 or None) and ``current_operation`` (0 idle, 1 opening,
        2 closing).
        """
        self._register_state(COVER, cover_id, callback)

    def unregister_cover_callback(self, cover_id: str) -> None:
        """Drop the cover's callbacks, that of its availability too."""
        self._unregister(COVER, cover_id)

    def register_availability_callback(self, entity_id: str, callback: Callable[[bool], None]) -> None:
        """``callback(available)`` now and on every change; during a reconnect on purpose, once that is over.

        For the output or the cover of this id, whichever had its state callback registered last.
        """
        key = (self._registered.get(entity_id, OUTPUT), entity_id)
        self._register_availability(key, callback)

    def _register_availability(self, key: tuple[str, str], callback: Callable[[bool], None]) -> None:
        listener = self._listeners.setdefault(key, _Listener())
        listener.on_availability = callback
        if key[0] != INPUT and not self._settled.is_set():
            listener.available = None
            return
        listener.available = self._available(key)
        self._tell(callback, listener.available)

    def register_input_callback(
        self,
        input_id: str,
        on_state: Callable[[bool, bool, bool], None],
        on_event: Callable[[str, float | None, int | None, bool], None],
        on_link: Callable[[bool], None],
    ) -> None:
        """Follow an input of the neighbour.

        ``on_state(on, learnt, late)``: ``learnt`` for a state read, not seen changing. ``on_event(event_type,
        duration, seq, late)``: a press as it happens; reports of one hold have the same ``seq``. ``late`` for a
        change or a press told too late to act on. ``on_link(up)``: whether the input is
        available, now and on every change; a reconnect on purpose is one, as a release may fall into it. A sensor
        whose state becomes unknown is told as not up; its next state then as learnt.
        """
        key = (INPUT, input_id)
        listener = self._listeners[key] = _Listener(on_state=on_state, on_event=on_event)
        self._tell_state(key, listener)
        self._register_availability(key, on_link)
        self._warn_of_absent()

    def unregister_input_callback(self, input_id: str) -> None:
        self._listeners.pop((INPUT, input_id), None)

    def _warn_of_absent(self) -> None:
        """Name each input followed that the neighbour, once it finished starting, does not have; once a connection."""
        if self._client is None or not self._loaded or not self._client.ready:
            return
        for kind, input_id in self._listeners:
            if kind == INPUT and (kind, input_id) not in self._ids and input_id not in self._absent:
                self._absent.add(input_id)
                _LOGGER.warning("'%s' has no input '%s'; it is used once it appears there", self.name, input_id)

    # What the neighbour has.

    def _live_lists(self, client: Client) -> dict[str, list[dict[str, Any]]]:
        if self._live is None:
            self._live = _describe(client, self._ids)
        return self._live

    def _listed(self, what: str) -> list[dict[str, Any]]:
        """Live from a neighbour that finished starting, else as last stored."""
        client = self._client
        live = client is not None and self._loaded and client.ready
        return (self._live_lists(client) if live else self._catalogue).get(what, [])

    @property
    def outputs(self) -> list[dict[str, Any]]:
        """The neighbour's outputs, groups and virtual switches."""
        return self._listed("outputs")

    @property
    def covers(self) -> list[dict[str, Any]]:
        """The neighbour's covers and cover groups."""
        return self._listed("covers")

    @property
    def inputs(self) -> list[dict[str, Any]]:
        """The neighbour's inputs."""
        return self._listed("inputs")

    def to_dict(self) -> dict[str, Any]:
        return {**super().to_dict(), "link": self.link.value,
                "outputs": self.outputs, "covers": self.covers, "inputs": self.inputs}

    def cover_state(self, cover_id: str) -> dict[str, Any] | None:
        """The cover's state as its callback takes it; None while it is not known or the cover cannot be reached."""
        entity = self._entity((COVER, cover_id))
        return _cover_state(entity.state or {}) if entity is not None and entity.available else None

    # Commands.

    async def control_output(
        self,
        output_id: str,
        action: str,
        message_bus: MessageBus | None = None,
        brightness: int | None = None,
        brightness_step: int | float | None = None,
    ) -> bool:
        """Do an output action (ON, OFF, TOGGLE, SET_BRIGHTNESS, BRIGHTNESS_*).

        ``brightness`` is 0-255, the step percent.
        """
        key, deadline = (OUTPUT, output_id), self._deadline()
        entity = await self._target(key, deadline)
        if entity is None:
            return False
        plan = _output_plan(entity, action, brightness, brightness_step, self._assumed.get(entity.id))
        return await self._do(key, entity, action, plan, deadline)

    async def control_cover(
        self, cover_id: str, action: str, message_bus: MessageBus | None = None, **kwargs: Any
    ) -> bool:
        """Do a cover action (``const.cover_actions``), with position, tilt_position, tilt_step or always_open_till."""
        key, deadline = (COVER, cover_id), self._deadline()
        entity = await self._target(key, deadline)
        if entity is None:
            return False
        plan = _cover_plan(entity, action, self._assumed.get(entity.id), **kwargs)
        return await self._do(key, entity, action, plan, deadline)

    @staticmethod
    def _deadline() -> float:
        return asyncio.get_running_loop().time() + COMMAND_TIMEOUT

    async def _target(self, key: tuple[str, str], deadline: float) -> Entity | None:
        """The entity to command, once a reconnect on purpose is over."""
        if not self._settled.is_set():
            with suppress(TimeoutError):
                async with asyncio.timeout_at(deadline):
                    await self._settled.wait()
        entity = self._entity(key)
        if entity is None:
            self._not_sent(key)
            why = f"it has no such {key[0]}" if self._loaded else f"the link is {self.link}"
            _LOGGER.warning("Cannot command %s '%s' of '%s': %s", *key, self.name, why)
        return entity

    def _not_sent(self, key: tuple[str, str]) -> None:
        if key in self._listeners:
            self._missed.add(key)

    async def _do(
        self, key: tuple[str, str], entity: Entity, action: str, plan: Plan | None, deadline: float
    ) -> bool:
        """Send the command and wait for the answer, which says it was taken, not that it had an effect."""
        client = self._client
        if plan is None or client is None:
            _LOGGER.warning("'%s' of '%s' cannot do %s now", entity.id, self.name, action)
            return False
        if plan is _NOTHING:
            return True
        clock = asyncio.get_running_loop().time
        sent = clock()
        if sent < self._silent_until or sent >= deadline:
            self._not_sent(key)
            _LOGGER.debug("'%s' does not answer; %s of %s not sent", self.name, action, entity.id)
            return False
        command, args = plan
        if not _ends(entity, command) and (there := self._clock.read(_now_ms())) is not None:
            args = args | {"before": round(there + (deadline - sent + COMMAND_GRACE) * 1000)}
        level = args.get("brightness", args.get("tilt"))
        if level is None:
            self._assumed.pop(entity.id, None)
        else:
            self._assumed[entity.id] = level
        self._sent += 1
        number = self._sent
        if command in ("turn_on", "toggle", "open") and key[0] == OUTPUT:
            self._turning_on[key[1]] = number
        try:
            async with asyncio.timeout_at(deadline):
                await client.command(entity.id, command, args or None)
        except TimeoutError:
            # Heard since, it is busy, not silent; and after a wait for the link it had little time to answer.
            if self._heard <= sent and deadline - sent > COMMAND_TIMEOUT / 2:
                self._silent_until = clock() + FAIL_FAST_SECONDS
            if key in self._listeners:
                self._unanswered.add(key)
            _LOGGER.warning("'%s' did not answer %s of %s in time", self.name, action, entity.id)
        except CommandError as err:
            self._was_heard()
            self._settle(number)
            _LOGGER.warning("'%s' refused %s of %s: %s", self.name, action, entity.id, err.code)
        except BoneIOError as err:
            self._not_sent(key)
            _LOGGER.warning("%s of %s did not reach '%s': %s", action, entity.id, self.name, type(err).__name__)
        else:
            self._was_heard()
            self._settle(number)
            return True
        self._assumed.pop(entity.id, None)
        return False

    def _settle(self, number: int) -> None:
        self._turning_on = {output: sent for output, sent in self._turning_on.items() if sent > number}

    def may_still_turn_on(self, output_id: str) -> bool:
        """Whether a command sent to the output that turns it on was not answered, so may be carried out yet."""
        return output_id in self._turning_on


def _cover_state(state: Any) -> dict[str, Any] | None:
    """A cover's state as ``RemoteCoverOutput`` takes it; None while neither its position nor its movement is known."""
    position, tilt, movement = state.get("position"), state.get("tilt"), state.get("state")
    if position is None and movement is None:
        return None
    return {
        "position": None if position is None else position / 100,
        "tilt": None if tilt is None else tilt / 100,
        "current_operation": {OPENING: 1, CLOSING: 2}.get(movement, 0),
    }


def _ends(entity: Entity, command: str) -> bool:
    """Whether the command stops or turns off: better late than never. A cover's ``close`` starts it moving."""
    return command in ("turn_off", "stop") or (command == "close" and entity.platform == VALVE)


def _output_plan(
    entity: Entity, action: str, brightness: int | None, brightness_step: float | None, assumed: int | None
) -> Plan | None:
    """The command that does an output action, or None when nothing the entity offers does.

    A step is 10 percent unless given and starts from ``assumed``, the
    brightness just asked for, or else from the one last told; from off it
    starts at 0. An output that does not dim is just turned on.
    """
    action = action.upper()
    state = entity.state or {}
    valve = entity.platform == VALVE
    on, off = ("open", "close") if valve else ("turn_on", "turn_off")
    is_on = state.get("open" if valve else "on")

    def dimmed(level: float) -> Plan:
        level = max(0, min(255, round(level)))
        if not level:
            return off, {}
        return on, {"brightness": level} if entity.brightness else {}

    if action == "OFF" or (action == "TOGGLE" and brightness and is_on):
        return off, {}
    if action == "TOGGLE" and not brightness:
        if "toggle" in entity.commands:
            return "toggle", {}
        return None if is_on is None else (off if is_on else on, {})
    if action in ("ON", "TOGGLE"):
        return (on, {}) if brightness is None else dimmed(brightness)
    if action == "SET_BRIGHTNESS":
        return None if brightness is None else dimmed(brightness)
    current = assumed if assumed is not None else (state.get("brightness") or 0) if is_on else 0
    step = round(255 * (brightness_step or 10) / 100)
    cycle = action.endswith("_CYCLE")
    if action in ("BRIGHTNESS_UP", "BRIGHTNESS_UP_CYCLE"):
        wanted = current + step
        return dimmed(step if cycle and wanted > 255 else wanted)
    if action in ("BRIGHTNESS_DOWN", "BRIGHTNESS_DOWN_CYCLE"):
        if cycle and current <= step:
            return dimmed(255)
        return dimmed(current - step) if current else _NOTHING
    return None


def _cover_plan(
    entity: Entity,
    action: str,
    assumed_tilt: int | None,
    *,
    position: float | None = None,
    tilt_position: float | None = None,
    tilt_step: float | None = None,
    always_open_till: float | None = None,
    **_: Any,
) -> Plan | None:
    """The command that does a cover action, or None when nothing the entity offers does.

    A cover takes the controller's own actions, all but SMART_TOGGLE. A cover
    group takes only open, close, stop, set_position and set_tilt, so the
    rest is worked out from its state.
    """
    action = action.upper()
    if action not in cover_actions:
        return None
    plan = _cover_command(entity, action, assumed_tilt, position, tilt_position, tilt_step, always_open_till)
    return plan if plan is not None and plan[0] in entity.commands else None


def _cover_command(
    entity: Entity,
    action: str,
    assumed_tilt: int | None,
    position: float | None,
    tilt_position: float | None,
    tilt_step: float | None,
    always_open_till: float | None,
) -> Plan | None:
    state = entity.state or {}
    at, movement = state.get("position"), state.get("state")
    moving = movement in (OPENING, CLOSING)
    if position is not None:
        return "set_position", {"position": _percent(position)}
    if tilt_position is not None:
        return "set_tilt", {"tilt": _percent(tilt_position)}
    if action in ("SET_POSITION", "TILT"):
        return None
    if action == "SMART_TOGGLE":
        if moving:
            return "stop", {}
        if at is not None and at <= (50 if always_open_till is None else always_open_till):
            return "open", {}
        action = "TOGGLE"
    stepping = action in ("TILT_STEP_OPEN", "TILT_STEP_CLOSE")
    if action.lower() in entity.commands:
        return action.lower(), {"step": max(1, _percent(tilt_step))} if stepping and tilt_step else {}
    if action in ("TOGGLE", "TOGGLE_OPEN", "TOGGLE_CLOSE"):
        if moving:
            return "stop", {}
        if action == "TOGGLE":
            if at is None and movement is None:
                return None
            action = "TOGGLE_OPEN" if (movement == CLOSED if at is None else at == 0) else "TOGGLE_CLOSE"
        return "open" if action == "TOGGLE_OPEN" else "close", {}
    if action in ("TILT_OPEN", "TILT_CLOSE"):
        return "set_tilt", {"tilt": 100 if action == "TILT_OPEN" else 0}
    if stepping:
        tilt = state.get("tilt") if assumed_tilt is None else assumed_tilt
        if tilt is None:
            return None
        step = tilt_step or DEFAULT_TILT_STEP
        return "set_tilt", {"tilt": _percent(tilt + step if action == "TILT_STEP_OPEN" else tilt - step)}
    return None


def _percent(value: float) -> int:
    return max(0, min(100, round(value)))

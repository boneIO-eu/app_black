"""The native API's socket, ``/api/native/ws``: the protocol of ``docs/NATIVE_API.md``.

No HTTP middleware sees a WebSocket: those built on ``BaseHTTPMiddleware``
(authentication, CSRF, security headers) pass every scope but ``http``
through, and so do CORS and GZip. Only ``TrustedProxyMiddleware``, plain
ASGI, runs first, so ``websocket.client`` is the address the local proxy
forwarded for. Everything else this socket needs it does itself, before
accepting:

- the connection is over TLS (``secure_transport``), before the key is
  looked at or counted;
- the key comes from the ``Authorization`` header only, never the query
  string, and goes through ``check_api_key`` as an HTTP request's does: it is
  current, of the kind that opens this socket, within its rate, and where it
  is used from is noted;
- a refusal is an HTTP response, never an accepted socket closed at once;
- no Origin check: a browser cannot put a header on a WebSocket upgrade and
  there is no cookie to ride on, so a page elsewhere cannot use a key.

Once open, the key is looked at again every RECHECK_SECONDS by the clock and
before each command, so a key revoked or expired, or an owner no longer an
administrator, closes the socket within that time whatever the traffic.

``GET /api/native/pairing`` is the one route here without a login: it tells
a client which authority to pin and the code a person compares with the
panel, and nothing else. Reading that authority asks a root helper, so the
answer is kept and one read serves everybody asking meanwhile.
``POST /api/native/pairing-code`` is an administrator's: it issues the code a
person pastes into the client, for the kind of key the administrator names.
``POST /api/native/pair`` is the other route without a login: the client
proves it knows that code and gets a key, and proves the controller knew it
too.
``GET /api/native/clients`` lists who is connected, for an administrator.
``GET /api/native/areas`` lists the areas the connected clients told of with
``client_areas``, for an administrator to import in the panel: only those of a
key whose ``areas`` permission is on as the list is read.

A client costs the controller at most its outbox (``Client``, bounded by
``bus.MAX_QUEUE``) and one message being read (MAX_MESSAGE; the server
itself refuses a larger frame only at its own, much higher, limit). A client
that cannot keep up is closed, and its slowness is its own: the bus only
queues, and each socket sends from its own task.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import time
from datetime import UTC, datetime
from functools import partial
from typing import Any, Literal

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from fastapi import APIRouter, Request, WebSocket
from pydantic import BaseModel
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.websockets import WebSocketDisconnect

from boneio.core.auth.api_keys import ApiKey, ApiKeyError, KeyScope
from boneio.core.auth.models import Role
from boneio.core.config.models.misc import Area
from boneio.core.config.yaml_util import edit_config_section, load_yaml_file
from boneio.core.native_api.areas import (
    clean_name,
    client_areas,
    entry_id,
    find_area,
    new_area_id,
    normalize,
    target_of,
)
from boneio.core.native_api.bus import MIN_VERSION, VERSION, Client, NativeApiBus, serialize
from boneio.core.native_api.commands import CommandError
from boneio.core.native_api.pairing_code import b64, codes, controller_proof, unb64
from boneio.core.security import certificate as certs
from boneio.webui import security_events
from boneio.webui.middleware import policy
from boneio.webui.middleware.auth import check_api_key, current_key, get_key_store, get_user_store
from boneio.webui.rate_limit import ip_key, key_rate_limiter, pairing_rate_limiter
from boneio.webui.routes.api_keys import _store

_LOGGER = logging.getLogger(__name__)

WS_PATH = "/api/native/ws"
#: Clients served at a time; one more is refused with 503.
MAX_CLIENTS = 8
#: The largest message a client may send, in bytes.
MAX_MESSAGE = 64 * 1024
#: How long one message may take to go out before the client counts as too slow.
SEND_TIMEOUT = 5.0
#: How often an open socket looks at its key again.
RECHECK_SECONDS = 5.0
PAIRING_PATH = "/api/native/pairing"
CLIENTS_PATH = "/api/native/clients"
AREAS_PATH = "/api/native/areas"
PAIRING_CODE_PATH = "/api/native/pairing-code"
PAIR_PATH = "/api/native/pair"
#: The longest name a client may give its key, as a key's own limit.
MAX_NAME = 64
#: How long the pairing answer is kept. Reading it costs a root helper call of
#: seconds; a certificate change from the panel forgets it at once, so the
#: lifetime only bounds a root Caddy replaced behind the application's back.
PAIRING_TTL = 3600.0
#: How long "no authority yet" is kept: shorter, as Caddy makes one soon after a first start.
NOT_READY_TTL = 10.0

router = APIRouter()

_bus: NativeApiBus | None = None
#: The pairing answer, (kept until, status, body), and the read of it in progress.
_pairing: tuple[float, int, dict[str, Any]] | None = None
_pairing_read: asyncio.Task[tuple[int, dict[str, Any]]] | None = None
#: Moves on every forget_pairing, so a read it overtook is not kept.
_pairing_generation = 0


#: The panel's websockets, told when the clients' areas change (``set_websocket_manager``).
_websocket_manager: Any = None
#: Signals still being sent, kept so they are not collected half way.
_signals: set[asyncio.Task[None]] = set()


def set_websocket_manager(manager: Any) -> None:
    """Where ``areas_changed`` tells the panel."""
    global _websocket_manager
    _websocket_manager = manager


def areas_changed() -> None:
    """Tell the open panels that the clients' areas changed, so they read ``listed_client_areas`` again.

    Only that they changed: a viewer's panel gets the signal too, and the
    names are an administrator's. Sent beside, so a slow panel does not hold
    up the client that told them.
    """
    if _websocket_manager is None:
        return
    task = asyncio.get_running_loop().create_task(_websocket_manager.broadcast({"event_type": "client_areas"}))
    _signals.add(task)
    task.add_done_callback(_signals.discard)


def set_native_bus(bus: NativeApiBus | None) -> None:
    """The bus the routes serve; without one none of them is there. Pairing is read afresh."""
    global _bus
    _bus = bus
    forget_pairing()


def native_bus() -> NativeApiBus | None:
    """The bus the routes serve, or None when they are not there."""
    return _bus


def forget_pairing() -> None:
    """Drop the kept pairing answer: the certificate served or the cloud registration changed."""
    global _pairing, _pairing_read, _pairing_generation
    _pairing = None
    _pairing_read = None
    _pairing_generation += 1


def secure_transport(headers: Headers, scheme: str, host: str | None) -> bool:
    """Whether the client reached the controller over TLS.

    A proxy's ``X-Forwarded-Proto`` decides when there is one, every value of
    it ``https``, whoever the peer: forged, it fools only the connection that
    forged it. Without it, an ``https``/``wss`` scheme or a peer on the
    loopback (an SSH tunnel, the test server) is secure; ``host`` is the
    address after ``TrustedProxyMiddleware``.
    """
    forwarded = headers.getlist("x-forwarded-proto")
    if forwarded:
        return all(item.strip().lower() == "https" for value in forwarded for item in value.split(","))
    if scheme in ("https", "wss"):
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


def _https_required() -> JSONResponse:
    return JSONResponse(
        status_code=403,
        content={"detail": "The native API is served over HTTPS only.", "code": "https_required"},
    )


def _not_served() -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": "Not Found"})


@router.get(PAIRING_PATH)
async def native_api_pairing(request: Request) -> JSONResponse:
    """What a client pins before it holds any credential: no login, HTTPS only."""
    if _bus is None:
        return _not_served()
    if not secure_transport(request.headers, request.url.scheme, request.client.host if request.client else None):
        return _https_required()
    try:
        status, body = await pairing_answer(getattr(request.app.state, "config_helper", None))
    except Exception:
        _LOGGER.exception("Could not tell a native API client how to pair")
        return JSONResponse(status_code=500, content={"detail": "Internal error", "code": "internal"})
    return JSONResponse(status_code=status, content=body)


#: Wrong answers forget the kept pairing answer at most this often, so they cannot make the root helper read it again and again.
FORGET_EVERY = 60.0
_forgot_at = float("-inf")


def _forget_pairing_rarely() -> None:
    """``forget_pairing`` for a wrong answer, at most once per FORGET_EVERY.

    A certificate authority replaced behind the application's back must not
    read as a wrong code for an hour.
    """
    global _forgot_at
    now = time.monotonic()
    if now - _forgot_at >= FORGET_EVERY:
        _forgot_at = now
        forget_pairing()


def _error(status: int, code: str, **headers: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": code, "code": code}, headers=headers)


class PairingCodeRequest(BaseModel):
    #: The kind of key the code makes: Home Assistant's, or another controller's.
    scope: Literal[KeyScope.INTEGRATION, KeyScope.CONTROLLER] = KeyScope.INTEGRATION


@router.post(PAIRING_CODE_PATH)
async def native_api_pairing_code(request: Request, body: PairingCodeRequest | None = None) -> Any:
    """Issue the one pairing code, for the administrator asking; it replaces any held.

    An administrator's only (policy), and the native API must be on. Without a
    body the code is for Home Assistant; one that is refused leaves the held
    code as it was.
    """
    if _bus is None:
        return _not_served()
    scope = body.scope if body is not None else KeyScope.INTEGRATION
    code, expires_at = codes.issue(getattr(request.state, "user", None) or "", scope)
    return {"code": code, "expires_at": expires_at}


@router.post(PAIR_PATH)
async def native_api_pair(request: Request) -> Any:
    """Exchange the pairing code for a key, with no login, over HTTPS.

    The client's ``answer`` binds the code to the authority it was shown, so
    one an intruder put in the middle fails here; the ``proof`` returned binds
    it to the key, so a client keeps the key only from a controller that knew
    the code. A wrong answer costs the address one failed attempt and leaves
    the code as it was; the right one uses it up. The key is of the kind the
    code was issued for, whatever the client sends. Neither the code nor an
    answer is logged.
    """
    if _bus is None:
        return _not_served()
    host = request.client.host if request.client else ""
    if not secure_transport(request.headers, request.url.scheme, host):
        return _https_required()
    bucket = ip_key(host)
    if not pairing_rate_limiter.check(bucket):
        return _error(429, "rate_limited", **{"Retry-After": str(pairing_rate_limiter.retry_after(bucket))})
    # Before the body: with no code issued there is nothing a body could pair with.
    if not codes.active():
        return _error(409, "no_pairing_code")
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError
        name, nonce, answer = body["name"], unb64(body["client_nonce"]), unb64(body["answer"])
        if (not isinstance(name, str) or not name.strip() or len(name) > MAX_NAME
                or any(ord(c) < 32 or ord(c) == 127 for c in name) or len(nonce) != 32 or len(answer) != 32):
            raise ValueError
    except (ValueError, KeyError, RecursionError):
        return _error(422, "invalid_request")
    try:
        status, told = await pairing_answer(getattr(request.app.state, "config_helper", None))
        trust = told["trust"] if status == 200 else ""
        der = b"" if told.get("ca") is None else x509.load_pem_x509_certificate(told["ca"].encode()).public_bytes(
            serialization.Encoding.DER)
    except Exception:
        _LOGGER.exception("Could not pair a native API client")
        return _error(500, "internal")
    if status != 200:
        return JSONResponse(status_code=status, content=told)
    verified = codes.verify(trust, der, nonce, answer)
    if verified is None:
        _forget_pairing_rarely()
        if codes.active():
            pairing_rate_limiter.record_failure(bucket)
            return _error(401, "wrong_code")
        return _error(409, "no_pairing_code")
    issuer, raw, scope = verified
    users = get_user_store()
    owner = users.get_user(issuer) if users is not None else None
    if owner is None or owner.role is not Role.ADMIN:
        # The issuer is no longer an administrator: the code is spent with nobody to own what it makes.
        return _error(409, "no_pairing_code")
    try:
        key, secret = await asyncio.to_thread(_store().create, name.strip(), issuer, scope, 365)
    except Exception:
        _LOGGER.exception("Could not make the key for a native API client pairing with a code")
        return _error(500, "internal")
    security_events.emit(
        "api_key_created",
        username=issuer,
        client=host or None,
        where=f"'{key.name}', {key.scope}, until {key.expires_at[:10]}, paired with a code",
    )
    return {"key": key.public(), "secret": secret, "proof": b64(controller_proof(raw, trust, der, nonce, secret))}


@router.get(CLIENTS_PATH)
async def native_api_clients() -> Any:
    """The clients connected now, oldest first: by key, address and since when. An administrator's only.

    On the event loop, where the set of clients changes.
    """
    if _bus is None:
        return _not_served()
    return {"clients": [
        {
            "key_id": client.key_id,
            "address": client.address,
            "since": datetime.fromtimestamp(client.since, UTC).isoformat(timespec="seconds"),
        }
        for client in sorted(_bus.clients, key=lambda c: c.since)
    ]}


def listed_client_areas() -> list[dict[str, Any]] | None:
    """The areas the connected clients have, merged by name, each with the names of the keys that told of it.

    Only clients whose key lets them set areas count, by the key's
    permissions now. In the order the clients told them, the oldest
    connection first. None while the native API is not served.

    On the event loop, where the set of clients changes.
    """
    if _bus is None:
        return None
    store = get_key_store()
    keys = {key.id: key for key in store.list_keys()} if store else {}
    merged: dict[str, dict[str, Any]] = {}
    for client in sorted(_bus.clients, key=lambda c: c.since):
        key = keys.get(client.key_id)
        if client.areas is None or key is None or not key.effective_permissions().get("areas"):
            continue
        for name in client.areas:
            area = merged.setdefault(normalize(name), {"name": name, "clients": []})
            if key.name not in area["clients"]:
                area["clients"].append(key.name)
    return list(merged.values())


@router.get(AREAS_PATH)
async def native_api_areas() -> Any:
    """``listed_client_areas`` for the panel's import. An administrator's only."""
    areas = listed_client_areas()
    return _not_served() if areas is None else {"areas": areas}


async def pairing_answer(helper: Any) -> tuple[int, dict[str, Any]]:
    """The pairing answer and its status, read at most once per PAIRING_TTL (NOT_READY_TTL while there is no authority).

    Those asking while it is read wait for that read and take its answer.
    The read is a task of its own: an asker that leaves does not end it, so
    the next one does not start another.
    """
    global _pairing_read
    if _pairing is not None and time.monotonic() < _pairing[0]:
        return _pairing[1], _pairing[2]
    if _pairing_read is None or _pairing_read.done():
        _pairing_read = asyncio.create_task(_read_and_keep(bool(getattr(helper, "cloud_registration", False))))
    return await asyncio.shield(_pairing_read)


async def _read_and_keep(cloud: bool) -> tuple[int, dict[str, Any]]:
    global _pairing
    generation = _pairing_generation
    status, body = await asyncio.to_thread(_read_pairing, cloud)
    if generation == _pairing_generation:
        ttl = PAIRING_TTL if status == 200 else NOT_READY_TTL
        _pairing = (time.monotonic() + ttl, status, body)
    return status, body


def _read_pairing(cloud: bool) -> tuple[int, dict[str, Any]]:
    """How a client is to trust this controller.

    ``hostname`` while a certificate of the owner's own is served and the
    controller is not registered in the cloud: a client checks it as any
    other. Otherwise ``pinned``: Caddy's own authority signs what is served for
    an IP address or a ``.local`` name (in the cloud too, whose certificate
    covers only the cloud name), and goes out with the code a person
    compares. ``ca`` is exactly the one certificate the code is computed
    from, re-encoded, whatever else the helper printed, and only if it is a
    certificate authority.
    """
    if certs.installed() is not None and not cloud:
        return 200, {"trust": "hostname", "ca": None, "code": None}
    pem = certs.root_ca()
    try:
        cert = x509.load_pem_x509_certificate(pem) if pem else None
    except ValueError as err:
        _LOGGER.warning("The controller's certificate authority cannot be read: %s", err)
        cert = None
    if cert is not None and not _is_authority(cert):
        _LOGGER.warning("The controller's root certificate is not a certificate authority")
        cert = None
    if cert is None:
        return 503, {"detail": "The controller has no certificate authority yet; try again in a minute.",
                     "code": "ca_not_ready"}
    ca = cert.public_bytes(serialization.Encoding.PEM)
    _LOGGER.debug("Pairing details read")
    return 200, {"trust": "pinned", "ca": ca.decode(), "code": certs.comparison_code(ca)}


def _is_authority(cert: x509.Certificate) -> bool:
    """Whether the certificate may sign others: its basic constraints say it is a CA."""
    try:
        return cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    except (x509.ExtensionNotFound, ValueError):
        return False


class _Close(Exception):
    """Ends the connection: with this close code, or with none when the client is gone."""

    def __init__(self, code: int | None) -> None:
        super().__init__(code)
        self.code = code


@router.websocket(WS_PATH)
async def native_api_socket(websocket: WebSocket) -> None:
    """One client of the native API, from the upgrade to the close."""
    bus = _bus
    if bus is None:
        # As if the path were not served at all.
        await websocket.close()
        return
    if not secure_transport(websocket.headers, websocket.url.scheme,
                            websocket.client.host if websocket.client else None):
        await websocket.send_denial_response(_https_required())
        return
    scheme, _, secret = websocket.headers.get("authorization", "").partition(" ")
    secret = secret.strip() if scheme.lower() == "bearer" else ""
    key = check_api_key(
        secret,
        allows=policy.key_opens_native_api,
        client=websocket.client.host if websocket.client else "",
        agent=websocket.headers.get("user-agent", ""),
        what="the native API socket",
    )
    if isinstance(key, JSONResponse):
        await websocket.send_denial_response(key)
        return
    if len(bus.clients) >= MAX_CLIENTS:
        await websocket.send_denial_response(JSONResponse(
            status_code=503,
            content={"detail": "The controller serves as many native API clients as it takes.",
                     "code": "too_many_clients"},
        ))
        return

    # The place is taken and hello made before the first await: a second
    # upgrade cannot slip past the count meanwhile, and a ``ready`` that
    # comes later is queued for this client.
    client = Client(key_id=key.id, address=websocket.client.host if websocket.client else "", scope=key.scope)
    bus.clients.add(client)
    hello = serialize(bus.hello(key))
    code: int | None = None
    try:
        await websocket.accept()
        # Sent, not queued: a subscribe read before the first send would
        # take it out of the queue.
        await _send(websocket, hello)
        await _converse(websocket, bus, client, secret)
    except _Close as closed:
        code = closed.code
    except WebSocketDisconnect:
        code = None
    except Exception:
        _LOGGER.exception("A native API connection failed")
        code = 1011
    finally:
        bus.clients.discard(client)
        if client.areas:
            areas_changed()
    if code is not None:
        # A client too slow to take a message may not take the close either.
        with contextlib.suppress(Exception):
            await asyncio.wait_for(websocket.close(code), SEND_TIMEOUT)


async def _converse(websocket: WebSocket, bus: NativeApiBus, client: Client, secret: str) -> None:
    """Read and send side by side until one side ends; the other is stopped, and both are gone on return.

    Each side ends only by raising, and that is what this raises. A
    cancellation from outside goes through as it came.
    """
    sides = (
        asyncio.create_task(_reader(websocket, bus, client, secret)),
        asyncio.create_task(_sender(websocket, bus, client, secret)),
    )
    try:
        done, _ = await asyncio.wait(sides, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for side in sides:
            side.cancel()
        await asyncio.wait(sides)
    raise next(iter(done)).exception()


async def _send(websocket: WebSocket, text: str) -> None:
    try:
        await asyncio.wait_for(websocket.send_text(text), SEND_TIMEOUT)
    except TimeoutError:
        raise _Close(4008) from None


async def _sender(websocket: WebSocket, bus: NativeApiBus, client: Client, secret: str) -> None:
    """Send what the bus queued for the client and the clock when that is due, and look at the key again as the clock says."""
    checked = time.monotonic()
    while True:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(client.wake.wait(), RECHECK_SECONDS)
        # By the clock, not by a quiet moment: while states flow there is none.
        if time.monotonic() - checked >= RECHECK_SECONDS:
            if current_key(secret) is None:
                raise _Close(4001)
            checked = time.monotonic()
        if client.closing:
            raise _Close(1001)
        if client.overflowed:
            raise _Close(4008)
        waiting, clock = client.drain(), bus.due_clock(client)
        for text in waiting:
            await _send(websocket, text)
        if clock:
            # Made only now: it may not wait behind the others.
            await _send(websocket, bus.clock_message())


async def _reader(websocket: WebSocket, bus: NativeApiBus, client: Client, secret: str) -> None:
    """Read the client's messages one by one; a command is done before the next is read."""
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            raise _Close(None)
        text = message.get("text")
        if text is None:
            raise _Close(1003)
        if len(text.encode()) > MAX_MESSAGE:
            raise _Close(1009)
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            raise _Close(1003) from None
        if not isinstance(data, dict):
            raise _Close(1003)
        kind = data.get("type")
        if kind == "subscribe":
            _subscribe(bus, client, data)
        elif kind == "command":
            await _command(bus, client, secret, data)
        elif kind == "rotate_key":
            await _rotate_key(client, secret, data)
        elif kind == "set_area":
            await _set_area(websocket, bus, client, secret, data)
        elif kind == "rename_area":
            await _rename_area(websocket, client, secret, data)
        elif kind == "rename":
            await _set_name(websocket, bus, client, secret, data)
        elif kind == "client_areas":
            names = data.get("areas")
            if not (isinstance(names, list) and all(isinstance(name, str) for name in names)):
                raise _Close(1003)
            areas = client_areas(names)
            if areas != client.areas:
                client.areas = areas
                areas_changed()
        else:
            raise _Close(1003)


def _subscribe(bus: NativeApiBus, client: Client, data: dict[str, Any]) -> None:
    version = data.get("version")
    if type(version) is not int or not MIN_VERSION <= version <= VERSION:
        raise _Close(4010)
    entities = data.get("entities")
    if entities is not None and not (
        isinstance(entities, list) and all(isinstance(e, str) for e in entities)
    ):
        raise _Close(1003)
    bus.subscribe(client, entities)


async def _command(bus: NativeApiBus, client: Client, secret: str, data: dict[str, Any]) -> None:
    command_id, entity, command = data.get("id"), data.get("entity"), data.get("command")
    if type(command_id) not in (int, str) or not isinstance(entity, str) or not isinstance(command, str):
        raise _Close(1003)
    key = current_key(secret)
    if key is None:
        raise _Close(4001)
    args = data.get("args")
    result: dict[str, Any] = {"type": "result", "id": command_id, "ok": True}
    try:
        # Shielded: a client that leaves mid-command must not cut the
        # controller's handling of it short, which a broker never does.
        await asyncio.shield(bus.command(key, entity, command, {} if args is None else args))
    except KeyError:
        result |= {"ok": False, "error": "unknown_entity"}
    except CommandError as err:
        result |= {"ok": False, "error": err.code}
        if err.code == "too_late":
            # The client may have the clock wrong, from a first message that was late: it is told right behind the answer.
            client.clock_at = 0
    except Exception:
        _LOGGER.exception("A native API command for %s failed", entity)
        result |= {"ok": False, "error": "internal"}
    client.push(serialize(result))


async def _rotate_key(client: Client, secret: str, data: dict[str, Any]) -> None:
    """Renew the key this connection was opened with, never another; its secret goes to this client once.

    The connection stays on the old key, which works until the new one is
    first used.
    """
    request_id = data.get("id")
    if type(request_id) not in (int, str):
        raise _Close(1003)
    key = current_key(secret)
    if key is None:
        raise _Close(4001)
    result: dict[str, Any] = {"type": "result", "id": request_id, "ok": True}
    if not key_rate_limiter.hit(key.id):
        client.push(serialize(result | {"ok": False, "error": "rate_limited"}))
        return
    try:
        renewed, renewed_secret = await asyncio.to_thread(get_key_store().rotate, key.id)
    except KeyError:
        # Revoked since it was checked.
        raise _Close(4001) from None
    except ApiKeyError:
        _LOGGER.exception("Could not renew API key %s over the native API", key.id)
        client.push(serialize(result | {"ok": False, "error": "internal"}))
        return
    security_events.emit(
        "api_key_created",
        username=key.owner,
        client=client.address or None,
        where=f"'{key.name}', renewed over the native API",
    )
    client.push(serialize(result | {
        "key": {"id": renewed.id, "secret": renewed_secret, "expires_at": renewed.expires_at},
    }))


class _Refused(Exception):
    """A request the configuration file turns down, with the error the client gets; nothing was written."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _area_request(client: Client, secret: str, data: dict[str, Any]) -> tuple[int | str, ApiKey | None]:
    """The request's id and its key, or None for a key over its rate (answered here).

    Raises:
        _Close: 1003 for an id that is not an integer or a string, 4001 for a key no longer valid.
    """
    request_id = data.get("id")
    if type(request_id) not in (int, str):
        raise _Close(1003)
    key = current_key(secret)
    if key is None:
        raise _Close(4001)
    if not key_rate_limiter.hit(key.id):
        _answer(client, request_id, "rate_limited")
        return request_id, None
    return request_id, key


def _answer(client: Client, request_id: int | str, error: str | None) -> None:
    result: dict[str, Any] = {"type": "result", "id": request_id, "ok": error is None}
    client.push(serialize(result if error is None else result | {"error": error}))


async def _set_area(websocket: WebSocket, bus: NativeApiBus, client: Client, secret: str, data: dict[str, Any]) -> None:
    """Put one device of this controller in the area a client names, or in none."""
    device = data.get("device")
    if not isinstance(device, str):
        raise _Close(1003)
    request_id, key = _area_request(client, secret, data)
    if key is None:
        return
    if not key.effective_permissions().get("areas", False):
        _answer(client, request_id, "not_permitted")
        return
    raw = data.get("area_name", "")
    name = None if raw is None else clean_name(raw)
    target = target_of(bus.entities, device)
    if raw is not None and name is None:
        error: str | None = "invalid_args"
    elif target is None:
        error = "unknown_device"
    elif target == "unsupported":
        error = "area_not_supported"
    else:
        # Shielded: a client that leaves must not stop a move half done.
        error = await asyncio.shield(_move(websocket.app.state, key, device, target, name))
    _answer(client, request_id, error)


async def _move(state: Any, key: ApiKey, device: str, target: tuple[str, str, str], name: str | None) -> str | None:
    """Save ``device``'s area in its configuration entry and move it live; the error code, or None.

    An area of that name not in the configuration yet is added to ``areas``
    first. Nothing is saved or announced when the device is in the area
    already, and nothing live changes when the save fails.
    """
    from boneio.webui.routes import config_backups, config_core

    source, section, item_id = target
    manager = state.manager
    helper = manager.config_helper
    areas = [{"id": area_id, "name": area_name} for area_id, area_name in helper.areas.items()]
    found = None if name is None else find_area(areas, name)
    added = None if name is None or found is not None else {"id": new_area_id(areas, name), "name": name}
    area = found["id"] if found else added["id"] if added else None
    saving = False

    async def persist() -> None:
        nonlocal saving, section
        saving = True
        if not await config_backups.restore_point(f"before API key '{key.name}' moves {device} to another area"):
            raise RuntimeError("could not back up the configuration first")
        if added is not None:
            written, written_areas, _ = await asyncio.to_thread(
                edit_config_section, state.yaml_config_file, partial(_add_area, added, section, item_id))
            config_core.invalidate_config_cache(written, written_areas)
            helper.set_areas(written_areas)
        written, entries, _ = await asyncio.to_thread(
            edit_config_section, state.yaml_config_file, partial(_set_entry_area, section, item_id, area))
        config_core.invalidate_config_cache(written, entries)
        section = written  # a cover group announces as a cover but is saved in its own section

    try:
        moved = await manager.change_area(source, item_id, area, persist)
    except LookupError:
        if saving:
            _LOGGER.exception("Could not put %s in area %s", device, area)
            return "internal"
        return "area_not_supported"
    except Exception:
        _LOGGER.exception("Could not put %s in area %s", device, area)
        return "internal"
    if moved:
        _LOGGER.info("API key '%s' put %s in area %s", key.name, device, area)
        await config_core.tell_panels([section, "areas"] if added else [section])
    return None


def _add_area(area: dict[str, str], section: str, item_id: str, config: dict[str, Any]) -> tuple[str, None]:
    """Append ``area`` to the file's ``areas``, as long as no area there has its name or id.

    Only for an item the file holds once: an area added for an entry that
    cannot be changed would stay behind empty.
    """
    _the_entry(config, section, item_id, groups=True)
    areas = config.setdefault("areas", [])
    if not isinstance(areas, list):
        raise ValueError("areas is not a list")
    if find_area(areas, area["name"]) is not None or any(a.get("id") == area["id"] for a in areas):
        raise ValueError(f"area '{area['name']}' was added meanwhile")
    Area(**area)
    areas.append(dict(area))
    return "areas", None


def _set_entry_area(section: str, item_id: str, area: str | None, config: dict[str, Any]) -> tuple[str, None]:
    """Set or clear ``area`` on the one entry of ``section`` that is ``item_id``."""
    section, entry = _the_entry(config, section, item_id, groups=True)
    if area is None:
        entry.pop("area", None)
    else:
        entry["area"] = area
    return section, None


def _the_entry(config: dict[str, Any], section: str, item_id: str, groups: bool = False) -> tuple[str, dict[str, Any]]:
    """The section and the one entry of it that is ``item_id``; ValueError when there is none or more than one.

    With ``groups``, an id no ``cover`` has may be a ``cover_group``: both announce as covers.
    """
    for name in (section, "cover_group") if groups and section == "cover" else (section,):
        entries = config.get(name)
        matching = [e for e in entries if entry_id(name, e) == item_id] if isinstance(entries, list) else []
        if matching:
            break
    if len(matching) != 1:
        raise ValueError(f"{len(matching)} entries of {section} are '{item_id}'")
    return name, matching[0]


async def _rename_area(websocket: WebSocket, client: Client, secret: str, data: dict[str, Any]) -> None:
    """Give an area another name; its id, and so every device in it, stays."""
    request_id, key = _area_request(client, secret, data)
    if key is None:
        return
    if not key.effective_permissions().get("area_names", False):
        _answer(client, request_id, "not_permitted")
        return
    old, new = clean_name(data.get("area_name")), clean_name(data.get("new_name"))
    if old is None or new is None:
        error: str | None = "invalid_args"
    else:
        # Shielded: a client that leaves must not stop a rename half done.
        error = await asyncio.shield(_rename(websocket.app.state, key, old, new))
    _answer(client, request_id, error)


async def _rename(state: Any, key: ApiKey, old: str, new: str) -> str | None:
    """Rename the area called ``old`` in the file, then announce everything in an area again; the error code, or None."""
    from boneio.webui.routes import config_backups, config_core

    manager = state.manager
    areas = [{"id": area_id, "name": name} for area_id, name in manager.config_helper.areas.items()]
    try:
        # As the file will be checked: a request it turns down costs no backup.
        if _renamed(areas, old, new) is None:
            return None
        if not await config_backups.restore_point(f"before API key '{key.name}' renames area '{old}'"):
            raise RuntimeError("could not back up the configuration first")
        written, written_areas, _ = await asyncio.to_thread(
            edit_config_section, state.yaml_config_file, partial(_rename_in_file, old, new))
    except _Refused as refused:
        return refused.code
    except Exception:
        _LOGGER.exception("Could not rename area '%s'", old)
        return "internal"
    if written is None:
        return None
    config_core.invalidate_config_cache(written, written_areas)
    try:
        await config_core._announce_reload(["areas"], done=False)
        # Not under the reload lock: the reload takes it.
        result = await manager.reload_config(["areas"])
    except Exception:
        _LOGGER.exception("Area '%s' is renamed in the file but not on the controller", old)
        return "internal"
    if result.get("status") != "success":
        _LOGGER.error("Area '%s' is renamed in the file but not on the controller: %s", old,
                      result.get("message") or result.get("failed_sections"))
        return "internal"
    _LOGGER.info("API key '%s' renamed area '%s' to '%s'", key.name, old, new)
    await config_core.tell_panels(["areas"])
    return None


def _renamed(areas: list[dict[str, Any]], old: str, new: str) -> dict[str, Any] | None:
    """The area called ``old``, if it is to be called ``new``; None when it is called that already.

    Raises:
        _Refused: ``unknown_area`` or ``area_name_taken``.
    """
    found = find_area(areas, old)
    if found is None:
        raise _Refused("unknown_area")
    if found.get("name") == new:
        return None
    if find_area([area for area in areas if area is not found], new) is not None:
        raise _Refused("area_name_taken")
    return found


def _rename_in_file(old: str, new: str, config: dict[str, Any]) -> tuple[str | None, None]:
    areas = config.get("areas")
    found = _renamed(areas if isinstance(areas, list) else [], old, new)
    if found is None:
        return None, None
    found["name"] = new
    return "areas", None


async def _set_name(websocket: WebSocket, bus: NativeApiBus, client: Client, secret: str, data: dict[str, Any]) -> None:
    """Give a device of this controller another name, as long as the key's permissions let it."""
    device = data.get("device")
    if not isinstance(device, str):
        raise _Close(1003)
    request_id, key = _area_request(client, secret, data)
    if key is None:
        return
    if not key.effective_permissions().get("names", False):
        _answer(client, request_id, "not_permitted")
        return
    name = clean_name(data.get("name"))
    target = target_of(bus.entities, device)
    if name is None:
        error: str | None = "invalid_args"
    elif target is None:
        error = "unknown_device"
    elif target == "unsupported":
        error = "name_not_supported"
    else:
        # Shielded: a client that leaves must not stop a rename half done.
        error = await asyncio.shield(_name(websocket.app.state, key, device, target, name))
    _answer(client, request_id, error)


async def _name(state: Any, key: ApiKey, device: str, target: tuple[str, str, str], name: str) -> str | None:
    """Save ``device``'s name in its configuration entry and reload its section; the error code, or None.

    The entry's ``id`` is written down first when the file leaves it to be
    derived from the name: discovery's ``unique_id``, the native API's entity
    ids and the actions that refer to the entry all follow the id, and a
    rename must not move them. Nothing is saved or announced when the entry
    has that name already.
    """
    from boneio.webui.routes import config_backups, config_core

    source, section, item_id = target
    manager = state.manager
    try:
        # As the file will be changed: a request it turns down costs no backup.
        stored = await asyncio.to_thread(load_yaml_file, state.yaml_config_file)
        if _the_entry(stored or {}, section, item_id)[1].get("name") == name:
            return None
        if not await config_backups.restore_point(f"before API key '{key.name}' renames {device}"):
            raise RuntimeError("could not back up the configuration first")
        written, entries, _ = await asyncio.to_thread(
            edit_config_section, state.yaml_config_file, partial(_set_entry_name, section, item_id, name))
    except ValueError:
        return "name_not_supported"
    except Exception:
        _LOGGER.exception("Could not rename %s", device)
        return "internal"
    if written is None:
        return None
    config_core.invalidate_config_cache(written, entries)
    try:
        await config_core._announce_reload([section], done=False)
        # Not under the reload lock: the reload takes it.
        result = await manager.reload_config([section])
    except Exception:
        _LOGGER.exception("%s is renamed in the file but not on the controller", device)
        return "internal"
    if result.get("status") != "success":
        why = result.get("message") or result.get("failed_sections")
        # Another entry of the section that cannot work is no failure of this one.
        if getattr(manager.live_item(source, item_id), "name", None) != name:
            _LOGGER.error("%s is renamed in the file but not on the controller: %s", device, why)
            return "internal"
        _LOGGER.warning("%s is renamed; not all of '%s' was reloaded: %s", device, section, why)
    _LOGGER.info("API key '%s' renamed %s to '%s'", key.name, device, name)
    await config_core.tell_panels([section])
    return None


def _set_entry_name(section: str, item_id: str, name: str, config: dict[str, Any]) -> tuple[str | None, None]:
    """Set ``name`` on the one entry of ``section`` that is ``item_id``, with its ``id`` written down."""
    entry = _the_entry(config, section, item_id)[1]
    if entry.get("name") == name:
        return None, None
    entry.setdefault("id", item_id)
    entry["name"] = name
    return section, None

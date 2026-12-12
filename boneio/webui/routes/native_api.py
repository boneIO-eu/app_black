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
``GET /api/native/clients`` lists who is connected, for an administrator.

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
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from fastapi import APIRouter, Request, WebSocket
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.websockets import WebSocketDisconnect

from boneio.core.auth.api_keys import ApiKeyError
from boneio.core.native_api.bus import MIN_VERSION, VERSION, Client, NativeApiBus, serialize
from boneio.core.native_api.commands import CommandError
from boneio.core.security import certificate as certs
from boneio.webui import security_events
from boneio.webui.middleware import policy
from boneio.webui.middleware.auth import check_api_key, current_key, get_key_store
from boneio.webui.rate_limit import key_rate_limiter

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
#: How long the pairing answer is kept.
PAIRING_TTL = 60.0
#: How long "no authority yet" is kept: shorter, as Caddy makes one soon after a first start.
NOT_READY_TTL = 10.0

router = APIRouter()

_bus: NativeApiBus | None = None
#: The pairing answer, (kept until, status, body), and the read of it in progress.
_pairing: tuple[float, int, dict[str, Any]] | None = None
_pairing_read: asyncio.Task[tuple[int, dict[str, Any]]] | None = None
#: Moves on every forget_pairing, so a read it overtook is not kept.
_pairing_generation = 0


def set_native_bus(bus: NativeApiBus | None) -> None:
    """The bus the routes serve; without one none of them is there. Pairing is read afresh."""
    global _bus
    _bus = bus
    forget_pairing()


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
    compares; only the certificate itself, whatever else the helper printed.
    """
    if certs.installed() is not None and not cloud:
        return 200, {"trust": "hostname", "ca": None, "code": None}
    pem = certs.root_ca()
    try:
        cert = x509.load_pem_x509_certificate(pem) if pem else None
    except ValueError as err:
        _LOGGER.warning("The controller's certificate authority cannot be read: %s", err)
        cert = None
    if cert is None:
        return 503, {"detail": "The controller has no certificate authority yet; try again in a minute.",
                     "code": "ca_not_ready"}
    ca = cert.public_bytes(serialization.Encoding.PEM)
    _LOGGER.debug("Pairing details read")
    return 200, {"trust": "pinned", "ca": ca.decode(), "code": certs.comparison_code(ca)}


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
    client = Client(key_id=key.id, address=websocket.client.host if websocket.client else "")
    bus.clients.add(client)
    hello = serialize(bus.hello())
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
        asyncio.create_task(_sender(websocket, client, secret)),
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


async def _sender(websocket: WebSocket, client: Client, secret: str) -> None:
    """Send what the bus queued for the client, and look at the key again as the clock says."""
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
        for text in client.drain():
            await _send(websocket, text)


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
    if current_key(secret) is None:
        raise _Close(4001)
    args = data.get("args")
    result: dict[str, Any] = {"type": "result", "id": command_id, "ok": True}
    try:
        # Shielded: a client that leaves mid-command must not cut the
        # controller's handling of it short, which a broker never does.
        await asyncio.shield(bus.command(entity, command, {} if args is None else args))
    except KeyError:
        result |= {"ok": False, "error": "unknown_entity"}
    except CommandError as err:
        result |= {"ok": False, "error": err.code}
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

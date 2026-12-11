"""The native API's socket, ``/api/native/ws``: the protocol of ``docs/NATIVE_API.md``.

No HTTP middleware sees a WebSocket: those built on ``BaseHTTPMiddleware``
(authentication, CSRF, security headers) pass every scope but ``http``
through, and so do CORS and GZip. Only ``TrustedProxyMiddleware``, plain
ASGI, runs first, so ``websocket.client`` is the address the local proxy
forwarded for. Everything else this socket needs it does itself, before
accepting:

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

A client costs the controller at most its outbox (``Client``, bounded by
``bus.MAX_QUEUE``) and one message being read (MAX_MESSAGE; the server
itself refuses a larger frame only at its own, much higher, limit). A client
that cannot keep up is closed, and its slowness is its own: the bus only
queues, and each socket sends from its own task.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from typing import Any

from fastapi import APIRouter, WebSocket
from starlette.responses import JSONResponse
from starlette.websockets import WebSocketDisconnect

from boneio.core.native_api.bus import MIN_VERSION, VERSION, Client, NativeApiBus, serialize
from boneio.core.native_api.commands import CommandError
from boneio.webui.middleware import policy
from boneio.webui.middleware.auth import check_api_key, current_key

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

router = APIRouter()

_bus: NativeApiBus | None = None


def set_native_bus(bus: NativeApiBus | None) -> None:
    """The bus the socket serves; without one the socket is not there."""
    global _bus
    _bus = bus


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
    client = Client()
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


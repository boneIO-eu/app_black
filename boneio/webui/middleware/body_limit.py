"""Cap the request body of the routes that answer without a login.

Hypercorn sets no limit on a request body, and a handler that reads JSON reads
all of it into memory first. On a 512 MB controller a chunked body of a few
hundred MB to /api/login is enough to get the process killed, and that route
is reachable by anybody. Every route the auth policy exempts takes a small JSON
body (credentials, a pairing answer, the first-run wizard's answers), so one
cap covers them all.

Routes behind a login are not limited here: some take uploads (backups,
certificates), and their callers are known.
"""

from __future__ import annotations

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from boneio.webui.middleware import policy

EXEMPT_BODY_LIMIT = 64 * 1024

_DETAIL = "Request body too large."


class _BodyTooLarge(HTTPException):
    """Raised from receive, so the route's own error handling answers 413."""

    def __init__(self) -> None:
        super().__init__(status_code=413, detail=_DETAIL)


class ExemptBodyLimitMiddleware:
    """Answer 413 when a request to an exempt route carries more than the cap.

    Pure ASGI rather than BaseHTTPMiddleware: it has to see the body as it
    arrives, a chunk at a time, not after something has buffered it. A declared
    Content-Length over the cap is refused before a byte is read; a chunked
    body is counted and refused as soon as it passes the cap.
    """

    def __init__(self, app: ASGIApp, limit: int = EXEMPT_BODY_LIMIT) -> None:
        self.app = app
        self.limit = limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not policy.is_exempt(scope["path"]):
            await self.app(scope, receive, send)
            return

        for name, value in scope.get("headers", ()):
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    break  # left to the server; the count below still holds
                if declared > self.limit:
                    await _refuse(scope, receive, send)
                    return
                break

        received = 0
        started = False

        async def counted_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.limit:
                    raise _BodyTooLarge
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, tracked_send)
        except _BodyTooLarge:
            if started:
                raise
            await _refuse(scope, receive, send)


async def _refuse(scope: Scope, receive: Receive, send: Send) -> None:
    await JSONResponse(status_code=413, content={"detail": _DETAIL})(scope, receive, send)

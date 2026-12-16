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

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from boneio.webui.middleware import policy

EXEMPT_BODY_LIMIT = 64 * 1024

_DETAIL = "Request body too large."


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
        too_large = False
        started = False

        async def counted_receive() -> Message:
            nonlocal received, too_large
            if not too_large:
                message = await receive()
                if message["type"] != "http.request":
                    return message
                received += len(message.get("body", b""))
                if received <= self.limit:
                    return message
                too_large = True
            # Nothing more is read. The route sees a client that went away -
            # an exception raised here instead would reach it wrapped by the
            # middleware in between, and be answered as a malformed body.
            return {"type": "http.disconnect"}

        async def tracked_send(message: Message) -> None:
            nonlocal started
            if too_large and not started:
                return  # whatever the route makes of a cut-off body, the answer is 413
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, tracked_send)
        except Exception:
            if not too_large or started:
                raise
        if too_large and not started:
            await _refuse(scope, receive, send)


async def _refuse(scope: Scope, receive: Receive, send: Send) -> None:
    await JSONResponse(status_code=413, content={"detail": _DETAIL})(scope, receive, send)

"""A route that takes no login does not buffer an unbounded request body.

Hypercorn sets no limit of its own, so a chunked body of a few hundred MB to
/api/login would be read into memory whole and the controller OOM-killed.
"""

from __future__ import annotations

import json

from fastapi import Body, FastAPI, Request
from starlette.middleware.base import BaseHTTPMiddleware

from boneio.webui.middleware.body_limit import EXEMPT_BODY_LIMIT, ExemptBodyLimitMiddleware

called: list[str] = []


class _PassThrough(BaseHTTPMiddleware):
    """Stands for the auth and CSRF middleware, which sit between the cap and the routes."""

    async def dispatch(self, request, call_next):
        return await call_next(request)


def _app() -> ExemptBodyLimitMiddleware:
    app = FastAPI()
    app.add_middleware(_PassThrough)

    @app.post("/api/login")
    async def login(username: str = Body(...), password: str = Body(...)):
        called.append("login")
        return {"user": username}

    @app.post("/api/native/pair")
    async def pair(request: Request):
        body = await request.json()
        called.append("pair")
        return {"n": len(body)}

    @app.post("/api/onboarding/admin")
    async def first_admin(payload: dict = Body(...)):
        called.append("admin")
        return {}

    @app.post("/api/config/upload")
    async def upload(request: Request):
        called.append("upload")
        return {"size": len(await request.body())}

    return ExemptBodyLimitMiddleware(app)


async def _call(app, path: str, chunks: list[bytes], headers: list[tuple[bytes, bytes]] | None = None,
                scope_type: str = "http"):
    """Drive the ASGI app by hand, so a chunked body can be sent piece by piece."""
    called.clear()
    pending = [{"type": "http.request", "body": c, "more_body": i < len(chunks) - 1} for i, c in enumerate(chunks)]
    read = 0
    sent: list[dict] = []

    async def receive():
        nonlocal read
        read += 1
        return pending.pop(0) if pending else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {
        "type": scope_type, "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
        "headers": [(b"content-type", b"application/json"), *(headers or [])],
        "client": ("127.0.0.1", 1234), "server": ("testserver", 80),
    }
    await app(scope, receive, send)
    status = next((m["status"] for m in sent if m["type"] == "http.response.start"), None)
    return status, read, sent


def _json(sent: list[dict]):
    return json.loads(b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body"))


async def test_a_declared_oversized_body_is_413_before_any_read():
    size = EXEMPT_BODY_LIMIT + 1
    status, read, _ = await _call(_app(), "/api/login", [b"x" * 10],
                                  [(b"content-length", str(size).encode())])
    assert status == 413
    assert read == 0
    assert called == []


async def test_a_chunked_oversized_body_is_413_and_the_handler_never_runs():
    chunk = b"x" * 16384
    chunks = [chunk] * 8  # 128 KiB, no Content-Length
    for path in ("/api/login", "/api/native/pair", "/api/onboarding/admin"):
        status, read, _ = await _call(_app(), path, chunks)
        assert status == 413, path
        assert read <= EXEMPT_BODY_LIMIT // len(chunk) + 1
        assert called == []


async def test_a_normal_login_passes():
    body = json.dumps({"username": "admin", "password": "secret"}).encode()
    status, _, sent = await _call(_app(), "/api/login", [body], [(b"content-length", str(len(body)).encode())])
    assert status == 200
    assert called == ["login"]
    assert _json(sent) == {"user": "admin"}


async def test_a_body_of_exactly_the_limit_passes():
    body = json.dumps({"pad": "x" * (EXEMPT_BODY_LIMIT - 11)}).encode()
    assert len(body) == EXEMPT_BODY_LIMIT
    status, _, _ = await _call(_app(), "/api/native/pair", [body[:1000], body[1000:]])
    assert status == 200
    assert called == ["pair"]


async def test_an_authenticated_route_is_not_limited():
    chunks = [b"x" * 65536] * 4
    status, _, sent = await _call(_app(), "/api/config/upload", chunks,
                                  [(b"content-length", str(4 * 65536).encode())])
    assert status == 200
    assert _json(sent) == {"size": 4 * 65536}


async def test_websocket_and_lifespan_pass_through_untouched():
    seen = []

    async def inner(scope, receive, send):
        seen.append((scope["type"], receive, send))

    app = ExemptBodyLimitMiddleware(inner)

    async def receive():
        return {}

    async def send(_message):
        return None

    await app({"type": "websocket", "path": "/api/login"}, receive, send)
    await app({"type": "lifespan"}, receive, send)
    assert seen == [("websocket", receive, send), ("lifespan", receive, send)]

"""Loading the panel should not load optional device backends or match every API route."""

import os
import subprocess
import sys
import threading

import pytest


def test_production_panel_does_not_import_optional_backends():
    env = os.environ.copy()
    env.pop("BONEIO_DEV", None)
    code = """
import sys
import boneio.runner
import boneio.webui.app
for name in ('pymodbus', 'boneio.modbus.coordinator', 'boneio.modbus.definition',
             'boneio.webui.routes.dev_fake_device'):
    assert name not in sys.modules, name
"""
    subprocess.run([sys.executable, "-c", code], check=True, env=env, timeout=120)


async def test_root_uses_same_shell_as_spa_without_matching_api_first():
    from boneio.webui.app import FRONTEND_DIR, app

    if not (FRONTEND_DIR / "index.html").is_file():
        pytest.skip("no built panel")
    routes = app.routes
    paths = [getattr(r, "path", None) for r in routes]
    from boneio.webui.optional_routes import HttpGroup

    api = next(i for i, r in enumerate(routes) if isinstance(getattr(r, "original_router", None), HttpGroup))
    for path in ("/", "/assets", "/manifest.webmanifest", "/sw.js"):
        assert paths.index(path) < api
    assert paths.index("/{filename:path}") > api
    root = await routes[paths.index("/")].endpoint()
    page = await routes[paths.index("/{filename:path}")].endpoint("settings")
    assert root.path == page.path == str(FRONTEND_DIR / "index.html")
    assert root.headers["cache-control"] == page.headers["cache-control"]
    assert "no-store" in root.headers["cache-control"]


def test_catalogue_keeps_only_the_summary():
    from boneio.modbus.definition import device_models, load_definition
    from boneio.webui.routes.modbus import _model_catalogue

    before = load_definition.cache_info()
    _model_catalogue.cache_clear()
    result = _model_catalogue()
    assert set(result["models"]) == set(device_models())
    assert load_definition.cache_info() == before
    assert _model_catalogue() is result


async def test_catalogue_is_built_off_loop(monkeypatch):
    from boneio.webui.routes import modbus

    monkeypatch.setattr(modbus, "_model_catalogue", threading.get_ident)
    assert await modbus.get_modbus_models() != threading.get_ident()


def test_optional_routes_are_cold_until_requested():
    env = os.environ.copy()
    env.pop("BONEIO_DEV", None)
    code = """
import sys
import boneio.runner
from boneio.webui.app import optional_routes
for name in optional_routes.pending:
    assert 'boneio.webui.routes.' + name not in sys.modules, name
"""
    subprocess.run([sys.executable, "-c", code], check=True, env=env, timeout=120)


async def test_first_request_after_an_unrelated_match_installs_routes_once():
    import asyncio

    import httpx2 as httpx
    from fastapi import FastAPI

    from boneio.webui.optional_routes import LoadRoutes, OptionalRoutes

    server = FastAPI()
    registry = OptionalRoutes(server, lambda: None)
    server.add_middleware(LoadRoutes, registry=registry)

    @server.get("/{filename:path}")
    async def spa(filename: str):
        return "spa"

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server), base_url="http://test") as client:
        assert (await client.get("/api/modbus-other")).json() == "spa"
        assert not registry.router.routes
        # A missing POST body should reach FastAPI validation, never the SPA.
        replies = await asyncio.gather(*(client.post("/api/modbus/get") for _ in range(4)))
        assert [r.status_code for r in replies] == [422] * 4
        assert len(registry.router.routes) == 1
        assert "can" in registry.pending


def test_namespace_map_covers_every_optional_route():
    from importlib import import_module

    from boneio.webui.optional_routes import GROUPS

    for name, prefixes in GROUPS.items():
        router = import_module(f"boneio.webui.routes.{name}").router
        assert {route.path.split("/")[2] for route in router.routes} == set(prefixes)


def test_websocket_and_unrelated_paths_do_not_prepare_http_dependencies(monkeypatch):
    from fastapi import APIRouter, Depends, FastAPI, WebSocket
    from fastapi.testclient import TestClient

    from boneio.webui.optional_routes import HttpGroup

    server = FastAPI()
    router = APIRouter()

    def dependency():
        raise AssertionError("override missing")

    @router.get("/api/items/{item_id}")
    async def read_item(item_id: int, value: str = Depends(dependency)):
        return [item_id, value]

    server.dependency_overrides[dependency] = lambda: "ok"
    server.include_router(HttpGroup(router))

    @server.websocket("/ws/state")
    async def state(socket: WebSocket):
        await socket.accept()
        await socket.send_text("ready")
        await socket.close()

    original = router.routes[0].matches
    calls = []

    def track(scope):
        calls.append(scope["path"])
        return original(scope)

    monkeypatch.setattr(router.routes[0], "matches", track)
    with TestClient(server) as client:
        with client.websocket_connect("/ws/state") as ws:
            assert ws.receive_text() == "ready"
        assert client.get("/api/items-extra").status_code == 404
        assert calls == []
        assert client.get("/api/items/123").json() == [123, "ok"]
        assert calls
        assert client.get("/api/items/invalid").status_code == 422
        assert client.post("/api/items/123").status_code == 405
        assert client.get("/api/items/123/", follow_redirects=False).status_code == 307
    assert "/api/items/{item_id}" in server.openapi()["paths"]


async def test_cold_match_is_shared_off_loop_and_never_calls_handler(monkeypatch):
    import asyncio
    import httpx2 as httpx
    from fastapi import APIRouter, FastAPI
    from boneio.webui.optional_routes import HttpGroup, LoadRoutes, OptionalRoutes

    server = FastAPI()
    router = APIRouter()
    loop_thread = threading.get_ident()
    matches, calls = [], []

    @router.get("/api/cold/{item}")
    async def read_item(item: str):
        calls.append(item)
        return item

    server.include_router(HttpGroup(router))
    included = server.routes[-1]
    match = included.matches

    def track(scope):
        if threading.get_ident() != loop_thread:
            matches.append(scope["path"])
        return match(scope)

    monkeypatch.setattr(included, "matches", track)
    server.add_middleware(LoadRoutes, registry=OptionalRoutes(server, lambda: None))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server), base_url="http://test") as client:
        replies = await asyncio.gather(*(client.get(f"/api/cold/{n}") for n in range(4)))
        assert [response.json() for response in replies] == ["0", "1", "2", "3"]
        assert sorted(calls) == ["0", "1", "2", "3"]
        assert len(matches) == 1


def test_split_keeps_order_lifespan_and_method_matching():
    from contextlib import asynccontextmanager

    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    from boneio.webui.optional_routes import HttpGroup

    events = []

    @asynccontextmanager
    async def lifespan(app):
        events.append("start")
        yield
        events.append("stop")

    router = APIRouter(prefix="/api", lifespan=lifespan)

    @router.post("/config")
    async def save():
        return "post"

    @router.get("/config")
    async def config():
        return "config"

    @router.get("/init")
    async def init():
        return "init"

    @router.get("/{name}")
    async def other(name: str):
        return name

    groups = list(HttpGroup.for_panel(router))
    assert [r for g in groups for r in g.routes] == router.routes
    assert [len(g.routes) for g in groups] == [1, 1, 1, 1]
    server = FastAPI()
    for group in groups:
        server.include_router(group)
    with TestClient(server) as client:
        assert client.get("/api/config").json() == "config"
        assert client.post("/api/config").json() == "post"
        assert client.get("/api/init").json() == "init"
        assert client.delete("/api/config").status_code == 405
        assert client.get("/api/other").json() == "other"
    assert events == ["start", "stop"]


def test_panel_requests_prime_only_their_own_models():
    from boneio.webui.app import app
    from boneio.webui.optional_routes import HttpGroup

    groups = [getattr(r, "original_router", None) for r in app.routes]
    for path in ("/api/init", "/api/config", "/api/auth/required"):
        matches = [group for group in groups if isinstance(group, HttpGroup) and group.accepts(path)]
        assert len(matches) == 1
        assert len(matches[0].routes) == 1
        assert matches[0].routes[0].path == path


def test_controller_gc_is_paired_and_restored_on_exit(monkeypatch):
    from boneio.webui import web_server

    class Collector:
        thresholds = (2000, 10, 10)

        def get_threshold(self):
            return self.thresholds

        def set_threshold(self, *values):
            self.thresholds = values

        def isenabled(self):
            return True

    gc = Collector()
    monkeypatch.setattr(web_server, "gc", gc)
    monkeypatch.setattr(web_server, "_armv7_cpython", lambda: True)
    with pytest.raises(RuntimeError):
        with web_server._panel_gc():
            assert gc.thresholds == (2000, 2, 32)
            raise RuntimeError("startup interrupted")
    assert gc.thresholds == (2000, 10, 10)
    with web_server._panel_gc():
        gc.set_threshold(300, 3, 5)
    with web_server._panel_gc():
        assert gc.thresholds == (300, 3, 5)


def test_panel_import_yields_and_restores_switch_interval(monkeypatch):
    from boneio.webui import web_server

    original = sys.getswitchinterval()
    seen = []

    def interrupted(native_enabled):
        seen.append(sys.getswitchinterval())
        raise RuntimeError("interrupted import")

    monkeypatch.setattr(web_server, "_load_panel", interrupted)
    for target in (False, True):
        monkeypatch.setattr(web_server, "_armv7_cpython", lambda: target)
        with pytest.raises(RuntimeError):
            web_server._import_panel()
        assert sys.getswitchinterval() == original
    assert seen == [original, min(original, 0.001)]


def test_panel_prepares_input_conversion_in_worker_before_first_client():
    code = """
import asyncio
import sys
import threading
from boneio.webui import web_server

assert "pydantic" not in sys.modules
from boneio.core.auth import store
store.dummy_hash = lambda: None
from boneio.models import events
validate = events.InputEvent.model_validate
calls = []
def record(*args, **kwargs):
    calls.append((threading.get_ident(), kwargs.get("from_attributes")))
    return validate(*args, **kwargs)
events.InputEvent.model_validate = record
asyncio.run(asyncio.to_thread(web_server._import_panel))
assert len(calls) == 1 and calls[0][0] != threading.get_ident() and calls[0][1]
assert "boneio.webui.routes.native_api" not in sys.modules
asyncio.run(asyncio.to_thread(web_server._import_panel, True))
assert "boneio.webui.routes.native_api" in sys.modules
"""
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


async def test_a_silent_client_of_the_loading_page_does_not_hold_the_panel_back(monkeypatch):
    """Browsers connect ahead of time and say nothing for minutes."""
    import asyncio
    import socket

    from boneio.webui import web_server

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    clients = []

    def connect_and_say_nothing(_native_enabled):
        clients.append(socket.create_connection(("127.0.0.1", port)))
        # Connections are taken in turn: once the next one is answered, this one is waited for.
        with socket.create_connection(("127.0.0.1", port), timeout=20) as other:
            other.sendall(b"GET / HTTP/1.0\r\n\r\n")
            assert other.recv(100).startswith(b"HTTP/1.1 503")

    monkeypatch.setattr(web_server, "_import_panel", connect_and_say_nothing)
    server = web_server.WebServer.__new__(web_server.WebServer)
    server.__dict__.update(
        _port=port, _expose="all", _local_inputs_ready=False, _last_failure=None, config_helper=None,
        stack_imported=asyncio.Event(), _stack_ready=False,
    )
    try:
        await asyncio.wait_for(server._import_behind_loading_page(), timeout=20)
        assert server._stack_ready and clients
        panel = await asyncio.start_server(lambda *_a: None, "0.0.0.0", port)
        panel.close()
    finally:
        for client in clients:
            client.close()

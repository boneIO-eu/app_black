"""Load optional API groups on the first authorised request to their namespace."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from importlib import import_module
from types import ModuleType

from fastapi import APIRouter, FastAPI
from starlette.routing import BaseRoute, Match
from starlette.types import ASGIApp, Receive, Scope, Send

# Only these literal module names may be imported. Preserve the order of
# specific paths before parameterised paths within the same namespace.
GROUPS = {
    "agent_diagnostics": ("agent",),
    "can": ("can",),
    "irrigation": ("irrigation",),
    "migrations": ("migrations",),
    "modbus": ("modbus",),
    "nodered": ("nodered",),
    "os_update": ("os-update",),
    "proxy": ("proxy",),
    "remote_add": ("remote-devices",),
    "remote_pair": ("remote-devices",),
    "remote_devices": ("remote-devices",),
    "schedule": ("schedule",),
    "sensors": ("sensors", "dallas", "onewire"),
    "templates": ("templates",),
    "tools": ("i2c", "test-action"),
    "update": ("update", "check_update", "check_update_now", "factory_reset", "mqtt"),
}


class HttpGroup(APIRouter):
    """Skip unrelated HTTP routers before FastAPI builds their dependencies.

    On the Black the first WebSocket handshake could spend five seconds
    constructing models for every preceding HTTP endpoint on the CAN loop.
    Reuse the compiled path expressions. FastAPI still handles the method,
    parameters, overrides, validation and response on a possible match.
    """

    def __init__(self, router: APIRouter, start: int = 0, stop: int | None = None):
        # The APIRoutes already carry the prefix, dependencies and tags.
        # Nesting include_router here would build a second set of dependency
        # models in FastAPI's prefix check, before the first request.
        super().__init__(
            routes=router.routes[start:stop],
            default_response_class=router.default_response_class,
            generate_unique_id_function=router.generate_unique_id_function,
        )
        if start == 0:
            # A split router has exactly one lifespan.
            self.lifespan_context = router.lifespan_context
            self.on_startup.extend(router.on_startup)
            self.on_shutdown.extend(router.on_shutdown)
        self._paths = tuple(route.path_regex for route in self.routes)

    @classmethod
    def for_panel(cls, router: APIRouter) -> Iterator[HttpGroup]:
        """Keep first-page GETs independent without changing route order."""
        start = 0
        for index, route in enumerate(router.routes):
            if route.path in ("/api/init", "/api/config", "/api/auth/required") and "GET" in route.methods:
                if index > start:
                    yield cls(router, start, index)
                yield cls(router, index, index + 1)
                start = index + 1
        if start < len(router.routes):
            yield cls(router, start)

    def accepts(self, path: str) -> bool:
        return any(regex.match(path) for regex in self._paths)

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope["type"] != "http":
            return Match.NONE, {}
        # A mounted app can receive a different path relative to its root.
        if not scope.get("root_path") and not self.accepts(scope["path"]):
            return Match.NONE, {}
        return super().matches(scope)


class OptionalRoutes:
    def __init__(self, app: FastAPI, get_manager: Callable):
        self.app = app
        self.get_manager = get_manager
        self.pending = dict(GROUPS)
        # FastAPI builds a second set of dependency models on the first
        # match of an included router. Prime only the relevant group, and
        # keep that CPU work off the loop that runs inputs and CAN.
        self._cold: list[tuple[HttpGroup, BaseRoute]] = []
        for route in app.routes:
            group = getattr(route, "original_router", None)
            if isinstance(group, HttpGroup):
                self._cold.append((group, route))
        self._prepare_lock = asyncio.Lock()
        self.router = APIRouter()
        app.include_router(self.router)
        self._optional_route = app.routes[-1]
        self._installed: list[HttpGroup] = []

    def _install(self, name: str, module: ModuleType) -> None:
        # Another request may have finished the same import in the meantime.
        # Only the event loop installs routes, without yielding between steps.
        if name not in self.pending:
            return
        placeholder = getattr(module, "get_manager", None) or getattr(module, "_get_manager", None)
        if placeholder is not None:
            self.app.dependency_overrides[placeholder] = self.get_manager
        group = HttpGroup(module.router)
        self.router.include_router(group)
        self._installed.append(group)
        # Including another router invalidates the combined FastAPI cache.
        self._cold = [(g, r) for g, r in self._cold if r is not self._optional_route]
        for installed in self._installed:
            self._cold.append((installed, self._optional_route))
        del self.pending[name]

    def load_all(self) -> None:
        """Expose the complete API for development docs and route audits."""
        for name in list(self.pending):
            self._install(name, import_module(f"boneio.webui.routes.{name}"))

    async def prepare(self, path: str, method: str) -> None:
        """Match a synthetic scope once. Never dispatch or run dependencies."""
        namespace = path.split("/", 3)[2]
        missing = [name for name, prefixes in GROUPS.items()
                   if namespace in prefixes and name in self.pending]
        if not missing and not any(group.accepts(path) for group, _ in self._cold):
            return
        async with self._prepare_lock:
            for name in missing:
                if name in self.pending:
                    module = await asyncio.to_thread(import_module, f"boneio.webui.routes.{name}")
                    self._install(name, module)
            for index in reversed(range(len(self._cold))):
                group, route = self._cold[index]
                if group.accepts(path):
                    scope = {"type": "http", "path": path, "method": method, "root_path": ""}
                    await asyncio.to_thread(route.matches, scope)
                    del self._cold[index]


class LoadRoutes:
    def __init__(self, app: ASGIApp, registry: OptionalRoutes):
        self.app = app
        self.registry = registry

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"].startswith("/api/"):
            await self.registry.prepare(scope["path"], scope["method"])
        await self.app(scope, receive, send)

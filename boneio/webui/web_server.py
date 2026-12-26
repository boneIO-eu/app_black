from __future__ import annotations

import asyncio
import contextlib
import copy
import errno
import gc
import importlib
import logging
import os
import socket
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

# Lazy import hypercorn to speed up application startup (~2-3s saved)
# Imports moved to start_webserver() method

if TYPE_CHECKING:
    from hypercorn.config import Config
    from hypercorn.typing import Framework

    from boneio.webui.app import BoneIOApp

from boneio.webui import bind
from boneio.webui.bind import Exposure, immediate_binds
from boneio.core import recovery
from boneio.core.config import ConfigHelper
from boneio.core.manager import Manager

_LOGGER = logging.getLogger(__name__)

#: How long the panel keeps watching for docker0 and the USB cable after it has
#: started. Nothing
#: waits on this any more, so it can outlast a slow cold boot of dockerd.
LATE_BRIDGE_WAIT_SECONDS = bind.BRIDGE_WAIT_SECONDS * 5


#: Pauses before the panel is started again, for each failure in a row.
RETRY_SECONDS = (5.0, 15.0, 60.0)

#: And after those. A failed import is seconds of the only core each time, and
#: what is left by then does not go by itself soon.
RETRY_LATER_SECONDS = 600.0

#: How often the panel is asked whether it still listens. A server that has
#: ended waits for its last client, and an open panel stays connected for days.
LISTENING_CHECK_SECONDS = 10.0

#: A client of the loading page that says nothing for this long is let go.
_LOADING_CLIENT_SECONDS = 5


def _armv7_cpython() -> bool:
    # These GC thresholds were measured on the Black's 3.13 interpreter.
    return (
        sys.implementation.name == "cpython"
        and sys.version_info[:2] == (3, 13)
        and sys.platform == "linux"
        and os.uname().machine == "armv7l"
    )


@contextlib.contextmanager
def _panel_gc():
    """Shorten stop-the-world pauses while the panel shares the I/O process."""
    previous = gc.get_threshold()
    if previous != (2000, 10, 10) or not _armv7_cpython() or not gc.isenabled():
        yield
        return

    # Generation 1 pauses can exceed 60 ms while importing the panel. Scan
    # smaller batches (every 4 collections instead of 12). Scale the oldest
    # generation's threshold as well, or a full scan would come much sooner.
    # Keep the pair together for the server lifetime. Reverting at the end of
    # the import would leave a large gen-2 counter and trigger a full scan.
    thresholds = (2000, 2, 32)
    gc.set_threshold(*thresholds)
    try:
        yield
    finally:
        if gc.get_threshold() == thresholds:
            gc.set_threshold(*previous)


def _import_panel(native_enabled: bool = False) -> None:
    """Let the event loop run between chunks of CPU-bound import work."""
    previous = sys.getswitchinterval()
    shorten = previous > 0.001 and _armv7_cpython()
    if shorten:
        sys.setswitchinterval(0.001)
    try:
        _load_panel(native_enabled)
    finally:
        if shorten:
            sys.setswitchinterval(previous)


def _load_panel(native_enabled: bool) -> None:
    import hypercorn.asyncio
    import hypercorn.config

    import boneio.webui.app
    from boneio.core.auth.store import dummy_hash
    from boneio.models import control, events

    # init_app wires this router on the loop. Its first import alone costs
    # ~320 ms of CPU on the Black. Leave it cold on installations without it.
    if native_enabled:
        import boneio.webui.routes.native_api

    # Exercise attribute conversion and serialization in the worker, before
    # the first subscriber. This sample never reaches the event bus or a socket.
    state = control.InputState(
        name="", state="released", type="event", pin="", timestamp=0.0, boneio_input=""
    )
    sample = control.InputEvent(entity_id="", state=state)
    events.InputEvent.model_validate(sample, from_attributes=True).model_dump()

    # Precompute the placeholder for unknown users before the first login.
    dummy_hash()


def _without_lifespan(app):
    """The same application for a second listener, without starting it twice.

    Hypercorn runs the lifespan protocol for every ``serve``. The first server
    already started the application; this one answers the protocol itself and
    passes everything else through.
    """

    async def wrapped(scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        else:
            await app(scope, receive, send)

    return wrapped


def _loading_page(
    local_inputs_ready: bool, last_failure: recovery.RecoveryReason | None = None, hangs: bool = False
) -> bytes:
    """Continue the proxy splash while the panel imports. No external assets.

    It is served without a login, so of the last start it tells the class of
    the error and nothing of its message.
    """
    en = "Local input monitoring is active. " if local_inputs_ready else ""
    pl = "Monitorowanie wejść lokalnych jest aktywne. " if local_inputs_ready else ""
    if last_failure is not None:
        error = last_failure.error or "?"
        most = recovery.CRASH_LOOP_THRESHOLD
        attempt = min(last_failure.failures + 1, most) if last_failure.failures else None
        en = f"It stopped with an error ({error}){f', this is try {attempt} of {most}' if attempt else ''}. {en}"
        pl = f"Ostatnio zatrzymał je błąd ({error}){f', to próba {attempt} z {most}' if attempt else ''}. {pl}"
    if hangs:
        en += "It takes much longer than it should, the log says where it stands. "
        pl += "Trwa to dużo dłużej, niż powinno; w logu jest miejsce, w którym stoi. "
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="2"><title>boneIO is starting…</title>
<style>
body {{margin:0;min-height:100vh;display:grid;place-items:center;text-align:center;
background:#1a1a2e;color:#e0e0e0;font:1rem system-ui,sans-serif}}
main {{padding:2rem}} p {{color:#a0a0b0;font-size:1.1rem;line-height:1.5}}
.spin {{width:2.5rem;height:2.5rem;margin:1.5rem auto 0;border-radius:50%;
border:.25rem solid #333;border-top-color:#e94560;animation:spin 1s linear infinite}}
@keyframes spin {{to {{transform:rotate(360deg)}}}}
@media (prefers-reduced-motion:reduce) {{.spin {{animation:none}}}}
</style></head>
<body><main><h1 id="title">boneIO is starting…</h1>
<p id="message">{en}The panel will open automatically.</p>
<div class="spin"></div></main>
<script>
if ((navigator.language || "").toLowerCase().startsWith("pl")) {{
  document.documentElement.lang = "pl";
  document.title = "boneIO startuje…";
  document.getElementById("title").textContent = document.title;
  document.getElementById("message").textContent = "{pl}Panel otworzy się automatycznie.";
}}
</script></body></html>""".encode("utf-8")


class WebServer:
    def __init__(
        self,
        config_file: str,
        config_helper: ConfigHelper,
        manager: Manager,
        port: int = 8080,
        auth: dict = None,
        security: dict = None,
        logger: dict = None,
        debug_level: int = 0,
        expose: str = Exposure.ALL,
        local_inputs_ready: bool = False,
        last_failure: recovery.RecoveryReason | None = None,
    ) -> None:
        """Initialize the web server.

        Args:
            expose: Which addresses to answer on — see :class:`Exposure`.
            last_failure: What the start before this one died of.
        """
        self._expose = expose
        self._local_inputs_ready = local_inputs_ready
        self._last_failure = last_failure
        #: What the panel does not work for, None while it does.
        self._failure: recovery.RecoveryReason | None = None
        self._port_taken = False
        self._stack_ready = False
        if logger is None:
            logger = {}
        if auth is None:
            auth = {}
        if security is None:
            security = {}
        self.config_file = config_file
        self.config_helper = config_helper
        self.manager = manager
        self._shutdown_event = asyncio.Event()
        #: Set once the UI has actually been served something. What follows the
        #: web server coming up is several seconds of import that blocks the
        #: loop whichever thread runs it, and landing that on the very first
        #: request means the page waits on it. Work that can wait, waits for
        #: this.
        self.first_response = asyncio.Event()
        #: Set once the web stack is in sys.modules, or known not to get there.
        #: Importing it is the single
        #: heaviest thing this controller does at boot, and on a one-core
        #: BeagleBone anything else importing at the same time just takes the
        #: CPU away from it. Whoever else has bulky imports to do waits for
        #: this, so the UI is not the thing that pays for them.
        self.stack_imported = asyncio.Event()
        self._port = port

        # Get yaml config file path
        self._yaml_config_file = os.path.abspath(
            os.path.join(os.path.split(self.config_file)[0], "config.yaml")
        )

        # Set up JWT secret
        self.jwt_secret = self._get_jwt_secret_or_generate()
        self._auth_config = auth
        self._security_config = security

        # Hypercorn config will be created lazily in start_webserver()
        # to avoid importing hypercorn at module load time
        self._hypercorn_config = None
        self._server_running = False

    def _get_jwt_secret_or_generate(self):
        from boneio.core.auth.jwt_secret import load_or_create_jwt_secret

        return load_or_create_jwt_secret(Path(self._yaml_config_file).parent)

    async def start_webserver(self) -> None:
        """Serve the panel until the application ends.

        Never raises for a reason of the panel's own: outputs, inputs and
        automations do not depend on it, so it alone is started again, and
        meanwhile its address says that it does not work.
        """
        with _panel_gc():
            failures = 0
            while True:
                started = time.monotonic()
                try:
                    await self._serve()
                    if self._shutdown_event.is_set():
                        return
                    raise RuntimeError("the web server ended by itself")
                except Exception as err:  # noqa: BLE001 - see above
                    if self._shutdown_event.is_set():
                        _LOGGER.warning("The web server ended with an error: %s", err)
                        return
                    if time.monotonic() - started > recovery.STABLE_AFTER_SECONDS:
                        failures = 0
                    failures += 1
                    await self._failed(err, failures)
                if self._shutdown_event.is_set():
                    return

    async def _failed(self, err: Exception, failures: int) -> None:
        """Say everywhere that the panel does not work, and wait for the next try.

        Args:
            err: What it died of.
            failures: How many times in a row, this one included.
        """
        # Nobody has to wait for the panel any more.
        self.stack_imported.set()
        recovery.start_finished()
        while isinstance(err, ExceptionGroup):
            err = err.exceptions[0]
        self._port_taken = isinstance(err, OSError) and err.errno == errno.EADDRINUSE
        reason = recovery.describe_crash(err)
        reason.kind = "web"
        # What is missing or damaged stays so until it is installed again.
        soon = not reason.damaged and failures <= len(RETRY_SECONDS)
        pause = RETRY_SECONDS[failures - 1] if soon else RETRY_LATER_SECONDS
        # A directory that was not there is remembered as such.
        importlib.invalidate_caches()
        _LOGGER.error(
            "The panel does not work (%s); everything else does, trying it again in %.0f s%s.",
            reason.message,
            pause,
            ". Install this version again" if reason.damaged else "",
            exc_info=err,
        )
        already_told, self._failure = self._failure is not None, reason
        if not already_told:
            self._show_notice()
        errors = self.manager._hardware_errors
        errors[:] = [e for e in errors if e.get("type") != "panel"]
        errors.append({
            "type": "panel",
            "id": "panel",
            "error": reason.error,
            "message": f"The panel stopped working since the last start ({reason.error}). The log says why.",
        })
        await asyncio.to_thread(self._show_page, reason, pause)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._shutdown_event.wait(), pause)

    def _listens(self) -> None:
        """The panel has its port."""
        recovery.start_finished()
        if self._failure is not None:
            _LOGGER.info("The panel works again")
            self._failure = None
            with contextlib.suppress(Exception):
                from boneio.hardware.display.early_oled import draw_status

                draw_status("Ready")

    def _show_page(self, reason: recovery.RecoveryReason, pause: float) -> None:
        with contextlib.suppress(Exception):
            from boneio.core import failure_page

            web = recovery.WebSettings(port=self._port, expose=str(self._expose))
            failure_page.show(web, reason, retry_in=pause)

    def _show_notice(self) -> None:
        """Keep it on the display until the panel is back."""
        with contextlib.suppress(Exception):
            title = "Panel not working"
            if not self.manager.display.show_notice(
                "panel", title, self._notice_lines, lambda: self._failure is not None
            ):  # no screens configured, the display still shows the start
                from boneio.hardware.display.early_oled import draw_recovery

                draw_recovery(title=title, message=" ".join(self._notice_lines()))

    def _notice_lines(self) -> list[str]:
        if (reason := self._failure) is None:
            return []
        what = f"Port {self._port} is in use." if self._port_taken else str(reason.error)
        return [what, "Outputs work.", "See the log."]

    @staticmethod
    async def _free_the_port() -> None:
        """Take the page saying what failed down, if it is up."""
        if page := sys.modules.get("boneio.core.failure_page"):
            await asyncio.to_thread(page.hide)

    async def _serve(self) -> None:
        _LOGGER.info("Starting HYPERCORN web server...")
        self._server_running = True
        if not self._stack_ready:
            await self._import_behind_loading_page()
        await self._serve_panel()

    async def _import_behind_loading_page(self) -> None:
        # Start a dummy server to show a loading screen while heavy imports run
        # This prevents the web UI from appearing completely unresponsive for 20s
        def response() -> bytes:
            watch = recovery.start_watch
            html = _loading_page(self._local_inputs_ready, self._last_failure, watch is not None and watch.hangs)
            return (
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"Content-Type: text/html; charset=utf-8\r\n"
                b"Cache-Control: no-store\r\n"
                b"Retry-After: 2\r\n"
                b"Connection: close\r\n"
                + (b"X-BoneIO-Failure: loading\r\n" if self._last_failure is not None else b"")
                + b"Content-Length: " + str(len(html)).encode() + b"\r\n"
                b"\r\n" + html
            )

        async def dummy_handler(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                # Browsers connect ahead of time and say nothing.
                async with asyncio.timeout(_LOADING_CLIENT_SECONDS):
                    request_line = await reader.readline()
                    if not request_line:
                        return
                    while True:
                        line = await reader.readline()
                        if not line or line == b"\r\n":
                            break

                    writer.write(response())
                    await writer.drain()
            except Exception:
                pass
            finally:
                writer.close()
                with contextlib.suppress(Exception):
                    await writer.wait_closed()

        await self._free_the_port()
        try:
            hosts = [b.rsplit(":", 1)[0] for b in await asyncio.to_thread(immediate_binds, self._expose, self._port)]
            dummy_server = await asyncio.start_server(dummy_handler, hosts, self._port)
            _LOGGER.info(f"Loading screen active on port {self._port}")
        except Exception as err:
            _LOGGER.warning(f"Could not bind dummy server on port {self._port}: {err}")
            dummy_server = None

        _LOGGER.info("Importing heavy web modules in background thread...")

        loop = asyncio.get_running_loop()
        native_enabled = getattr(self.config_helper, "native_api_enabled", False) is True
        try:
            await loop.run_in_executor(None, _import_panel, native_enabled)
        finally:
            if dummy_server:
                # Frees the port at once. Not waited for: that would last until
                # the last client has gone, and one may stay without a word.
                dummy_server.close()
        self._stack_ready = True
        self.stack_imported.set()
        _LOGGER.debug("Loading screen closed, starting actual server")

    async def _serve_panel(self) -> None:
        from hypercorn.asyncio import serve
        from hypercorn.config import Config

        listens = self._listens
        listeners: list[socket.socket] = []

        class _Config(Config):
            def create_sockets(self):
                sockets = super().create_sockets()
                # Not of the later listeners, which are served from a copy.
                if not listeners:
                    listeners.extend(sockets.insecure_sockets)
                listens()
                return sockets

        # Configure hypercorn (moved from __init__ for lazy loading)
        self._hypercorn_config = _Config()
        # Only what exists now: the panel answers on the loopback at once, and
        # docker0 is added by a second listener when Docker brings it up.
        self._hypercorn_config.bind = await asyncio.to_thread(
            immediate_binds, self._expose, self._port
        )
        self._hypercorn_config.use_reloader = False
        self._hypercorn_config.worker_class = "asyncio"

        # Configure Hypercorn's logging
        hypercorn_logger = logging.getLogger("hypercorn.error")
        hypercorn_logger.handlers = []  # Remove default handlers
        hypercorn_logger.propagate = True  # Use root logger's handlers

        # Configure access log
        hypercorn_access_logger = logging.getLogger("hypercorn.access")
        hypercorn_access_logger.handlers = []  # Remove default handlers
        hypercorn_access_logger.propagate = True  # Use root logger's handlers

        self._hypercorn_config.accesslog = hypercorn_access_logger
        self._hypercorn_config.errorlog = hypercorn_logger

        # Reduce timeouts for faster shutdown
        self._hypercorn_config.graceful_timeout = (
            2.0  # Wait max 2s for connections to close
        )
        self._hypercorn_config.keep_alive_timeout = 5  # Keep-alive timeout
        self._hypercorn_config.websocket_ping_interval = (
            20  # Ping interval (default is None)
        )

        async def shutdown_trigger() -> None:
            """Shutdown trigger for hypercorn"""
            _LOGGER.debug("Shutdown trigger waiting for event...")
            await self._shutdown_event.wait()
            _LOGGER.info(
                "Shutdown trigger activated, Hypercorn will now shutdown gracefully"
            )

        if getattr(self, "app", None) is None:
            from boneio.webui.app import init_app

            # Once: it adds to an application that takes nothing more after
            # its first request.
            self.app = init_app(
                manager=self.manager,
                yaml_config_file=self._yaml_config_file,
                auth_config=self._auth_config,
                jwt_secret=self.jwt_secret,
                config_helper=self.config_helper,
                web_server=self,
                web_security=self._security_config,
            )
        else:
            self.app.state.websocket_manager.reopen()

        # Assign websocket manager back to Manager so it can broadcast events
        if hasattr(self.app, "state") and hasattr(self.app.state, "websocket_manager"):
            self.manager._websocket_manager = self.app.state.websocket_manager

        served = self.first_response

        async def _announce_first_response(scope, receive, send):
            """The app, wrapped so we learn when it has answered something."""
            if served.is_set():
                await self.app(scope, receive, send)
                return

            async def _send(message):
                await send(message)
                # response.complete for HTTP, accept for a WebSocket: either
                # way somebody is looking at the UI now.
                if message["type"] in ("http.response.body", "websocket.accept") and not message.get(
                    "more_body", False
                ):
                    served.set()

            await self.app(scope, receive, _send)

        await self._free_the_port()
        server_task = asyncio.create_task(
            serve(
                app=cast("Framework", _announce_first_response),
                config=self._hypercorn_config,
                shutdown_trigger=shutdown_trigger,
            )
        )
        # Always in proxy mode, even when docker0 was there already: it can
        # come up between the bind above and any check made here, and then
        # nothing would ever bind it. When nothing is missing this ends quietly.
        late_bridge = (
            asyncio.create_task(self._serve_late_bridge(_announce_first_response))
            if self._expose == Exposure.PROXY
            else None
        )
        listening_check = asyncio.create_task(self._cancel_once_deaf(server_task, listeners))
        self.manager.set_web_server_status(status=True, bind=self._port)
        try:
            _LOGGER.debug("Waiting for Hypercorn server to complete...")
            await server_task
            if late_bridge:
                # Stops on the same shutdown event; let it close gracefully.
                await late_bridge
            _LOGGER.info("Hypercorn server task completed")
        except asyncio.CancelledError:
            _LOGGER.info("Hypercorn server task cancelled")
            if asyncio.current_task().cancelling():
                raise  # the application ends
            raise RuntimeError("the web server no longer listened") from None
        finally:
            listening_check.cancel()
            if late_bridge:
                late_bridge.cancel()
                if not self._shutdown_event.is_set() and not asyncio.current_task().cancelling():
                    # Its ports are wanted again; its clients are not waited for.
                    await asyncio.wait({late_bridge}, timeout=1)

    async def _cancel_once_deaf(self, server_task: asyncio.Task, listeners: list[socket.socket]) -> None:
        """End a server that has closed a port and only waits for clients to go.

        It closes its ports one after another and waits at each, so one closed
        is the end of all.

        Args:
            server_task: The server.
            listeners: What it listens on, filled in once it does.
        """
        while not listeners or all(listener.fileno() != -1 for listener in listeners):
            await asyncio.sleep(LISTENING_CHECK_SECONDS)
        if not self._shutdown_event.is_set():
            for listener in listeners:
                if listener.fileno() != -1:
                    asyncio.get_running_loop().remove_reader(listener)
                    listener.close()
            server_task.cancel()

    async def _serve_late_bridge(self, app) -> None:
        """Answer on docker0 and on the USB cable too, once each comes up.

        Node-RED's editor login reaches the panel through host.docker.internal,
        which is docker0, and on a cold boot dockerd brings it up well after the
        panel is serving. bb-usb-gadgets is ordered after boneio.service, so
        192.168.7.2 is never there when the panel first binds either, cable in
        or not — and the factory station reaches a fresh board only that way.

        Args:
            app: The ASGI application the first server is serving.
        """
        already = list(self._hypercorn_config.bind)
        port = self._port
        await asyncio.gather(
            self._serve_when(
                bind._default_bridge_up,
                lambda: bind.bridge_binds(port, 0, already),
                "the Docker bridge",
                app,
            ),
            self._serve_when(
                lambda: bool(bind.usb_gadget_addresses()),
                lambda: bind.usb_binds(port, already),
                "the USB cable",
                app,
            ),
        )

    async def _serve_when(self, ready, missing, what: str, app) -> None:
        """Wait for ``ready()``, then also listen on whatever ``missing()`` gives.

        The wait polls from the loop, one short check at a time, so a shutdown
        ends it at once: a thread asleep for minutes would hold the process exit
        for as long. A listener that cannot be bound is logged and given up; the
        panel keeps answering where it already does.

        Args:
            ready: Blocking check, run in a thread, true once it is worth binding.
            missing: Blocking call returning the bind strings still to add.
            what: Name for the log.
            app: The ASGI application the first server is serving.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + LATE_BRIDGE_WAIT_SECONDS
        while loop.time() < deadline and not await asyncio.to_thread(ready):
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._shutdown_event.wait(), bind._BRIDGE_POLL_SECONDS)
            if self._shutdown_event.is_set():
                return
        try:
            from hypercorn.asyncio import serve

            binds = await asyncio.to_thread(missing)
            if not binds or self._shutdown_event.is_set():
                return
            config = copy.copy(self._hypercorn_config)
            config.bind = binds
            _LOGGER.info("The panel now also answers on %s, %s being up", ", ".join(binds), what)
            await serve(
                cast("Framework", _without_lifespan(app)),
                config,
                shutdown_trigger=self._shutdown_event.wait,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("The panel could not also listen on %s: %s", what, err)

    async def trigger_shutdown(self) -> None:
        """Signal the web server to start its shutdown sequence."""
        _LOGGER.info("Web server shutdown triggered.")
        self._shutdown_event.set()

    async def _wait_shutdown(self):
        await self._shutdown_event.wait()
        _LOGGER.info("Shutdown signal received")

    async def stop_webserver(self) -> None:
        """Stop the web server."""
        if not self._server_running:
            return
        _LOGGER.info("Shutting down HYPERCORN web server...")
        self._server_running = False
        self._shutdown_event.set()

    async def stop_webserver2(self) -> None:
        """Stop the web server."""
        _LOGGER.info("Shutting down HYPERCORN web server...")
        self._server_running = False
        # await self.app.shutdown_handler()

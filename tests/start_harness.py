"""Run the real ``boneio run`` without hardware and with one thing broken.

Started as a process of its own by test_start_always_answers.py. ``FAULT`` in
the environment names what is broken, ``DRAWN`` a file that gets everything
drawn on the display before the display manager has it. Nothing here reaches
outside the machine: what announces, updates or switches the system is out.
"""

from __future__ import annotations

import contextlib
import os
import sys
import time
import types
from importlib.abc import MetaPathFinder
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FAULT = os.environ.get("FAULT", "")
SECRET = "Tajne-Haslo-99"


class _Broken(MetaPathFinder):
    """Modules that fail to import: ``import:<name>[,<name>]`` or ``syntax:<name>``."""

    def __init__(self, kind: str, names: list[str]) -> None:
        self.kind, self.names = kind, names

    def find_spec(self, name, path=None, target=None):
        if name not in self.names or Path("repaired").exists():
            return None
        if self.kind == "syntax":
            raise SyntaxError(f"invalid syntax near {SECRET}")
        raise ModuleNotFoundError(f"No module named {name!r} {SECRET}", name=name)


async def _nothing(*_args, **_kwargs) -> None:
    return None


def _stub(name: str, **attributes) -> None:
    module = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    sys.modules[name] = module


def main() -> None:
    kind, _, names = FAULT.partition(":")
    if kind in ("import", "syntax"):
        sys.meta_path.insert(0, _Broken(kind, names.split(",")))

    _stub("boneio.core.net.mdns", advertise=_nothing)
    _stub("boneio.core.proxy_switch", run=_nothing)
    _stub("boneio.core.nodered_guard", ensure_admin_auth=_nothing)

    # The system stays as it is. A module that is broken on purpose may be needed here.
    with contextlib.suppress(Exception):
        import boneio.migrations

        boneio.migrations.MigrationRunner.startup_check = lambda *_a, **_k: types.SimpleNamespace(value="ok")

    # No bus: a crash or a hang in the start is what opening it does.
    import smbus2

    from tests.mocks.i2c import MockSMBus

    def _open(bus=None, *_args, **_kwargs):
        # The display opens the bus by itself, first of all; there is none here.
        if "luma" in sys._getframe(1).f_globals["__name__"]:
            raise OSError("no display")
        if FAULT == "crash" or (FAULT == "crash-once" and not Path("crashed").exists()):
            Path("crashed").touch()
            raise RuntimeError(f"broker said no to {SECRET}")
        if FAULT == "hang":
            while not Path("let-go").exists():
                time.sleep(0.05)
        return MockSMBus(bus)

    smbus2.SMBus = _open

    from boneio.core import recovery

    recovery.HANG_AFTER_SECONDS = float(os.environ.get("HANG_AFTER", "600"))

    if drawn := os.environ.get("DRAWN"):
        from boneio.hardware.display import early_oled

        def _record(name):
            def draw(*args, **kwargs):
                with open(drawn, "a", encoding="utf-8") as f:
                    f.write(f"{name} {args} {kwargs} {getattr(early_oled, "_last_failure", None)}\n")

            return draw

        for name in ("draw_recovery", "draw_status", "draw_crash"):
            setattr(early_oled, name, _record(name))

    if FAULT.startswith("task-"):
        import asyncio

        from boneio.core.messaging.composite import CompositeMessageBus

        async def ends(_self):
            raise asyncio.CancelledError if FAULT == "task-cancelled" else ConnectionError(f"no {SECRET}")

        CompositeMessageBus.start_client = ends

    if FAULT == "automations-fail":
        from boneio.core.manager import Manager

        async def fails(_self):
            raise ConnectionError(f"no {SECRET}")

        Manager.reconnect_callback = fails

    if os.environ.get("BRIDGE"):
        # As behind the proxy: the loopback, and a bridge once Docker is up.
        from boneio.webui import bind

        def up() -> bool:
            return os.environ["BRIDGE"] == "up" or Path("bridge").exists()

        bind.docker_bridge_addresses = lambda: ["127.0.0.2"] if up() else []
        bind.usb_gadget_addresses = lambda: []
        bind._default_bridge_up = up
        bind._BRIDGE_POLL_SECONDS = 0.05

    if os.environ.get("SOON"):
        from boneio.webui import web_server

        web_server.RETRY_LATER_SECONDS = 0.5

    if FAULT == "web-hangs":
        from boneio.webui import web_server

        load = web_server._load_panel

        def slow(native_enabled):
            while not Path("let-go").exists():
                time.sleep(0.05)
            load(native_enabled)

        web_server._load_panel = slow

    if FAULT.startswith("web-"):
        from boneio.webui import web_server

        web_server.RETRY_SECONDS = (0.5, 0.5, 0.5)
        web_server.RETRY_LATER_SECONDS = 0.5
        web_server.LISTENING_CHECK_SECONDS = 0.2
        if FAULT == "web-dies":
            import asyncio

            import hypercorn.asyncio

            serve = hypercorn.asyncio.serve

            async def dies(app, config, shutdown_trigger):
                async def told_or_over():
                    over = asyncio.ensure_future(shutdown_trigger())
                    while not Path("die").exists() and not over.done():
                        await asyncio.sleep(0.05)

                if not Path("die").exists():
                    await serve(app, config, shutdown_trigger=told_or_over)
                if Path("die").exists() and not Path("serve-again").exists():
                    raise ConnectionError(f"no more {SECRET}")
                await serve(app, config, shutdown_trigger=shutdown_trigger)

            hypercorn.asyncio.serve = dies

    from boneio.bonecli import main as run

    run()


if __name__ == "__main__":
    main()

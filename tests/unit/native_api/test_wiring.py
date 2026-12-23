"""The native API exists only when the configuration turns it on, and then before anything is published."""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from boneio import runner
from boneio.core.messaging.composite import CompositeMessageBus
from boneio.core.messaging.local import LocalMessageBus

from .conftest import REPO, make_helper


def test_nothing_native_is_imported_when_disabled(tmp_path: Path):
    """In a fresh interpreter: a top-level import of the native API anywhere on these paths fails this."""
    script = textwrap.dedent(f"""
        import sys
        from unittest.mock import MagicMock

        sys.path.insert(0, "tests/unit/webui")
        from route_paths import all_paths

        import boneio.runner as runner
        from boneio.core.config.config_helper import ConfigHelper
        from boneio.core.messaging.composite import CompositeMessageBus

        helper = ConfigHelper(name="black", serial_override="blk_test01")
        assert runner.add_native_bus(CompositeMessageBus(), helper, False) is None

        from boneio.webui.app import init_app

        app = init_app(manager=MagicMock(), yaml_config_file={str(tmp_path / "config.yaml")!r},
                       config_helper=MagicMock(native_api_enabled=False), auth_config={{}},
                       jwt_secret="x" * 32)
        # The entities route is there either way, and off it answers without the API.
        import asyncio
        from boneio.webui.routes import entities

        assert "/api/entities" in all_paths(app)
        assert asyncio.run(entities.list_entities()).status_code == 409
        loaded = sorted(name for name in sys.modules if "native_api" in name)
        assert not loaded, loaded
        assert not {{"/api/native/ws", "/api/native/pairing"}} & all_paths(app)
        print("clean")
    """)
    (tmp_path / "config.yaml").write_text("web:\n  port: 8090\n", encoding="utf-8")
    done = subprocess.run([sys.executable, "-c", script], cwd=REPO, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and done.stdout.strip().endswith("clean"), done.stderr[-2000:]


def test_the_bus_is_added_only_when_enabled_and_not_on_an_offline_slave():
    from boneio.core.native_api.bus import NativeApiBus

    for helper, offline_slave in ((make_helper(), False), (make_helper(native_api_enabled=True), True)):
        composite = CompositeMessageBus()
        assert runner.add_native_bus(composite, helper, offline_slave) is None
        assert composite.buses == []

    composite = CompositeMessageBus()
    composite.add_bus(local := LocalMessageBus())
    native = runner.add_native_bus(composite, make_helper(native_api_enabled=True), False)
    assert isinstance(native, NativeApiBus)
    assert composite.buses == [local, native]


def test_the_bus_is_in_the_composite_before_the_manager_publishes():
    """Built before the Manager, so the first state and discovery it publishes reach the bus."""
    source = Path(runner.__file__).read_text(encoding="utf-8")
    assert 0 < source.index("add_native_bus(message_bus,") < source.index("manager = Manager(")


async def test_the_native_api_hears_what_the_broker_is_not_told():
    """With ``mqtt.publish_own`` off the message stops at the MQTT client; the bus beside it gets it whole."""
    from boneio.core.messaging.mqtt import MQTTClient

    helper = make_helper(native_api_enabled=True, publish_own=False)
    composite = CompositeMessageBus()
    composite.add_bus(mqtt := MQTTClient(host="broker", config_helper=helper))
    composite.add_bus(native := MagicMock(spec=LocalMessageBus))
    mqtt._entities_dropped = True
    prefix = helper.topic_prefix
    sent = [
        (f"{prefix}/output/lamp", {"state": "ON"}, True, 0),
        (f"{prefix}/input/btn", {"event_type": "single"}, False, 0),
        (f"homeassistant/light/{helper.serial_number}/lamp/config", {"name": "Lamp", "_boneio": {"id": "lamp"}}, True, 0),
        (f"{prefix}/state", "online", True, 0),
    ]
    for message in sent:
        composite.send_message(*message)
    assert [c.args for c in native.send_message.call_args_list] == sent
    assert not any(message.payload for message in mqtt.publish_queue._queue)


async def test_the_end_of_start_up_reaches_the_native_api():
    manager = MagicMock(mark_startup_complete=AsyncMock())
    native = MagicMock()
    await runner.finish_startup(manager, native)
    manager.mark_startup_complete.assert_awaited_once()
    native.mark_ready.assert_called_once()
    await runner.finish_startup(manager, None)   # without the native API


def test_init_app_twice_serves_the_socket_once(tmp_path: Path):
    from boneio.core.native_api.bus import NativeApiBus
    from boneio.webui.app import init_app
    from boneio.webui.middleware.auth import set_key_store, set_user_store
    from boneio.webui.routes import native_api as route

    config = tmp_path / "config.yaml"
    config.write_text("web:\n  port: 8090\n", encoding="utf-8")
    composite = CompositeMessageBus()
    composite.add_bus(native := NativeApiBus(make_helper(native_api_enabled=True)))
    manager = MagicMock(message_bus=composite)
    try:
        for _ in range(2):
            app = init_app(manager=manager, yaml_config_file=str(config),
                           config_helper=MagicMock(native_api_enabled=True), auth_config={}, jwt_secret="x" * 32)
            app.middleware_stack = None
        mounted = [r for r in app.router.routes if getattr(r, "original_router", None) is route.router]
        assert len(mounted) == 1
        # Ahead of the panel's catch-all, which would answer the pairing GET with index.html.
        catch_all = [i for i, r in enumerate(app.router.routes) if ":path}" in getattr(r, "path", "")]
        assert all(app.router.routes.index(mounted[0]) < i for i in catch_all)
        assert route._bus is native
    finally:
        route.set_native_bus(None)
        set_user_store(None)
        set_key_store(None)

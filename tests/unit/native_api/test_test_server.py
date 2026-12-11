"""The test server stands in for a controller: the real application, route, bus and keys, a fake controller."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path

from fastapi.testclient import TestClient

from boneio.core.native_api.entities import Skipped, describe

from .conftest import load_test_server


@contextlib.contextmanager
def _served(tmp_path: Path, serial: str) -> Iterator[tuple[TestClient, str]]:
    from boneio.webui.middleware.auth import set_key_store, set_user_store
    from boneio.webui.routes import native_api as route

    app, key, _ = load_test_server().build(serial, "Test", tmp_path / serial)
    try:
        # From the loopback, without TLS, as the test server is reached.
        with TestClient(app, client=("127.0.0.1", 50000)) as tc:
            yield tc, key
    finally:
        route.set_native_bus(None)
        app.middleware_stack = None
        set_user_store(None)
        set_key_store(None)


def _connect(tc: TestClient, key: str):
    return tc.websocket_connect("/api/native/ws", headers={"Authorization": f"Bearer {key}"})


def _answer(ws, number: int, entity: str) -> tuple[dict, dict]:
    """The command's result and the entity's next state, whichever comes first."""
    result = state = None
    while result is None or state is None:
        message = ws.receive_json()
        if message["type"] == "result" and message["id"] == number:
            result = message
        elif message["type"] == "state" and message["entity"] == entity:
            state = message["state"]
    return result, state


def test_the_profile_has_every_shape_the_controllers_at_hand_lack(catalogue, helper):
    described = []
    for platform, payload in catalogue.values():
        with contextlib.suppress(Skipped):
            described.append(describe(platform, payload, helper))
    assert any(e.device["kind"] == "via" and e.public["source"] == "modbus" for e in described)
    assert any(e.platform == "cover" and e.public.get("tilt") for e in described)
    assert any(e.platform == "cover" and e.public["source"] == "template" for e in described)   # a gate
    assert any(e.platform == "light" and e.public.get("brightness") for e in described)
    assert any(e.platform == "valve" and e.public["source"] == "irrigation" for e in described)
    assert {"climate", "water_heater", "alarm_control_panel"} <= {e.platform for e in described}


def test_two_instances_answer_with_their_own_serial(tmp_path):
    """One after the other: the application is one per process, so side by side means two processes."""
    for serial in ("blk_a", "blk_b"):
        with _served(tmp_path, serial) as (tc, key), _connect(tc, key) as ws:
            assert ws.receive_json()["serial"] == serial
            ws.send_json({"type": "subscribe", "version": 1})
            snapshot = ws.receive_json()
            assert snapshot["entities"] and all(serial in e["id"] for e in snapshot["entities"])


def test_every_entity_with_a_state_starts_with_one(tmp_path):
    with _served(tmp_path, "blk_test01") as (tc, key), _connect(tc, key) as ws:
        ws.receive_json()
        ws.send_json({"type": "subscribe", "version": 1})
        entities = ws.receive_json()["entities"]
    unknown = [
        e["id"] for e in entities
        if e["platform"] not in ("event", "button")
        and (e["state"] is None or all(v is None for k, v in e["state"].items() if k != "attributes"))
    ]
    assert unknown == []
    assert all(e["available"] for e in entities)


def test_a_command_changes_switch_light_and_cover_on_the_test_server(tmp_path):
    with _served(tmp_path, "blk_test01") as (tc, key), _connect(tc, key) as ws:
        ws.receive_json()
        ws.send_json({"type": "subscribe", "version": 1})
        ws.receive_json()
        for number, (entity, command, args, expected) in enumerate([
            ("boneio_blk_test01_outputout1", "toggle", {}, {"on": True}),
            ("boneio_blk_test01_outputout3", "turn_on", {"brightness": 200}, {"on": True, "brightness": 200}),
            ("boneio_blk_test01_coverc2", "tilt_step_open", {}, {"state": "open", "position": 40, "tilt": 80}),
            ("boneio_blk_test01_coverc2", "set_position", {"position": 0}, {"state": "closed", "position": 0,
                                                                            "tilt": 80}),
            ("boneio_blk_test01_can_outputcan_s1_led1", "turn_on", {}, {"on": True, "brightness": 255}),
        ]):
            ws.send_json({"type": "command", "id": number, "entity": entity, "command": command, "args": args})
            assert _answer(ws, number, entity) == ({"type": "result", "id": number, "ok": True}, expected)

"""The test server stands in for a controller: the real application, route, bus and keys, a fake controller."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from boneio.core.config.yaml_util import load_yaml_file
from boneio.core.native_api.entities import Skipped, describe

from .conftest import load_test_server


@contextlib.contextmanager
def _built(tmp_path: Path, serial: str) -> Iterator[tuple[Any, str, Any]]:
    """The test server's (app, key, bus), and nothing of it left behind afterwards."""
    from boneio.webui.middleware.auth import set_key_store, set_user_store
    from boneio.webui.routes import native_api as route

    app, key, native_bus = load_test_server().build(serial, "Test", tmp_path / serial)
    try:
        yield app, key, native_bus
    finally:
        route.set_native_bus(None)
        app.middleware_stack = None
        set_user_store(None)
        set_key_store(None)


@contextlib.contextmanager
def _served(tmp_path: Path, serial: str) -> Iterator[tuple[TestClient, str]]:
    # From the loopback, without TLS, as the test server is reached.
    with _built(tmp_path, serial) as (app, key, _), TestClient(app, client=("127.0.0.1", 50000)) as tc:
        yield tc, key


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


async def test_a_click_sends_its_event_then_the_output_it_switches_with_the_same_number(tmp_path):
    from boneio.core.native_api.bus import Client

    with _built(tmp_path, "blk_test01") as (app, _, native_bus):
        client = Client()
        native_bus.clients.add(client)
        native_bus.subscribe(client, None)
        client.drain()
        await app.state.manager.click()
        event, state = (json.loads(text) for text in client.drain())

    assert (event["type"], event["entity"], event["event_type"]) == ("event", "boneio_blk_test01_inputin1", "single")
    assert (state["type"], state["entity"], state["state"]) == ("state", "boneio_blk_test01_outputout1", {"on": True})
    assert state["cause"] == {"kind": "input", "seq": event["seq"], "id": "in1", "name": "Hall button",
                              "event_type": "single"}


@pytest.fixture
def areas(tmp_path, monkeypatch):
    """The test server, a client to ask and a subscribed one that watches; and the server's config file."""
    from boneio.webui.routes import config_core

    # A write schedules a rebuild of the panel's cache 30 s later: not in a test.
    monkeypatch.setattr(config_core, "_schedule_debounced_cache_rebuild", lambda config_file: None)
    with _served(tmp_path, "blk_test01") as (tc, key), _connect(tc, key) as watcher, _connect(tc, key) as ws:
        watcher.receive_json()
        watcher.send_json({"type": "subscribe", "version": 1})
        watcher.receive_json()
        ws.receive_json()
        yield ws, watcher, tmp_path / "blk_test01" / "config.yaml"


def _ask(ws, message: dict) -> dict:
    ws.send_json({"id": 1, **message})
    return ws.receive_json()


def _set(ws, device: str, area_name) -> dict:
    return _ask(ws, {"type": "set_area", "device": f"blk_test01_{device}", "area_name": area_name})


OK = {"type": "result", "id": 1, "ok": True}


def _heard(watcher, entity: str, area: str | None) -> list[dict]:
    """What the watcher is sent up to and with the update that puts ``entity`` in ``area``."""
    heard: list[dict] = []
    while not heard or heard[-1]["type"] != "entity_updated" or (
            heard[-1]["entity"]["id"], heard[-1]["entity"]["area"]) != (entity, area):
        heard.append(watcher.receive_json())
    return heard


def test_a_device_moves_to_a_new_area_and_a_watching_client_hears_it(areas):
    ws, watcher, config = areas

    assert _set(ws, "output_out1", "Kitchen") == OK

    heard = _heard(watcher, "boneio_blk_test01_outputout1_duration", "kitchen")
    assert heard[0] == {"type": "areas", "areas": [{"id": "salon", "name": "Salon"},
                                                   {"id": "kitchen", "name": "Kitchen"}]}
    assert {(m["type"], (m.get("entity") or m.get("device"))["id"], (m.get("entity") or m.get("device"))["area"])
            for m in heard[1:]} == {
        ("device_updated", "blk_test01_output_out1", "kitchen"),
        ("entity_updated", "boneio_blk_test01_outputout1", "kitchen"),
        ("entity_updated", "boneio_blk_test01_outputout1_duration", "kitchen"),
    }
    written = load_yaml_file(str(config))
    assert written["areas"][-1] == {"id": "kitchen", "name": "Kitchen"}
    assert next(e for e in written["output"] if e["id"] == "out1")["area"] == "kitchen"

    stamp = config.stat().st_mtime_ns
    assert _set(ws, "output_out1", "kitchen") == OK
    assert config.stat().st_mtime_ns == stamp


@pytest.mark.parametrize(("source", "section", "item"), [
    ("output", "output", "out2"), ("group", "output_group", "g1"), ("cover", "cover", "c1"),
    ("input", "binary_sensor", "in2"),
])
def test_every_kind_a_client_may_move_moves(areas, source, section, item):
    ws, watcher, config = areas
    entity = f"boneio_blk_test01_{source}{item}"

    assert _set(ws, f"{source}_{item}", "Kitchen") == OK
    assert "entity_removed" not in {m["type"] for m in _heard(watcher, entity, "kitchen")}
    assert next(e for e in load_yaml_file(str(config))[section] if e["id"] == item)["area"] == "kitchen"

    assert _set(ws, f"{source}_{item}", None) == OK
    _heard(watcher, entity, None)
    assert "area" not in next(e for e in load_yaml_file(str(config))[section] if e["id"] == item)


def test_an_area_is_renamed_and_a_watching_client_hears_it(areas):
    ws, watcher, config = areas

    assert _ask(ws, {"type": "rename_area", "area_name": "salon", "new_name": "Living room"}) == OK

    assert watcher.receive_json() == {"type": "areas", "areas": [{"id": "salon", "name": "Living room"}]}
    assert load_yaml_file(str(config))["areas"] == [{"id": "salon", "name": "Living room"}]


@pytest.mark.parametrize(("device", "error"), [
    ("blk_test01", "area_not_supported"),                    # the controller itself
    ("blk_test01_template_th1", "area_not_supported"),
    ("blk_test01_modbus_sdm", "area_not_supported"),
    ("blk_test01_can_s1", "area_not_supported"),             # a slave boneIO Black on CAN
    ("blk_test01_can_s1_led1", "area_not_supported"),        # and one of its outputs
    ("blk_test01_irrigation_garden", "area_not_supported"),
    ("nothing", "unknown_device"),
])
def test_what_a_controller_refuses_the_test_server_refuses(areas, device, error):
    ws, _, config = areas
    text = config.read_text(encoding="utf-8")

    answer = _ask(ws, {"type": "set_area", "device": device, "area_name": "Kitchen"})

    assert answer == {**OK, "ok": False, "error": error}
    assert config.read_text(encoding="utf-8") == text

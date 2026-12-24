"""A client puts a device in an area by its name, and renames an area, over the socket.

The controller behind the socket is the one of ``tests.mocks.area_controller``,
its configuration real files: what is written is read back from disk.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.websockets import WebSocketDisconnect

from boneio.core.config import yaml_util
from boneio.core.config.yaml_util import load_yaml_file
from boneio.core.manager import inputs as inputs_module
from boneio.core.manager import outputs as outputs_module
from boneio.core.native_api.bus import Client, NativeApiBus
from boneio.webui import rate_limit
from boneio.webui.routes import config_backups, config_core
from boneio.webui.routes import native_api as route
from tests.mocks.area_controller import announce_all, build

from .conftest import load_test_server

WS = "wss://testserver" + route.WS_PATH
SERIAL = "blk_test01"

CONFIG = """\
web:
  port: 8090
mqtt:
  host: localhost
  password: !secret mqtt_password
areas:
- id: salon
  name: Salon
- id: kuchnia
  name: Kuchnia
output:
- id: out1
  name: Lamp
  kind: mcp
  mcp_id: mcp1
  pin: 0
  output_type: light
  area: salon
  adjustable_duration: true
- id: out2
  name: Fan
  kind: mcp
  mcp_id: mcp1
  pin: 1
  output_type: switch
  area: salon
- id: up
  kind: mcp
  mcp_id: mcp1
  pin: 2
  output_type: cover
- id: down
  kind: mcp
  mcp_id: mcp1
  pin: 3
  output_type: cover
output_group:
- id: grupa
  name: Both
  outputs:
  - out1
  - out2
  area: salon
cover:
- id: roleta
  name: Blind
  open_relay: up
  close_relay: down
  open_time: 10s
  close_time: 10s
  area: salon
  facade_azimuth: 90
event:
- id: btn
  pin: P8_7
  area: salon
binary_sensor: !include inputs.yaml
"""
INPUTS = "- id: door\n  pin: P8_8\n  area: salon\n"


@pytest.fixture
def api(native_client, monkeypatch):
    """The socket in front of a controller whose configuration is on disk; backups and panels recorded."""
    return make_api(native_client, monkeypatch)


def make_api(native_client, monkeypatch):
    """What ``api`` is, built from this module's ``CONFIG`` and the controller's ``OUTPUTS`` as they are now."""
    nc = native_client
    config = Path(nc.app.state.yaml_config_file)
    config.write_text(CONFIG, encoding="utf-8")
    (config.parent / "inputs.yaml").write_text(INPUTS, encoding="utf-8")
    (config.parent / "secrets.yaml").write_text("mqtt_password: sekret\n", encoding="utf-8")

    ctl = nc.tc.portal.call(functools.partial(build, serial=SERIAL))
    native = NativeApiBus(ctl.helper)
    record = ctl.mgr.send_message

    def send(topic, payload, retain=False, **_):
        record(topic, payload, retain=retain)
        native.send_message(topic, payload, retain=retain)

    ctl.mgr.send_message = send
    nc.tc.portal.call(announce_all, ctl.mgr)
    profile = load_test_server().profile(ctl.helper)
    for name in ("climate", "modbus_sensor", "cpu"):
        platform, object_id, payload = profile[name]
        native.send_message(f"homeassistant/{platform}/{SERIAL}/{object_id}/config", payload, retain=True)
    ctl.sent.clear()
    route.set_native_bus(native)
    nc.app.state.manager = ctl.mgr

    monkeypatch.setattr(outputs_module, "DISCOVERY_REMOVAL_PAUSE", 0)
    monkeypatch.setattr(inputs_module, "DISCOVERY_REMOVAL_PAUSE", 0)
    monkeypatch.setattr(config_core, "_schedule_debounced_cache_rebuild", lambda config_file: None)
    backups = AsyncMock(return_value=True)
    monkeypatch.setattr(config_backups, "restore_point", backups)
    told = AsyncMock()
    monkeypatch.setattr(config_core, "tell_panels", told)
    started: list[tuple] = []

    async def announce(sections, done):
        started.append((sections, done, len(reloads)))

    monkeypatch.setattr(config_core, "_announce_reload", announce)
    reloads: list[list[str]] = []

    async def reload_config(sections):
        # A rename that held the lock while reloading would wait here for ever.
        async with asyncio.timeout(1), ctl.mgr._reload_lock:
            reloads.append(sections)
        return {"status": "success"}

    monkeypatch.setattr(ctl.mgr, "reload_config", reload_config)
    return SimpleNamespace(
        nc=nc, ctl=ctl, mgr=ctl.mgr, native=native, profile=profile, config=config,
        inputs=config.parent / "inputs.yaml", backups=backups, told=told, reloads=reloads, started=started,
    )


def _ask(api, message: dict) -> dict:
    with api.nc.tc.websocket_connect(WS, headers={"Authorization": f"Bearer {api.nc.secret}"}) as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_json(message)
        return ws.receive_json()


def _set(api, device: str, area_name=..., request_id=5) -> dict:
    message = {"type": "set_area", "id": request_id, "device": device}
    if area_name is not ...:
        message["area_name"] = area_name
    return _ask(api, message)


def _rename(api, old, new=..., request_id=6) -> dict:
    message = {"type": "rename_area", "id": request_id, "area_name": old}
    if new is not ...:
        message["new_name"] = new
    return _ask(api, message)


def _device(source: str, item_id: str) -> str:
    return f"{SERIAL}_{source}_{item_id}"


def _ok(answer: dict, request_id=5) -> None:
    assert answer == {"type": "result", "id": request_id, "ok": True}, answer


def _error(answer: dict, code: str) -> None:
    assert answer["ok"] is False and answer["error"] == code, answer


def _without(text: str, section: str) -> str:
    """The file's text with one top-level section's block taken out."""
    kept, skipping = [], False
    for line in text.splitlines(keepends=True):
        if line.strip() and line[0] not in " -":
            skipping = line.startswith(f"{section}:")
        if not skipping:
            kept.append(line)
    return "".join(kept)


def _stamps(api) -> tuple[int, int]:
    return api.config.stat().st_mtime_ns, api.inputs.stat().st_mtime_ns


def _unchanged(api) -> None:
    assert api.config.read_text(encoding="utf-8") == CONFIG
    assert api.inputs.read_text(encoding="utf-8") == INPUTS
    api.backups.assert_not_awaited()
    api.told.assert_not_awaited()


def test_an_output_moves_to_the_area_named_as_home_assistant_names_it(api):
    live = api.mgr.outputs.get_output("out1")
    watcher = Client()
    api.native.clients.add(watcher)
    api.native.subscribe(watcher, None)
    watcher.drain()

    _ok(_set(api, _device("output", "out1"), " KUCHNIA "))

    told = [json.loads(text) for text in watcher.drain()]
    assert "entity_removed" not in {m["type"] for m in told}
    updated = {m["entity"]["id"] for m in told if m["type"] == "entity_updated"}
    assert {m["device"]["id"]: m["device"]["area"] for m in told if m["type"] == "device_updated"} == {
        _device("output", "out1"): "kuchnia"}
    # The output, its duration, and the energy sensors that follow its area; nothing else.
    assert updated == {f"boneio_{SERIAL}_outputout1", f"boneio_{SERIAL}_outputout1_duration",
                       f"boneio_{SERIAL}_sensorves1_power", f"boneio_{SERIAL}_sensorves1_energy"}

    assert api.mgr.outputs.get_output("out1") is live and live.area == "kuchnia"
    assert api.ctl.mcp.mock_calls == []
    written = load_yaml_file(str(api.config))
    assert written["output"][0] == {
        "id": "out1", "name": "Lamp", "kind": "mcp", "mcp_id": "mcp1", "pin": 0, "output_type": "light",
        "area": "kuchnia", "adjustable_duration": True,
    }
    assert written["output"][1:] == _parsed(CONFIG, api.config)["output"][1:]
    assert _without(api.config.read_text(encoding="utf-8"), "output") == _without(CONFIG, "output")
    api.backups.assert_awaited_once()
    api.told.assert_awaited_once_with(["output"])
    assert api.native.entities  # the bus still knows its entities
    moved = [e for e in api.native.entities if e.device["id"] == _device("output", "out1")]
    assert moved and all(e.device["area"] == "kuchnia" for e in moved)


def _parsed(text: str, beside: Path) -> dict:
    """``text`` read as a configuration file beside ``beside``, so its includes and secrets are found."""
    scratch = beside.with_name("scratch.yaml")
    scratch.write_text(text, encoding="utf-8")
    try:
        return load_yaml_file(str(scratch))
    finally:
        scratch.unlink()


def test_a_new_area_is_added_first_and_secrets_and_includes_stay(api):
    watcher = Client()
    api.native.clients.add(watcher)
    api.native.subscribe(watcher, None)
    watcher.drain()

    _ok(_set(api, _device("input", "door"), "Łazienka"))

    kinds = [json.loads(text)["type"] for text in watcher.drain()]
    assert kinds[0] == "areas" and "entity_updated" in kinds

    text = api.config.read_text(encoding="utf-8")
    assert "  password: !secret mqtt_password\n" in text
    assert "binary_sensor: !include inputs.yaml\n" in text
    assert "sekret" not in text
    assert _without(text, "areas") == _without(CONFIG, "areas")
    assert load_yaml_file(str(api.config))["areas"] == [
        {"id": "salon", "name": "Salon"}, {"id": "kuchnia", "name": "Kuchnia"},
        {"id": "lazienka", "name": "Łazienka"},
    ]
    assert load_yaml_file(str(api.inputs)) == [{"id": "door", "pin": "P8_8", "area": "lazienka"}]
    assert api.ctl.helper.areas["lazienka"] == "Łazienka"
    assert api.mgr.inputs.get_input("door").area == "lazienka"
    api.told.assert_awaited_once_with(["binary_sensor", "areas"])


def test_clearing_the_area_takes_the_key_out(api):
    _ok(_set(api, _device("cover", "roleta"), None))

    entry = load_yaml_file(str(api.config))["cover"][0]
    assert "area" not in entry and entry["facade_azimuth"] == 90
    assert api.mgr.covers.get_cover("roleta").area is None


def test_a_group_and_an_event_move_too(api):
    _ok(_set(api, _device("group", "grupa"), "Kuchnia"))
    _ok(_set(api, _device("input", "btn"), "kuchnia"))

    written = load_yaml_file(str(api.config))
    assert written["output_group"][0]["area"] == "kuchnia"
    assert written["event"][0]["area"] == "kuchnia"
    assert api.mgr.outputs.get_output_group("grupa").area == "kuchnia"
    assert api.mgr.inputs.get_input("btn").area == "kuchnia"


def test_the_area_it_is_in_already_writes_and_announces_nothing(api):
    stamps = _stamps(api)

    _ok(_set(api, _device("output", "out1"), "salon"))
    _ok(_rename(api, "Salon", "Salon"), request_id=6)

    assert _stamps(api) == stamps
    _unchanged(api)
    assert api.ctl.sent == [] and api.reloads == []


@pytest.mark.parametrize(("device", "code"), [
    ("nothing_at_all", "unknown_device"),
    (SERIAL, "area_not_supported"),
    ("modbus", "area_not_supported"),
    ("climate", "area_not_supported"),
])
def test_what_cannot_be_moved_is_refused_and_nothing_written(api, device, code):
    if device in api.profile:
        device = next(e.device["id"] for e in api.native.entities
                      if e.public["id"] == api.profile[device][2]["unique_id"])
    elif device == "modbus":
        device = next(e.device["id"] for e in api.native.entities if e.config["_boneio"]["source"] == "modbus")

    _error(_set(api, device, "Kuchnia"), code)

    _unchanged(api)
    assert api.ctl.sent == []


@pytest.mark.parametrize("area_name", [..., "", "   ", "a\nb", 5, ["Salon"], "x" * 101])
def test_a_bad_area_name_is_invalid_args(api, area_name):
    _error(_set(api, _device("output", "out1"), area_name), "invalid_args")
    _unchanged(api)


@pytest.mark.parametrize("message", [
    {"type": "set_area", "device": f"{SERIAL}_output_out1", "area_name": "Salon"},
    {"type": "set_area", "id": 1.5, "device": f"{SERIAL}_output_out1", "area_name": "Salon"},
    {"type": "set_area", "id": 1, "device": 5, "area_name": "Salon"},
    {"type": "set_area", "id": 1, "area_name": "Salon"},
    {"type": "rename_area", "area_name": "Salon", "new_name": "Hall"},
    {"type": "rename_area", "id": None, "area_name": "Salon", "new_name": "Hall"},
])
def test_a_request_without_a_usable_id_or_device_closes_1003(api, message):
    with api.nc.tc.websocket_connect(WS, headers={"Authorization": f"Bearer {api.nc.secret}"}) as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_json(message)
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 1003
    _unchanged(api)


def test_both_are_rate_limited(api, monkeypatch):
    with api.nc.tc.websocket_connect(WS, headers={"Authorization": f"Bearer {api.nc.secret}"}) as ws:
        assert ws.receive_json()["type"] == "hello"
        monkeypatch.setattr(rate_limit.key_rate_limiter, "hit", lambda key_id: False)
        ws.send_json({"type": "set_area", "id": 1, "device": _device("output", "out1"), "area_name": "Kuchnia"})
        _error(ws.receive_json(), "rate_limited")
        ws.send_json({"type": "rename_area", "id": 2, "area_name": "Salon", "new_name": "Hall"})
        _error(ws.receive_json(), "rate_limited")

    _unchanged(api)


def test_without_a_backup_nothing_is_written(api):
    api.backups.return_value = False

    _error(_set(api, _device("output", "out1"), "Kuchnia"), "internal")
    _error(_rename(api, "Salon", "Hall"), "internal")

    assert api.config.read_text(encoding="utf-8") == CONFIG
    assert api.mgr.outputs.get_output("out1").area == "salon"
    assert api.ctl.sent == [] and api.reloads == []


@pytest.mark.parametrize("area_name", ["Kuchnia", "Łazienka"])
@pytest.mark.parametrize("entries", ["twice", "never"])
def test_the_entry_must_be_in_the_file_exactly_once(api, entries, area_name):
    out1 = CONFIG.index("- id: out1")
    block = CONFIG[out1:CONFIG.index("- id: out2")]
    text = CONFIG.replace(block, block + block) if entries == "twice" else CONFIG.replace("id: out1", "id: out9")
    api.config.write_text(text, encoding="utf-8")

    _error(_set(api, _device("output", "out1"), area_name), "internal")

    assert api.config.read_text(encoding="utf-8") == text
    assert api.ctl.helper.areas == {"salon": "Salon", "kuchnia": "Kuchnia"}
    assert api.mgr.outputs.get_output("out1").area == "salon"
    assert api.ctl.sent == []


def test_a_failed_write_changes_nothing_live(api, monkeypatch):
    monkeypatch.setattr(yaml_util, "update_config_section",
                        lambda *args: {"status": "error", "message": "disk full"})

    _error(_set(api, _device("cover", "roleta"), "Kuchnia"), "internal")

    assert api.mgr.covers.get_cover("roleta").area == "salon"
    assert api.ctl.sent == []
    api.told.assert_not_awaited()


def test_a_move_that_fails_is_reloaded_from_the_file(api, monkeypatch):
    monkeypatch.setattr(api.mgr.outputs, "move_to_area", AsyncMock(side_effect=RuntimeError("broken")))
    reload = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(api.mgr, "_reload_config_locked", reload)

    _ok(_set(api, _device("output", "out1"), "Kuchnia"))

    reload.assert_awaited_once_with(["output"])
    assert load_yaml_file(str(api.config))["output"][0]["area"] == "kuchnia"
    api.told.assert_awaited_once_with(["output"])


def test_a_move_that_fails_and_cannot_be_reloaded_is_internal(api, monkeypatch, caplog):
    monkeypatch.setattr(api.mgr.outputs, "move_to_area", AsyncMock(side_effect=RuntimeError("broken")))
    monkeypatch.setattr(api.mgr, "_reload_config_locked", AsyncMock(return_value={"status": "error"}))

    with caplog.at_level(logging.ERROR):
        _error(_set(api, _device("output", "out1"), "Kuchnia"), "internal")

    # Saved, though not live: the file is what the controller runs after a restart. No panel is told.
    assert load_yaml_file(str(api.config))["output"][0]["area"] == "kuchnia"
    api.told.assert_not_awaited()


def test_an_area_is_renamed_without_holding_the_reload_lock(api):
    _ok(_rename(api, "SALON", " Salon Duży "), request_id=6)

    text = api.config.read_text(encoding="utf-8")
    assert load_yaml_file(str(api.config))["areas"][0] == {"id": "salon", "name": "Salon Duży"}
    assert _without(text, "areas") == _without(CONFIG, "areas")
    assert api.reloads == [["areas"]]
    api.backups.assert_awaited_once()
    assert api.started == [(["areas"], False, 0)]  # before the reload
    api.told.assert_awaited_once_with(["areas"])


def test_a_rename_may_change_only_the_case(api):
    _ok(_rename(api, "salon", "SALON"), request_id=6)
    assert load_yaml_file(str(api.config))["areas"][0]["name"] == "SALON"


@pytest.mark.parametrize(("old", "new", "code"), [
    ("Łazienka", "Hall", "unknown_area"),
    ("Salon", " kuch nia", "area_name_taken"),
    ("Salon", ..., "invalid_args"),
    ("Salon", "", "invalid_args"),
    ("Salon", 5, "invalid_args"),
    (None, "Hall", "invalid_args"),
    ("Salon", "a b", "invalid_args"),
])
def test_a_rename_that_cannot_be_is_refused(api, old, new, code):
    _error(_rename(api, old, new), code)
    _unchanged(api)
    assert api.reloads == []


def test_a_rename_whose_reload_fails_is_internal(api, monkeypatch):
    monkeypatch.setattr(api.mgr, "reload_config", AsyncMock(return_value={"status": "error"}))

    _error(_rename(api, "Salon", "Hall"), "internal")

    assert load_yaml_file(str(api.config))["areas"][0]["name"] == "Hall"
    api.told.assert_not_awaited()


def test_the_examples_in_the_doc_work(api, doc_examples):
    set_area, rename_area = doc_examples["set_area"], doc_examples["rename_area"]

    _ok(_ask(api, set_area), request_id=set_area["id"])
    _ok(_ask(api, rename_area), request_id=rename_area["id"])

    assert api.mgr.outputs.get_output(set_area["device"].removeprefix(f"{SERIAL}_output_")).area is not None
    names = [area["name"] for area in load_yaml_file(str(api.config))["areas"]]
    assert set_area["area_name"] in names and rename_area["new_name"] in names


async def test_panels_are_told_and_a_panel_that_fails_is_only_logged(monkeypatch, caplog):
    manager = object()
    broadcasts: list[dict] = []
    pushed: list[object] = []

    async def broadcast(message):
        broadcasts.append(message)

    async def push(to):
        pushed.append(to)

    monkeypatch.setattr(config_core, "_app_state", SimpleNamespace(manager=manager))
    monkeypatch.setattr(config_core, "_websocket_manager", SimpleNamespace(broadcast=broadcast))
    monkeypatch.setattr(config_core, "_broadcast_states", push)

    await config_core.tell_panels(["output"])

    assert broadcasts == [{"event_type": "config_reload", "sections": ["output"], "done": True}]
    assert pushed == [manager]

    monkeypatch.setattr(config_core, "_websocket_manager", SimpleNamespace(broadcast=AsyncMock(side_effect=OSError)))
    monkeypatch.setattr(config_core, "_broadcast_states", AsyncMock(side_effect=OSError))
    with caplog.at_level(logging.WARNING):
        await config_core.tell_panels(["areas"])
    assert any("panel" in record.getMessage() for record in caplog.records)

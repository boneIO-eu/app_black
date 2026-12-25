"""A client renames a device of the controller over the socket, as far as the client permissions let it.

The controller behind the socket is the one of ``tests.mocks.area_controller``, its configuration real
files: what is written is read back from disk. One output has no ``id`` in the file, so its id is the
one its manager derives from the name, which a rename must not move.
"""

from __future__ import annotations

import functools

import pytest
from starlette.websockets import WebSocketDisconnect

from boneio.core.config.yaml_util import load_yaml_file
from boneio.webui import rate_limit
from tests.mocks import area_controller
from tests.mocks.area_controller import build, full_discovery

from . import test_areas_ws as areas
from .test_areas_ws import SERIAL, WS, _device, _error, _ok, _without

BARE = {"name": "Salon Lamp", "kind": "mcp", "mcp_id": "mcp1", "pin": 4, "output_type": "light"}
BARE_YAML = "- name: Salon Lamp\n  kind: mcp\n  mcp_id: mcp1\n  pin: 4\n  output_type: light\n"
CONFIG = areas.CONFIG.replace("output_group:\n", BARE_YAML + "output_group:\n", 1)


@pytest.fixture
def api(native_client, monkeypatch):
    monkeypatch.setattr(area_controller, "OUTPUTS", [*area_controller.OUTPUTS, BARE])
    monkeypatch.setattr(areas, "CONFIG", CONFIG)
    made = areas.make_api(native_client, monkeypatch)
    native_client.keys.set_permissions(native_client.key.id, {"names": True})
    return made


def _name(api, device: str, name=..., request_id=5) -> dict:
    message = {"type": "rename", "id": request_id, "device": device}
    if name is not ...:
        message["name"] = name
    return areas._ask(api, message)


def _entry(api, section: str, item_id: str) -> dict:
    return next(e for e in load_yaml_file(str(api.config))[section] if e.get("id") == item_id)


def test_an_output_is_renamed_and_its_section_reloaded(api):
    _ok(_name(api, _device("output", "out1"), "  Reading lamp "))

    entry = _entry(api, "output", "out1")
    assert entry == {"id": "out1", "name": "Reading lamp", "kind": "mcp", "mcp_id": "mcp1", "pin": 0,
                     "output_type": "light", "area": "salon", "adjustable_duration": True}
    text = api.config.read_text(encoding="utf-8")
    assert "  password: !secret mqtt_password\n" in text and "binary_sensor: !include inputs.yaml\n" in text
    assert _without(text, "output") == _without(CONFIG, "output")
    api.backups.assert_awaited_once()
    assert api.reloads == [["output"]]
    assert api.started == [(["output"], False, 0)]  # before the reload
    api.told.assert_awaited_once_with(["output"])


def test_an_output_without_an_id_keeps_the_one_its_name_gave_it(api):
    device = _device("output", "SalonLamp")
    before = {topic: payload for topic, payload in api.nc.tc.portal.call(full_discovery, api.ctl).items()
              if "SalonLamp" in str(payload.get("unique_id"))}
    assert before

    _ok(_name(api, device, "Reading lamp"))

    written = load_yaml_file(str(api.config))["output"]
    entry = next(e for e in written if e.get("name") == "Reading lamp")
    assert entry["id"] == "SalonLamp"
    assert [e for e in written if e.get("name") == "Salon Lamp"] == []

    # The real manager, given the entry as it is now in the file, announces the same entities by id.
    area_controller.OUTPUTS[:] = written
    after_ctl = api.nc.tc.portal.call(functools.partial(build, serial=SERIAL))
    after = {topic: payload for topic, payload in api.nc.tc.portal.call(full_discovery, after_ctl).items()
             if "SalonLamp" in str(payload.get("unique_id"))}
    assert after.keys() == before.keys()
    assert {p["unique_id"] for p in after.values()} == {p["unique_id"] for p in before.values()}
    assert any("Reading lamp" in str(p.get("name")) for p in after.values())
    # The device the client named is the one still there.
    assert _device("output", "SalonLamp") == device


def test_every_kind_of_device_takes_a_name(api):
    _ok(_name(api, _device("group", "grupa"), "Everything"))
    _ok(_name(api, _device("cover", "roleta"), "Window"))
    _ok(_name(api, _device("input", "btn"), "Doorbell"))
    _ok(_name(api, _device("input", "door"), "Front door"))

    written = load_yaml_file(str(api.config))
    assert written["output_group"][0]["name"] == "Everything"
    assert written["cover"][0]["name"] == "Window" and written["cover"][0]["facade_azimuth"] == 90
    assert written["event"][0] == {"id": "btn", "pin": "P8_7", "area": "salon", "name": "Doorbell"}
    # In the included file, which stays included.
    assert load_yaml_file(str(api.inputs)) == [{"id": "door", "pin": "P8_8", "area": "salon", "name": "Front door"}]
    assert "binary_sensor: !include inputs.yaml\n" in api.config.read_text(encoding="utf-8")


def test_the_name_it_has_already_writes_and_announces_nothing(api):
    stamps = areas._stamps(api)
    _ok(_name(api, _device("output", "out1"), "Lamp"))
    assert areas._stamps(api) == stamps
    api.backups.assert_not_awaited()
    api.told.assert_not_awaited()
    assert api.reloads == []


def test_nothing_changes_while_names_is_off(api):
    # Off by default, and still off with other permissions on.
    api.nc.keys.set_permissions(api.nc.key.id, {"names": False})
    _error(_name(api, _device("output", "out1"), "Reading lamp"), "not_permitted")
    api.nc.keys.set_permissions(api.nc.key.id, {"areas": True})
    _error(_name(api, _device("output", "out1"), "Reading lamp"), "not_permitted")
    assert api.config.read_text(encoding="utf-8") == CONFIG
    api.backups.assert_not_awaited()
    api.told.assert_not_awaited()
    assert api.reloads == [] and api.ctl.sent == []


@pytest.mark.parametrize(("device", "code"), [
    ("nothing_at_all", "unknown_device"),
    (SERIAL, "name_not_supported"),
    ("modbus", "name_not_supported"),
    ("climate", "name_not_supported"),
])
def test_what_has_no_name_of_its_own_is_refused_and_nothing_written(api, device, code):
    if device in api.profile:
        device = next(e.device["id"] for e in api.native.entities
                      if e.public["id"] == api.profile[device][2]["unique_id"])
    elif device == "modbus":
        device = next(e.device["id"] for e in api.native.entities if e.config["_boneio"]["source"] == "modbus")

    _error(_name(api, device, "Reading lamp"), code)

    assert api.config.read_text(encoding="utf-8") == CONFIG
    api.backups.assert_not_awaited()
    assert api.ctl.sent == [] and api.reloads == []


@pytest.mark.parametrize("name", [..., "", "   ", "a\nb", "a b", 5, ["Lamp"], None, "x" * 101])
def test_a_bad_name_is_invalid_args(api, name):
    _error(_name(api, _device("output", "out1"), name), "invalid_args")
    assert api.config.read_text(encoding="utf-8") == CONFIG
    api.backups.assert_not_awaited()


def test_a_name_of_the_longest_length_is_taken(api):
    _ok(_name(api, _device("output", "out1"), "x" * 100))
    assert _entry(api, "output", "out1")["name"] == "x" * 100


@pytest.mark.parametrize("message", [
    {"type": "rename", "device": f"{SERIAL}_output_out1", "name": "Lamp"},
    {"type": "rename", "id": 1.5, "device": f"{SERIAL}_output_out1", "name": "Lamp"},
    {"type": "rename", "id": 1, "device": 5, "name": "Lamp"},
    {"type": "rename", "id": 1, "name": "Lamp"},
])
def test_a_request_without_a_usable_id_or_device_closes_1003(api, message):
    with api.nc.tc.websocket_connect(WS, headers={"Authorization": f"Bearer {api.nc.secret}"}) as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_json(message)
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 1003
    api.backups.assert_not_awaited()


def test_a_key_over_its_rate_is_answered_rate_limited(api, monkeypatch):
    with api.nc.tc.websocket_connect(WS, headers={"Authorization": f"Bearer {api.nc.secret}"}) as ws:
        assert ws.receive_json()["type"] == "hello"
        monkeypatch.setattr(rate_limit.key_rate_limiter, "hit", lambda key_id: False)
        ws.send_json({"type": "rename", "id": 1, "device": _device("output", "out1"), "name": "Lamp"})
        _error(ws.receive_json(), "rate_limited")
    assert api.config.read_text(encoding="utf-8") == CONFIG


def test_a_failed_backup_writes_nothing(api):
    api.backups.return_value = False
    _error(_name(api, _device("output", "out1"), "Reading lamp"), "internal")
    assert api.config.read_text(encoding="utf-8") == CONFIG
    assert api.reloads == []


def test_a_reload_that_fails_is_internal_and_the_file_keeps_the_name(api, monkeypatch):
    async def failing(sections):
        return {"status": "error", "message": "no"}

    monkeypatch.setattr(api.mgr, "reload_config", failing)
    _error(_name(api, _device("output", "out1"), "Reading lamp"), "internal")
    assert _entry(api, "output", "out1")["name"] == "Reading lamp"
    api.told.assert_not_awaited()


def test_a_rename_beside_an_entry_that_cannot_work_is_done(api, monkeypatch):
    async def partly(sections):
        api.mgr.outputs.get_output("out1")._name = "Reading lamp"
        return {"status": "error", "failed_sections": [{"section": "output", "error": "output 'far': no"}]}

    monkeypatch.setattr(api.mgr, "reload_config", partly)
    _ok(_name(api, _device("output", "out1"), "Reading lamp"))
    api.told.assert_awaited_once_with(["output"])



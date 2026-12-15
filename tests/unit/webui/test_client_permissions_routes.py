"""A key's permissions where an agent reaches them (saves, identify, mute, reload, proposals), and the CAN table's guard.

A refusal changes nothing and leaves no restore point; permissions only narrow what a key's scope allows.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from boneio.core.auth.api_keys import ApiKey, KeyScope
from boneio.webui.app import _reauth_required
from boneio.webui.middleware.auth import REAUTH_WINDOW, AuthMiddleware, ReauthRequired, create_token, issue_token
from boneio.webui.routes import config_core
from boneio.webui.routes import config_files as _config_files  # noqa: F401 - registers the file routes
from boneio.webui.routes import learn

from .test_mcp import KITCHEN, LAMP, OUTPUTS, _call, _text, device  # noqa: F401

SECTION = "client_permissions"


def _perms(device, **fields):
    """Make the write keys this test makes have ``fields`` turned on or off, over the defaults."""
    device.perms = fields


def _key(device, scope):
    """A key of ``scope`` with the permissions ``_perms`` set; its secret."""
    key, secret = device.keys.create(f"agent-{scope}", "pawel", scope, 30)
    if getattr(device, "perms", None) and scope is KeyScope.WRITE:
        device.keys.set_permissions(key.id, device.perms)
    return secret


@pytest.fixture
def lamp(device):
    """A Kitchen area and an output in it, as stored and as the application holds them."""
    stored = {"areas": [KITCHEN], "output": [LAMP]}
    device.state.manager.config_helper.get_section.side_effect = stored.get
    device.config_file.write_text(yaml.safe_dump(stored), encoding="utf-8")
    config_core._config_cache["data"] = {"boneio": {"config_version": 7, "name": "test", "version": 1.1,
                                                   "device_type": "24x16A"}, **stored}
    return device


def _save(device, section, data):
    return _call(device, _key(device, KeyScope.WRITE), "boneio_save", section=section, data=data)


def _refused(device, reply, field):
    assert reply["result"]["isError"] is True and field in _text(reply), _text(reply)
    assert "Settings > Access > API keys > Permissions" in _text(reply)
    assert not (device.config_file.parent / "backups").exists()


def test_a_save_is_refused_without_config_and_nothing_is_changed(lamp):
    _perms(lamp, config=False)
    before = lamp.config_file.read_text(encoding="utf-8")

    _refused(lamp, _save(lamp, "output", [{**LAMP, "pin": 4}]), "config")

    assert lamp.config_file.read_text(encoding="utf-8") == before
    lamp.state.manager.reload_config.assert_not_awaited()


def test_config_off_beats_names_and_areas_on(lamp):
    _perms(lamp, config=False, names=True, areas=True)
    _refused(lamp, _save(lamp, "output", [{**LAMP, "name": "Lampa"}]), "config")


def test_a_rename_needs_names(lamp):
    _perms(lamp, names=False)
    _refused(lamp, _save(lamp, "output", [{**LAMP, "name": "Lampa"}]), "names")
    # Another field is configuration only.
    assert _save(lamp, "output", [{**LAMP, "pin": 4}])["result"]["isError"] is False


def test_a_rename_is_saved_when_names_is_on(lamp):
    reply = _save(lamp, "output", [{**LAMP, "name": "Lampa"}])
    assert reply["result"]["isError"] is False
    assert "Lampa" in lamp.config_file.read_text(encoding="utf-8")


def test_an_area_change_needs_areas(lamp):
    _perms(lamp, areas=False)
    _refused(lamp, _save(lamp, "output", [{**LAMP, "area": "garage"}]), "areas")
    _refused(lamp, _save(lamp, "areas", [KITCHEN, {"id": "hall", "name": "Hall"}]), "areas")
    assert _save(lamp, "output", [{**LAMP, "name": "Lampa"}])["result"]["isError"] is False


def test_removing_and_adding_in_one_save_needs_names_and_areas(lamp):
    swapped = [{**OUTPUTS[0], "boneio_output": "OUT_02", "name": "Other", "area": "kitchen"}]
    _perms(lamp, names=False)
    _refused(lamp, _save(lamp, "output", swapped), "names")
    _perms(lamp, areas=False)
    _refused(lamp, _save(lamp, "output", swapped), "areas")


def test_adding_an_entry_needs_config_only(lamp):
    _perms(lamp, names=False, areas=False)
    more = [LAMP, {"name": "OUT 02", "boneio_output": "OUT_02", "output_type": "switch", "area": "kitchen"}]
    assert _save(lamp, "output", more)["result"]["isError"] is False


def test_an_entry_without_an_id_in_the_file_pairs_with_the_one_the_agent_sends_back(lamp):
    # The file leaves the id out; the API serves it filled in, and the agent returns it so.
    bare = {"name": "Salon Lamp", "boneio_output": "OUT_01", "output_type": "switch"}
    config_core._config_cache["data"]["output"] = [bare]
    lamp.config_file.write_text(yaml.safe_dump({"areas": [KITCHEN], "output": [bare]}), encoding="utf-8")
    _perms(lamp, names=False, areas=False)
    served = {**bare, "id": "OUT_01", "pin": 4}
    assert _save(lamp, "output", [served])["result"]["isError"] is False


def test_a_name_only_output_echoed_back_by_an_agent_is_no_rename(lamp):
    # Served with an id the file does not have; with names off, returning it is not a rename.
    bare = {"name": "Salon Lampa", "output_type": "switch"}
    lamp.config_file.write_text(yaml.safe_dump({**yaml.safe_load(lamp.config_file.read_text(encoding="utf-8")),
                                                "output": [bare]}), encoding="utf-8")
    config_core._config_cache["data"]["output"] = config_core.api_shape({"output": [bare]})["output"]
    _perms(lamp, names=False, areas=False)
    served = config_core._config_cache["data"]["output"][0]
    assert served["id"] == "salon_lampa"
    reply = _save(lamp, "output", [{**served, "pin": 4}])
    assert reply["result"]["isError"] is False, _text(reply)
    assert "id:" not in lamp.config_file.read_text(encoding="utf-8").split("output:")[1]


def test_the_can_table_is_read_by_an_agent_and_saved_only_by_a_person(lamp):
    reply = _save(lamp, SECTION, {"boneio_black": {"names": True}})
    assert reply["result"]["isError"] is True
    assert "only by a person in the panel (Settings > Access)" in _text(reply)
    assert SECTION not in lamp.config_file.read_text(encoding="utf-8")
    got = _call(lamp, _key(lamp, KeyScope.READ), "boneio_get_config", section=SECTION)
    assert got["result"]["isError"] is False
    # Never configured, it still tells the agent what the other controller may not do; no column for keys.
    assert json.loads(_text(got)) == {"boneio_black": {"control": True, "names": False, "areas": False}}
    lamp.state.manager.config_helper.cached_section.return_value = {"boneio_black": {"control": False}}
    shown = json.loads(_text(_call(lamp, _key(lamp, KeyScope.READ), "boneio_get_config", section=SECTION)))
    assert shown["boneio_black"] == {"control": False, "names": False, "areas": False}


@pytest.mark.parametrize("scope", [KeyScope.PROPOSE, KeyScope.WRITE])
def test_the_can_table_is_not_proposed(lamp, scope):
    reply = _call(lamp, _key(lamp, scope), "boneio_propose", section=SECTION,
                  data={"boneio_black": {"names": True}}, rationale="x")
    assert reply["result"]["isError"] is True and "API access" in _text(reply)


def test_two_write_keys_with_different_permissions_behave_differently(lamp):
    wide_secret = _key(lamp, KeyScope.WRITE)
    narrow, narrow_secret = lamp.keys.create("narrow", "pawel", KeyScope.WRITE, 30)
    lamp.keys.set_permissions(narrow.id, {"names": False})
    rename = [{**LAMP, "name": "Lampa"}]

    refused = _call(lamp, narrow_secret, "boneio_save", section="output", data=rename)
    _refused(lamp, refused, "names")
    assert "'narrow'" in _text(refused)
    assert _call(lamp, wide_secret, "boneio_save", section="output", data=rename)["result"]["isError"] is False


def test_a_proposal_is_filed_although_config_is_off(lamp):
    _perms(lamp, config=False)
    reply = _call(lamp, _key(lamp, KeyScope.PROPOSE), "boneio_propose", section="output",
                  data=[{**LAMP, "name": "Lampa"}], rationale="x")
    assert reply["result"]["isError"] is False, _text(reply)


def test_a_discovered_device_is_saved_by_a_write_key_only_with_config(lamp, monkeypatch):
    _perms(lamp, config=False)
    lamp.state.manager.remote_devices.get_autodiscovered_device.side_effect = lambda i: None
    from boneio.webui.routes import remote_devices

    async def wled(request):
        return {"name": "Shelf", "segments": [{"id": 0}]}

    monkeypatch.setattr(remote_devices, "discover_wled", wled)
    reply = _call(lamp, _key(lamp, KeyScope.WRITE), "boneio_add_discovered_device", kind="wled", host="192.168.1.9")
    _refused(lamp, reply, "config")
    # A propose key files a proposal for a person: not blocked.
    filed = _call(lamp, _key(lamp, KeyScope.PROPOSE), "boneio_add_discovered_device", kind="wled", host="192.168.1.9")
    assert filed["result"]["isError"] is False, _text(filed)


# ---------------------------------------------------------- reload, identify, mute


def _as(scope_key=None):
    return SimpleNamespace(state=SimpleNamespace(api_key=scope_key))


async def test_reload_is_a_configuration_change(lamp):
    key = ApiKey("k", "agent", "pawel", KeyScope.WRITE, "", "", "")
    await config_core.reload_configuration(["output"], _as(key))
    lamp.state.manager.reload_config.assert_awaited_once()
    lamp.state.manager.reload_config.reset_mock()
    key.permissions = {"config": False}
    with pytest.raises(HTTPException) as refused:
        await config_core.reload_configuration(["output"], _as(key))
    assert refused.value.status_code == 403 and "config" in refused.value.detail
    lamp.state.manager.reload_config.assert_not_awaited()
    # The panel is not a key.
    await config_core.reload_configuration(["output"], _as())
    lamp.state.manager.reload_config.assert_awaited_once()


def _light():
    light = MagicMock(output_type="light", _interlock_groups=[], _momentary_turn_on=None,
                      _adjustable_duration_enabled=False, state="OFF", id="lamp",
                      async_turn_on=AsyncMock(return_value=True), async_turn_off=AsyncMock())
    light.name = "Lamp"
    return light


def test_identify_and_mute_are_control(lamp):
    lamp.state.manager.outputs.get_output.return_value = _light()
    lamp.state.manager.inputs.get_input.return_value = object()
    lamp.state.manager.inputs.muted_for.return_value = 0.0
    token = _key(lamp, KeyScope.WRITE)
    assert _call(lamp, token, "boneio_identify_output", output_id="lamp", seconds=1)["result"]["isError"] is False
    assert _call(lamp, token, "boneio_mute_input", input_id="door")["result"]["isError"] is False

    _perms(lamp, control=False)
    token = _key(lamp, KeyScope.WRITE)
    lamp.state.manager.outputs.get_output.return_value.reset_mock()
    _refused(lamp, _call(lamp, token, "boneio_identify_output", output_id="lamp"), "control")
    _refused(lamp, _call(lamp, token, "boneio_mute_input", input_id="door"), "control")
    lamp.state.manager.outputs.get_output.return_value.async_turn_on.assert_not_called()


# ---------------------------------------------------------------- the password


@pytest.fixture
def panel(device):
    """The save and file routes behind the real middleware, as a session reaches them."""
    app = FastAPI()
    app.include_router(config_core.router)
    app.add_middleware(AuthMiddleware)
    app.add_exception_handler(ReauthRequired, _reauth_required)
    return SimpleNamespace(http=TestClient(app), device=device)


def _tokens():
    from boneio.webui.middleware.auth import get_user_store

    fresh = issue_token(get_user_store().get_user("pawel"))
    old = int(time.time() - REAUTH_WINDOW.total_seconds() - 60)
    stale = create_token({"sub": "pawel", "role": "admin", "auth_time": old})
    return {"Authorization": f"Bearer {fresh}"}, {"Authorization": f"Bearer {stale}"}


NEW_TABLE = {"boneio_black": {"names": True}}


def test_a_stale_session_cannot_change_the_table(panel):
    fresh, stale = _tokens()
    refused = panel.http.put(f"/api/config/{SECTION}", json=NEW_TABLE, headers=stale)
    assert refused.status_code == 403 and refused.json()["code"] == "reauth_required"
    assert SECTION not in panel.device.config_file.read_text(encoding="utf-8")

    saved = panel.http.put(f"/api/config/{SECTION}", json=NEW_TABLE, headers=fresh)
    assert saved.status_code == 200, saved.text
    assert yaml.safe_load(panel.device.config_file.read_text(encoding="utf-8"))[SECTION] == NEW_TABLE


def test_a_stale_session_still_saves_the_other_sections(panel):
    _, stale = _tokens()
    assert panel.http.put("/api/config/output", json=OUTPUTS, headers=stale).status_code == 200


def _put_file(panel, text, headers, name="config.yaml"):
    return panel.http.put(f"/api/files/{name}", json={"content": text}, headers=headers)


def test_the_file_editor_wants_the_password_for_a_change_of_the_table(panel):
    fresh, stale = _tokens()
    path = panel.device.config_file
    before = path.read_text(encoding="utf-8")
    widened = before + "client_permissions:\n  boneio_black:\n    names: true\n"

    refused = _put_file(panel, widened, stale)
    assert refused.status_code == 403 and refused.json()["code"] == "reauth_required"
    assert path.read_text(encoding="utf-8") == before

    assert _put_file(panel, widened, fresh).status_code == 200
    assert path.read_text(encoding="utf-8") == widened
    # With it written, a stale session cannot take it out again, nor change a value.
    assert _put_file(panel, before, stale).status_code == 403
    assert _put_file(panel, widened.replace("true", "false"), stale).status_code == 403
    # Nor does saving the same text, or another section, ask.
    assert _put_file(panel, widened, stale).status_code == 200
    assert _put_file(panel, widened + "logger:\n  default: info\n", stale).status_code == 200


def test_the_file_the_table_is_included_from_is_guarded_too(panel):
    fresh, stale = _tokens()
    folder = panel.device.config_file.parent
    (folder / "perms.yaml").write_text("boneio_black:\n  names: true\n", encoding="utf-8")
    panel.device.config_file.write_text("output: []\nclient_permissions: !include perms.yaml\n", encoding="utf-8")

    assert _put_file(panel, "boneio_black:\n  names: false\n", stale, "perms.yaml").status_code == 403
    assert (folder / "perms.yaml").read_text(encoding="utf-8") == "boneio_black:\n  names: true\n"
    assert _put_file(panel, "boneio_black:\n  names: false\n", fresh, "perms.yaml").status_code == 200
    # An unrelated included file is not guarded.
    (folder / "other.yaml").write_text("a: 1\n", encoding="utf-8")
    assert _put_file(panel, "a: 2\n", stale, "other.yaml").status_code == 200


def test_the_routes_ask_for_nothing_where_the_device_has_no_accounts(panel):
    from boneio.webui.middleware.auth import set_user_store

    set_user_store(None)
    from boneio.webui.middleware.auth import set_allow_anonymous

    set_allow_anonymous(True)
    try:
        assert panel.http.put(f"/api/config/{SECTION}", json=NEW_TABLE).status_code == 200
    finally:
        set_allow_anonymous(False)


def test_a_name_only_output_echoed_back_keeps_its_entity_id(panel):
    from boneio.core.native_api.areas import entry_id

    fresh, _ = _tokens()
    bare = {"name": "Salon Lampa", "output_type": "switch"}
    panel.device.config_file.write_text(yaml.safe_dump({"output": [bare]}), encoding="utf-8")
    # The cache holds the served shape, with the made-up id, as at run time.
    config_core._config_cache["data"] = config_core.api_shape(
        {"boneio": {"config_version": 7, "name": "test", "version": 1.1, "device_type": "24x16A"}, "output": [bare]}
    )
    served = config_core._config_cache["data"]["output"][0]
    assert served["id"] == "salon_lampa"  # what the panel shows

    saved = panel.http.put("/api/config/output", json=[{**served, "pin": 4}], headers=fresh)

    assert saved.status_code == 200, saved.text
    written = yaml.safe_load(panel.device.config_file.read_text(encoding="utf-8"))["output"][0]
    assert entry_id("output", written) == entry_id("output", bare)
    assert "id" not in written


def test_a_file_included_deeper_under_the_table_is_guarded_too(panel):
    fresh, stale = _tokens()
    folder = panel.device.config_file.parent
    (folder / "ha.yaml").write_text("names: true\n", encoding="utf-8")
    (folder / "chain.yaml").write_text("names: false\n", encoding="utf-8")
    (folder / "perms.yaml").write_text("mcp:\n  names: true\nhome_assistant: !include chain.yaml\n", encoding="utf-8")
    panel.device.config_file.write_text(
        "output: []\nclient_permissions:\n  boneio_black: !include ha.yaml\n  mcp: !include perms.yaml\n",
        encoding="utf-8",
    )

    assert _put_file(panel, "names: false\n", stale, "ha.yaml").status_code == 403  # nested mapping value
    assert _put_file(panel, "names: true\n", stale, "chain.yaml").status_code == 403  # chained include
    assert _put_file(panel, "names: true\n", fresh, "chain.yaml").status_code == 200


def test_turning_the_mcp_server_on_wants_the_password_in_the_form_and_the_file_editor(panel):
    fresh, stale = _tokens()
    refused = panel.http.put("/api/config/mcp", json={"enabled": True}, headers=stale)
    assert refused.status_code == 403 and refused.json()["code"] == "reauth_required"
    assert panel.http.put("/api/config/mcp", json={"enabled": True}, headers=fresh).status_code == 200

    path = panel.device.config_file
    before = path.read_text(encoding="utf-8")
    off = before.replace("enabled: true", "enabled: false")
    assert off != before
    assert _put_file(panel, off, stale).status_code == 403
    assert _put_file(panel, off, fresh).status_code == 200


@pytest.mark.parametrize("scope", [KeyScope.PROPOSE, KeyScope.WRITE])
def test_turning_the_mcp_server_on_is_not_proposed(lamp, scope):
    reply = _call(lamp, _key(lamp, scope), "boneio_propose", section="mcp", data={"enabled": True}, rationale="x")
    assert reply["result"]["isError"] is True and "API access" in _text(reply)

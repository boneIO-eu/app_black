"""The key file: what an editor may not open, and what a damaged or newer file grants."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from boneio.core.auth.api_keys import ApiKey, ApiKeyStore, KeyScope
from boneio.webui.recovery.app import PROTECTED_FILENAMES as RECOVERY_PROTECTED
from boneio.webui.routes import config_core, config_files
from boneio.webui.routes.config_files import _PROTECTED_FILENAMES


def test_no_editor_opens_the_key_file():
    assert "api_keys.json" in _PROTECTED_FILENAMES
    assert "api_keys.json" in RECOVERY_PROTECTED


@pytest.mark.parametrize("method", ["get", "put"])
def test_the_editor_does_not_open_the_file_of_paired_controllers(tmp_path, monkeypatch, method):
    (tmp_path / "config.yaml").write_text("boneio: {}\n", encoding="utf-8")
    store = tmp_path / "controllers.json"
    store.write_text('{"secret": "klucz-pary"}', encoding="utf-8")
    state = SimpleNamespace(yaml_config_file=str(tmp_path / "config.yaml"))
    monkeypatch.setattr(config_files, "_get_app_state", lambda: state)
    app = FastAPI()
    app.include_router(config_core.router)
    client = TestClient(app)

    assert client.get("/api/files/config.yaml").status_code == 200
    body = {"json": {"content": "{}"}} if method == "put" else {}
    reply = client.request(method, "/api/files/controllers.json", **body)

    assert (reply.status_code, reply.json()) == (403, {"detail": "Protected file"})
    assert store.read_text(encoding="utf-8") == '{"secret": "klucz-pary"}'


def _key(permissions):
    return ApiKey(id="k", name="HA", owner="admin", scope=KeyScope("integration"), digest="d",
                  created_at=0.0, expires_at=0.0, permissions=permissions)


def test_permissions_that_are_no_mapping_grant_nothing():
    assert not any(_key("yes").effective_permissions().values())
    assert not any(_key([]).effective_permissions().values())


def test_no_permissions_on_file_are_the_scope_defaults():
    assert _key(None).effective_permissions()["control"] is True
    assert _key(None).effective_permissions()["names"] is False


def test_a_field_a_newer_version_wrote_is_kept_and_does_not_void_the_keys(tmp_path):
    path = tmp_path / "api_keys.json"
    entry = {"id": "k", "name": "HA", "owner": "admin", "scope": "integration", "digest": "d",
             "created_at": 0.0, "expires_at": 0.0, "future": {"x": 1}}
    path.write_text(json.dumps({"version": 1, "keys": [entry]}), encoding="utf-8")
    store = ApiKeyStore(path, users=None)
    store._ensure_loaded()
    assert "k" in store._keys
    store._save()
    assert json.loads(path.read_text(encoding="utf-8"))["keys"][0]["future"] == {"x": 1}

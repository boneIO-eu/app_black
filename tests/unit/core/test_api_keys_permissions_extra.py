"""The key file: what an editor may not open, and what a damaged or newer file grants."""

from __future__ import annotations

import json

from boneio.core.auth.api_keys import ApiKey, ApiKeyStore, KeyScope
from boneio.webui.recovery.app import PROTECTED_FILENAMES as RECOVERY_PROTECTED
from boneio.webui.routes.config_files import _PROTECTED_FILENAMES


def test_no_editor_opens_the_key_file():
    assert "api_keys.json" in _PROTECTED_FILENAMES
    assert "api_keys.json" in RECOVERY_PROTECTED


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

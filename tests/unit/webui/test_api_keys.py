"""API keys: what an agent or a script gets instead of a login.

A key acts within its scope only, stops working the moment it expires, is
revoked or its owner is no longer an administrator, and never sees what an
agent should not pass on to its model's vendor.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
import threading
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from boneio.core.auth import api_keys as api_keys_module
from boneio.core.auth.api_keys import KEY_PREFIX, ApiKeyError, ApiKeyStore, KeyScope
from boneio.core.auth.models import Role
from boneio.core.auth.store import USERS_FILENAME, UserStore
from boneio.webui.middleware import policy
from boneio.webui.middleware.auth import (
    AuthMiddleware,
    set_allow_anonymous,
    set_auth_config,
    set_jwt_secret,
    set_key_store,
    set_user_store,
)

from .route_paths import all_routes

SECRET = "test-secret-for-api-key-tests-32-bytes-long"


@pytest.fixture
def users(tmp_path):
    store = UserStore(tmp_path / USERS_FILENAME)
    store.load()
    store.add_user("pawel", "dobre-haslo", Role.ADMIN)
    store.add_user("gosc", "dobre-haslo", Role.VIEWER)
    return store


@pytest.fixture
def keys(users):
    return ApiKeyStore.beside(users)


def _finish_key_writes():
    """Wait for the writes a use of a key left to its threads."""
    for thread in threading.enumerate():
        if thread.name.startswith("api-key-"):
            thread.join()


# ------------------------------------------------------------------- store


class TestStore:
    def test_a_key_is_shown_once_and_only_its_digest_is_stored(self, keys):
        key, secret = keys.create("Claude", "pawel", KeyScope.READ, 30)
        assert secret.startswith(KEY_PREFIX) and len(secret) > 40
        text = keys._path.read_text(encoding="utf-8")
        assert secret not in text and key.digest in text
        assert "digest" not in key.public()
        assert stat.S_IMODE(os.stat(keys._path).st_mode) == 0o600

    def test_the_secret_authenticates_and_nothing_else_does(self, keys):
        key, secret = keys.create("Claude", "pawel", KeyScope.WRITE, 7)
        assert keys.authenticate(secret).id == key.id
        assert keys.authenticate(secret[:-1] + ("A" if secret[-1] != "A" else "B")) is None
        assert keys.authenticate("not-a-key") is None

    def test_an_expired_key_is_refused(self, keys, monkeypatch):
        _, secret = keys.create("Claude", "pawel", KeyScope.READ, 7)
        later = api_keys_module._now() + timedelta(days=8)
        monkeypatch.setattr(api_keys_module, "_now", lambda: later)
        assert keys.authenticate(secret) is None

    def test_a_revoked_key_is_refused_at_once(self, keys):
        key, secret = keys.create("Claude", "pawel", KeyScope.READ, 30)
        keys.revoke(key.id)
        assert keys.authenticate(secret) is None

    def test_a_key_stops_when_its_owner_is_no_longer_an_admin(self, keys, users):
        _, secret = keys.create("Claude", "pawel", KeyScope.READ, 30)
        users.add_user("druga", "dobre-haslo", Role.ADMIN)
        users.set_role("pawel", Role.VIEWER)
        assert keys.authenticate(secret) is None

    def test_a_key_is_made_with_the_defaults_of_its_scope_and_they_are_stored(self, keys):
        wide, _ = keys.create("HA", "pawel", KeyScope.INTEGRATION, 30)
        agent, _ = keys.create("Agent", "pawel", KeyScope.WRITE, 30)
        reader, _ = keys.create("Reader", "pawel", KeyScope.READ, 30)
        assert wide.public()["permissions"] == {
            "control": True, "alarm": True, "system": True, "areas": True, "area_names": True, "names": True}
        assert agent.public()["permissions"] == {"control": True, "areas": True, "names": True}
        assert reader.public()["permissions"] == {}
        stored = json.loads(keys._path.read_text(encoding="utf-8"))["keys"]
        assert {k["id"]: k["permissions"] for k in stored}[agent.id] == agent.public()["permissions"]

    def test_permissions_chosen_with_the_key_are_stored_and_the_rest_keep_the_default(self, keys):
        agent, _ = keys.create("Agent", "pawel", KeyScope.WRITE, 30, {"names": False})
        assert agent.effective_permissions() == {"control": True, "areas": True, "names": False}
        assert json.loads(keys._path.read_text(encoding="utf-8"))["keys"][0]["permissions"]["names"] is False

    @pytest.mark.parametrize(("scope", "permissions"), [
        (KeyScope.WRITE, {"config": True}), (KeyScope.WRITE, {"names": 0}), (KeyScope.READ, {"control": True}),
    ])
    def test_a_key_is_not_made_with_a_permission_its_scope_has_not(self, keys, scope, permissions):
        with pytest.raises(ApiKeyError):
            keys.create("K", "pawel", scope, 30, permissions)
        assert keys.list_keys() == []

    def test_a_write_key_kept_from_saving_before_now_only_proposes(self, keys, users, caplog):
        key, secret = keys.create("Agent", "pawel", KeyScope.WRITE, 30)
        raw = json.loads(keys._path.read_text(encoding="utf-8"))
        raw["keys"][0]["permissions"] = {"control": True, "config": False, "areas": True, "names": True}
        keys._path.write_text(json.dumps(raw), encoding="utf-8")
        again = ApiKeyStore.beside(users)
        assert again.authenticate(secret).scope is KeyScope.PROPOSE
        assert again.authenticate(secret).effective_permissions() == {}
        assert json.loads(keys._path.read_text(encoding="utf-8"))["keys"][0]["scope"] == "propose"
        assert "now only proposes" in caplog.text
        _finish_key_writes()
        # One that was allowed to save keeps its scope.
        raw["keys"][0].update(scope="write", permissions={"control": True, "config": True, "areas": True, "names": True})
        keys._path.write_text(json.dumps(raw), encoding="utf-8")
        assert ApiKeyStore.beside(users).authenticate(secret).scope is KeyScope.WRITE

    def test_recording_a_use_keeps_a_change_made_to_the_file_since(self, keys):
        key, secret = keys.create("Claude", "pawel", KeyScope.READ, 30)
        assert keys.authenticate(secret) is not None
        _finish_key_writes()
        changed = json.dumps({"version": 1, "keys": []})
        keys._path.write_text(changed, encoding="utf-8")
        keys._save_use(key.id)
        assert keys._path.read_text(encoding="utf-8") == changed
        assert keys.authenticate(secret) is None

    def test_a_key_file_without_the_field_reads_as_the_defaults(self, keys):
        key, secret = keys.create("Old", "pawel", KeyScope.INTEGRATION, 30)
        raw = json.loads(keys._path.read_text(encoding="utf-8"))
        del raw["keys"][0]["permissions"]
        keys._path.write_text(json.dumps(raw), encoding="utf-8")
        assert keys.authenticate(secret).effective_permissions()["control"] is True
        assert keys.authenticate(secret).effective_permissions()["names"] is False

    def test_a_permission_set_survives_a_restart_and_a_rotation(self, keys, users):
        key, _ = keys.create("Agent", "pawel", KeyScope.WRITE, 30)
        keys.set_permissions(key.id, {"names": False, "control": False})
        again = ApiKeyStore.beside(users)
        assert again.list_keys()[0].effective_permissions() == {"control": False, "areas": True, "names": False}
        successor, _ = again.rotate(key.id)
        assert successor.effective_permissions() == again.list_keys()[0].effective_permissions()
        # A change made while the successor waits reaches it too, and the other way round.
        again.set_permissions(key.id, {"names": True})
        assert again._keys[successor.id].effective_permissions()["names"] is True
        again.set_permissions(successor.id, {"names": False})
        assert again._keys[key.id].effective_permissions()["names"] is False

    @pytest.mark.parametrize(("scope", "changes"), [
        (KeyScope.READ, {"control": True}), (KeyScope.PROPOSE, {}), (KeyScope.WRITE, {"area_names": True}),
        (KeyScope.CONTROLLER, {"alarm": True}), (KeyScope.CONTROLLER, {"names": True}),
        (KeyScope.INTEGRATION, {"config": True}), (KeyScope.WRITE, {"names": "no"}), (KeyScope.WRITE, {"config": False}),
    ])
    def test_a_permission_outside_the_scope_or_not_a_boolean_is_refused(self, keys, scope, changes):
        # "config" is no permission of any scope: a write key saves by its scope.
        key, _ = keys.create("K", "pawel", scope, 30)
        before = key.effective_permissions()
        with pytest.raises(ApiKeyError):
            keys.set_permissions(key.id, changes)
        assert key.effective_permissions() == before

    def test_a_key_made_elsewhere_is_seen_without_a_restart(self, keys, users):
        _, secret = ApiKeyStore.beside(users).create("CLI", "pawel", KeyScope.READ, 30)
        assert keys.authenticate(secret) is not None

    @pytest.mark.parametrize(
        ("name", "owner", "days"),
        [("", "pawel", 30), ("x" * 65, "pawel", 30), ("ok", "pawel", 10), ("ok", "gosc", 30),
         ("ok", "nobody", 30)],
    )
    def test_what_cannot_be_made(self, keys, name, owner, days):
        with pytest.raises(ApiKeyError):
            keys.create(name, owner, KeyScope.READ, days)

    def test_a_key_of_every_kind_reads_back_as_written(self, keys, users):
        made = {scope: keys.create(f"key-{scope}", "pawel", scope, 365) for scope in KeyScope}
        again = ApiKeyStore.beside(users)
        for scope, (key, secret) in made.items():
            found = again.authenticate(secret)
            assert (found.id, found.scope) == (key.id, scope)

    def test_an_unknown_kind_on_file_is_skipped_and_kept(self, keys, users, caplog):
        """A newer version's kind must not void this version's keys, nor be lost by them."""
        _, secret = keys.create("Agent", "pawel", KeyScope.READ, 30)
        raw = json.loads(keys._path.read_text(encoding="utf-8"))
        foreign = {**raw["keys"][0], "id": "f0f0f0f0", "name": "Later", "scope": "later_kind"}
        raw["keys"].append(foreign)
        keys._path.write_text(json.dumps(raw, indent=2), encoding="utf-8")

        again = ApiKeyStore.beside(users)
        with caplog.at_level(logging.WARNING, logger=api_keys_module.__name__):
            assert [k.scope for k in again.list_keys()] == [KeyScope.READ]
        assert sum("f0f0f0f0" in r.getMessage() for r in caplog.records) == 1
        assert again.authenticate(secret) is not None

        again.create("Home Assistant", "pawel", KeyScope.INTEGRATION, 365)
        kept = json.loads(keys._path.read_text(encoding="utf-8"))["keys"]
        assert foreign in kept
        assert sorted(e["scope"] for e in kept) == ["integration", "later_kind", "read"]

    def test_a_renewed_key_keeps_name_owner_and_kind_and_its_lifetime(self, keys):
        for days in api_keys_module.LIFETIMES_DAYS:
            old, _ = keys.create(f"HA {days}", "pawel", KeyScope.INTEGRATION, days)
            new, secret = keys.rotate(old.id)
            assert (new.name, new.owner, new.scope) == (old.name, old.owner, old.scope)
            assert new.id != old.id and secret.startswith(KEY_PREFIX)
            lifetime = api_keys_module.datetime.fromisoformat(new.expires_at) - api_keys_module.datetime.fromisoformat(
                new.created_at)
            assert lifetime == timedelta(days=days)

    def test_rotation_keeps_the_controller_scope(self, keys):
        old, _ = keys.create("Garage", "pawel", KeyScope.CONTROLLER, 365)
        assert old.effective_permissions() == {"control": True}
        keys.set_permissions(old.id, {"control": False})
        new, secret = keys.rotate(old.id)
        assert new.scope is KeyScope.CONTROLLER and new.effective_permissions() == {"control": False}
        assert keys.authenticate(secret).scope is KeyScope.CONTROLLER

    def test_a_lifetime_not_offered_is_renewed_as_the_nearest_one(self, keys):
        old, _ = keys.create("HA", "pawel", KeyScope.INTEGRATION, 365)
        old.created_at = (api_keys_module.datetime.fromisoformat(old.expires_at) - timedelta(days=100)).isoformat()
        new, _ = keys.rotate(old.id)
        assert new.expires_at == (api_keys_module.datetime.fromisoformat(new.created_at)
                                  + timedelta(days=90)).isoformat(timespec="seconds")

    def test_an_unknown_key_cannot_be_renewed(self, keys):
        old, _ = keys.create("HA", "pawel", KeyScope.INTEGRATION, 365)
        keys.revoke(old.id)
        for key_id in (old.id, "nope"):
            with pytest.raises(KeyError):
                keys.rotate(key_id)

    def _join(self):
        for thread in [t for t in threading.enumerate() if t.name.startswith("api-key-")]:
            thread.join()

    def test_the_old_key_works_until_the_new_one_is_first_used(self, keys):
        old, old_secret = keys.create("HA", "pawel", KeyScope.INTEGRATION, 365)
        new, new_secret = keys.rotate(old.id)
        for _ in range(3):
            assert keys.authenticate(old_secret).id == old.id
        assert keys.authenticate(new_secret).id == new.id
        assert keys.authenticate(old_secret) is None
        self._join()
        assert [k["id"] for k in json.loads(keys._path.read_text(encoding="utf-8"))["keys"]] == [new.id]
        assert keys.authenticate(new_secret).id == new.id

    def test_renewing_twice_before_use_leaves_one_successor(self, keys):
        old, old_secret = keys.create("HA", "pawel", KeyScope.INTEGRATION, 365)
        first, first_secret = keys.rotate(old.id)
        second, second_secret = keys.rotate(old.id)
        assert keys.authenticate(first_secret) is None
        assert {k.id for k in keys.list_keys()} == {old.id, second.id}
        assert keys.authenticate(old_secret) is not None
        assert keys.authenticate(second_secret) is not None
        assert keys.authenticate(old_secret) is None

    @pytest.mark.parametrize("half", ["old", "new"])
    def test_revoking_either_half_of_a_renewal_revokes_both(self, keys, half):
        other, other_secret = keys.create("Agent", "pawel", KeyScope.READ, 30)
        old, old_secret = keys.create("HA", "pawel", KeyScope.INTEGRATION, 365)
        new, new_secret = keys.rotate(old.id)
        keys.revoke(old.id if half == "old" else new.id)
        assert keys.authenticate(old_secret) is None
        assert keys.authenticate(new_secret) is None
        assert keys.authenticate(other_secret) is not None
        assert [k.id for k in ApiKeyStore.beside(keys._users).list_keys()] == [other.id]

    def test_the_successor_names_the_key_it_renews_until_first_used(self, keys):
        old, _ = keys.create("HA", "pawel", KeyScope.INTEGRATION, 365)
        new, new_secret = keys.rotate(old.id)

        def on_file() -> dict[str, str]:
            return {k["id"]: k["renews"] for k in json.loads(keys._path.read_text(encoding="utf-8"))["keys"]}

        assert on_file() == {old.id: "", new.id: old.id}
        assert "renews" not in new.public()
        keys.authenticate(new_secret)
        self._join()
        assert on_file() == {new.id: ""}

    def test_after_a_restart_the_first_use_of_the_successor_retires_the_old_key(self, keys, users):
        old, old_secret = keys.create("HA", "pawel", KeyScope.INTEGRATION, 365)
        _, new_secret = keys.rotate(old.id)
        again = ApiKeyStore.beside(users)
        assert again.authenticate(old_secret) is not None
        assert again.authenticate(new_secret) is not None
        assert again.authenticate(old_secret) is None
        self._join()
        assert ApiKeyStore.beside(users).authenticate(old_secret) is None

    @pytest.mark.parametrize("half", ["old", "new"])
    def test_after_a_restart_revoking_either_half_revokes_both(self, keys, users, half):
        old, old_secret = keys.create("HA", "pawel", KeyScope.INTEGRATION, 365)
        new, new_secret = keys.rotate(old.id)
        again = ApiKeyStore.beside(users)
        again.revoke(old.id if half == "old" else new.id)
        assert again.authenticate(old_secret) is None
        assert again.authenticate(new_secret) is None
        assert ApiKeyStore.beside(users).list_keys() == []

    def test_renewals_across_restarts_leave_one_unused_successor(self, keys, users):
        old, old_secret = keys.create("HA", "pawel", KeyScope.INTEGRATION, 365)
        store, secrets_made = keys, []
        for _ in range(3):
            secrets_made.append(store.rotate(old.id)[1])
            store = ApiKeyStore.beside(users)
        assert len(store.list_keys()) == 2
        assert [store.authenticate(s) is not None for s in secrets_made] == [False, False, True]
        assert store.authenticate(old_secret) is None

    def test_a_pending_renewal_survives_a_reread_of_the_file(self, keys, users):
        old, old_secret = keys.create("HA", "pawel", KeyScope.INTEGRATION, 365)
        _, new_secret = keys.rotate(old.id)
        ApiKeyStore.beside(users).create("CLI", "pawel", KeyScope.READ, 30)   # another writer
        assert keys.authenticate(old_secret) is not None
        assert keys.authenticate(new_secret) is not None
        assert keys.authenticate(old_secret) is None
        self._join()
        assert ApiKeyStore.beside(users).authenticate(old_secret) is None

    def test_renewing_while_keys_are_checked_on_another_thread(self, keys):
        """The store's lock is re-entrant and nothing waits on it while writing elsewhere."""
        old, old_secret = keys.create("HA", "pawel", KeyScope.INTEGRATION, 365)
        done = threading.Event()

        def check():
            while not done.is_set():
                keys.authenticate(old_secret)

        checker = threading.Thread(target=check)
        checker.start()
        try:
            for _ in range(20):
                keys.rotate(old.id)
        finally:
            done.set()
            checker.join(5)
        assert not checker.is_alive()
        assert len(keys.list_keys()) == 2

    def test_last_use_is_written_at_most_hourly(self, keys, monkeypatch):
        _, secret = keys.create("Claude", "pawel", KeyScope.READ, 30)
        saves = []
        monkeypatch.setattr(keys, "_save", lambda: saves.append(1))
        for _ in range(5):
            assert keys.authenticate(secret) is not None
        for thread in [t for t in threading.enumerate() if t.name == "api-key-last-used"]:
            thread.join()
        assert len(saves) == 1


# ------------------------------------------------------------------ policy


@pytest.mark.parametrize(
    ("scope", "method", "path", "allowed"),
    [
        (KeyScope.READ, "GET", "/api/config", True),
        (KeyScope.READ, "GET", "/api/entities", True),
        (KeyScope.READ, "POST", "/api/config/event/validate", False),
        (KeyScope.READ, "PUT", "/api/config/event", False),
        (KeyScope.PROPOSE, "POST", "/api/config/event/validate", True),
        (KeyScope.PROPOSE, "PUT", "/api/config/event", False),
        (KeyScope.WRITE, "PUT", "/api/config/event", True),
        (KeyScope.WRITE, "POST", "/api/config/reload", True),
        # Restart-only and secret-holding sections are the owner's to change.
        (KeyScope.WRITE, "PUT", "/api/config/web", False),
        (KeyScope.WRITE, "PUT", "/api/config/mqtt", False),
        (KeyScope.WRITE, "PUT", "/api/config/remote_devices", False),
        (KeyScope.WRITE, "PUT", "/api/config/template", False),
        (KeyScope.WRITE, "PUT", "/api/config/boneio", False),
        (KeyScope.WRITE, "PUT", "/api/config/native_api", False),
        (KeyScope.WRITE, "POST", "/api/config/web/validate", True),
        # Single entries: saved by a write key, in the sections it may save.
        (KeyScope.READ, "POST", "/api/config/event/entries", False),
        (KeyScope.PROPOSE, "POST", "/api/config/event/entries", False),
        (KeyScope.WRITE, "POST", "/api/config/event/entries", True),
        # Thermostats, gates and irrigation in it; the route keeps the alarms out.
        (KeyScope.WRITE, "POST", "/api/config/template/entries", True),
        (KeyScope.PROPOSE, "POST", "/api/config/template/entries", False),
        *[(KeyScope.WRITE, "POST", f"/api/config/{section}/entries", False)
          for section in ("remote_devices", "mqtt", "web", "boneio", "modbus", "mcp", "client_permissions",
                          "usage_history")],
        # Nothing outside the scopes, whatever the owner may do.
        (KeyScope.WRITE, "GET", "/api/accounts", False),
        (KeyScope.WRITE, "GET", "/api/config/download", False),
        (KeyScope.WRITE, "POST", "/api/api-keys", False),
        (KeyScope.WRITE, "PUT", "/api/config/quick-action", False),
        (KeyScope.WRITE, "POST", "/api/outputs/out_01/toggle", False),
        (KeyScope.WRITE, "POST", "/api/outputs/out_01/melody", False),
        # An integration key is for the controller's own API and nothing else.
        (KeyScope.INTEGRATION, "GET", "/api/config", False),
        (KeyScope.INTEGRATION, "POST", "/api/mcp", False),
        (KeyScope.INTEGRATION, "GET", "/api/learn/outputs", False),
        (KeyScope.INTEGRATION, "GET", "/api/entities", False),
        (KeyScope.INTEGRATION, "POST", "/api/outputs/out_01/toggle", False),
    ],
)
def test_a_scope_reaches_its_routes_and_no_others(scope, method, path, allowed):
    assert policy.key_allows(scope, method, path) is allowed


def test_a_controller_key_opens_the_socket():
    assert policy.key_opens_native_api(KeyScope.CONTROLLER)


def test_only_an_integration_or_a_controller_key_opens_the_socket():
    assert {s for s in KeyScope if policy.key_opens_native_api(s)} == {KeyScope.INTEGRATION, KeyScope.CONTROLLER}


@pytest.fixture
def app_routes(tmp_path):
    from boneio.webui.app import init_app

    config = tmp_path / "config.yaml"
    config.write_text("web:\n  port: 8090\n", encoding="utf-8")
    app = init_app(manager=MagicMock(), yaml_config_file=str(config), config_helper=MagicMock(),
                   auth_config={}, jwt_secret=SECRET)
    yield [(m, re.sub(r"\{[^}]+\}", "x", p)) for m, p in all_routes(app)]
    set_user_store(None)
    set_key_store(None)
    set_auth_config({})
    set_allow_anonymous(False)


def test_every_key_route_exists_and_none_asks_for_a_password(app_routes):
    """A typo would guard nothing; a key has no password to confirm."""
    for scope, routes in policy._KEY_ROUTES.items():
        for method, pattern in routes:
            served = [p for m, p in app_routes if m == method and pattern.match(p)]
            assert served, f"{scope}: {method} {pattern.pattern} matches no route"
            for path in served:
                assert not policy.requires_recent_auth(method, path), (method, path)


def test_an_integration_key_reaches_no_http_route(app_routes):
    for method, path in app_routes:
        assert not policy.key_allows(KeyScope.INTEGRATION, method, path), (method, path)
    assert not set(policy._KEY_ROUTES[KeyScope.INTEGRATION]) & set(policy._KEY_READ)  # no /api/mcp


def test_a_controller_key_reaches_no_http_route(app_routes):
    for method, path in app_routes:
        assert not policy.key_allows(KeyScope.CONTROLLER, method, path), (method, path)
    assert policy._KEY_ROUTES[KeyScope.CONTROLLER] == ()


# -------------------------------------------------------------- middleware


@pytest.fixture
def client(users, keys):
    set_jwt_secret(SECRET)
    set_auth_config({})
    set_allow_anonymous(False)
    set_user_store(users)
    set_key_store(keys)
    app = FastAPI()

    @app.get("/api/config")
    async def read(request: Request):
        return {"user": request.state.user, "role": str(request.state.role)}

    @app.put("/api/config/{section}")
    async def write(section: str):
        return {"saved": section}

    @app.get("/api/accounts")
    async def accounts():
        return {"accounts": []}

    app.add_middleware(AuthMiddleware)
    yield TestClient(app)
    set_user_store(None)
    set_key_store(None)


def _bearer(secret):
    return {"Authorization": f"Bearer {secret}"}


def test_a_key_reads_as_itself_and_never_as_an_admin(client, keys):
    _, secret = keys.create("Claude", "pawel", KeyScope.READ, 30)
    response = client.get("/api/config", headers=_bearer(secret))
    assert response.status_code == 200
    assert response.json() == {"user": "key:Claude (pawel)", "role": "viewer"}


@pytest.mark.parametrize("scope", [KeyScope.READ, KeyScope.PROPOSE, KeyScope.WRITE])
def test_with_the_mcp_server_off_a_key_reaches_nothing(client, keys, monkeypatch, scope):
    from boneio.webui.routes import mcp

    monkeypatch.setattr(mcp, "mcp_enabled", lambda helper: False)
    _, secret = keys.create("Claude", "pawel", scope, 30)
    response = client.get("/api/config", headers=_bearer(secret))
    assert response.status_code == 403
    assert response.json()["code"] == "mcp_disabled"
    if scope is KeyScope.WRITE:
        assert client.put("/api/config/output", headers=_bearer(secret), json=[]).status_code == 403


def test_a_key_does_not_wait_for_the_thread_pool(client, keys, monkeypatch):
    """On one core the default executor can be busy with sudo helpers for tens of seconds."""
    import asyncio

    def busy(*args, **kwargs):
        raise AssertionError("authenticating a key must not need the default executor")

    monkeypatch.setattr(asyncio, "to_thread", busy)
    _, secret = keys.create("Claude", "pawel", KeyScope.READ, 30)
    assert client.get("/api/config", headers=_bearer(secret)).status_code == 200


def test_a_key_in_a_loop_is_slowed_down_and_others_are_not(client, keys):
    from boneio.webui.rate_limit import KEY_MAX_REQUESTS

    _, looping = keys.create("Loop", "pawel", KeyScope.READ, 30)
    _, other = keys.create("Other", "pawel", KeyScope.READ, 30)
    for _ in range(KEY_MAX_REQUESTS):
        assert client.get("/api/config", headers=_bearer(looping)).status_code == 200
    refused = client.get("/api/config", headers=_bearer(looping))
    assert refused.status_code == 429 and int(refused.headers["Retry-After"]) >= 1
    assert client.get("/api/config", headers=_bearer(other)).status_code == 200


def test_a_key_from_a_new_address_is_reported_to_its_owner(client, keys, monkeypatch):
    from boneio.webui import security_events

    events = []
    monkeypatch.setattr(security_events, "emit", lambda kind, **kw: events.append((kind, kw)))
    key, secret = keys.create("Claude", "pawel", KeyScope.READ, 30)
    laptop = TestClient(client.app, client=("192.168.1.20", 5000))
    other = TestClient(client.app, client=("10.0.0.7", 5000))
    laptop.get("/api/config", headers={**_bearer(secret), "User-Agent": "claude-code/2.1"})
    laptop.get("/api/config", headers={**_bearer(secret), "User-Agent": "claude-code/2.2"})
    assert events == []  # first use, then only the program changed
    other.get("/api/config", headers=_bearer(secret))
    ((kind, event),) = events
    assert kind == "api_key_new_source" and event["username"] == "pawel"
    assert "10.0.0.7" in event["where"] and "192.168.1.20" in event["where"]
    listed = next(k for k in keys.list_keys() if k.id == key.id).public()
    assert listed["last_ip"] == "10.0.0.7"


def test_a_key_is_refused_outside_its_scope(client, keys):
    _, secret = keys.create("Claude", "pawel", KeyScope.READ, 30)
    assert client.put("/api/config/event", headers=_bearer(secret), json=[]).status_code == 403
    assert client.get("/api/accounts", headers=_bearer(secret)).status_code == 403


def test_an_integration_key_is_refused_over_http(client, keys):
    _, secret = keys.create("Home Assistant", "pawel", KeyScope.INTEGRATION, 365)
    refused = client.get("/api/config", headers=_bearer(secret))
    assert refused.status_code == 403 and refused.json()["scope"] == "integration"


def test_a_write_key_saves_but_not_a_section_holding_a_secret(client, keys):
    _, secret = keys.create("Agent", "pawel", KeyScope.WRITE, 30)
    assert client.put("/api/config/event", headers=_bearer(secret), json=[]).status_code == 200
    assert client.put("/api/config/remote_devices", headers=_bearer(secret), json=[]).status_code == 403


def test_a_revoked_or_unknown_key_is_401(client, keys):
    key, secret = keys.create("Claude", "pawel", KeyScope.READ, 30)
    keys.revoke(key.id)
    assert client.get("/api/config", headers=_bearer(secret)).status_code == 401
    assert client.get("/api/config", headers=_bearer(KEY_PREFIX + "x" * 43)).status_code == 401


def test_a_key_in_the_query_string_is_refused(client, keys):
    _, secret = keys.create("Claude", "pawel", KeyScope.READ, 30)
    assert client.get(f"/api/config?token={secret}").status_code == 401


# ----------------------------------------------------------------- masking


@pytest.mark.asyncio
async def test_only_an_admin_sees_encryption_keys_and_alarm_codes(tmp_path):
    from boneio.core.config.secret_masking import MASK
    from boneio.webui.routes import config_core

    state = MagicMock()
    state.manager.config_helper.get_config.return_value = {
        "remote_devices": [{"id": "esp", "name": "E", "protocol": "esphome_api",
                            "esphome_api": {"host": "h", "password": "p", "encryption_key": "psk="}}],
        "template": [{"platform": "alarm_control_panel", "codes": [{"name": "Me", "code": "1234"}]}],
    }
    (tmp_path / "config.yaml").write_text("{}\n", encoding="utf-8")
    state.yaml_config_file = str(tmp_path / "config.yaml")
    config_core.set_app_state(state)
    try:
        person = (await config_core.get_parsed_config(SimpleNamespace(state=SimpleNamespace(role=Role.ADMIN))))["config"]
        viewer = (await config_core.get_parsed_config(SimpleNamespace(state=SimpleNamespace(role=Role.VIEWER))))["config"]
        agent = (await config_core.get_parsed_config(
            SimpleNamespace(state=SimpleNamespace(api_key=object()))))["config"]
    finally:
        config_core._config_cache["data"] = None
        config_core._config_cache["stamp"] = None
    assert agent["remote_devices"][0]["esphome_api"] == {"host": "h", "password": MASK, "encryption_key": MASK}
    assert agent["template"][0]["codes"] == [{"name": "Me", "code": MASK}]
    # An administrator edits them, so sees them; a read-only account cannot.
    assert person["remote_devices"][0]["esphome_api"]["encryption_key"] == "psk="
    assert person["template"][0]["codes"] == [{"name": "Me", "code": "1234"}]
    assert viewer["remote_devices"][0]["esphome_api"]["encryption_key"] == MASK
    assert viewer["template"][0]["codes"] == [{"name": "Me", "code": MASK}]


# ------------------------------------------------------------------ routes


@pytest.fixture
def panel(users, keys, monkeypatch):
    from boneio.webui import security_events
    from boneio.webui.middleware.auth import issue_token
    from boneio.webui.routes.api_keys import router

    set_jwt_secret(SECRET)
    set_auth_config({})
    set_allow_anonymous(False)
    set_user_store(users)
    set_key_store(keys)
    events = []
    monkeypatch.setattr(security_events, "emit", lambda kind, **kw: events.append((kind, kw)))
    app = FastAPI()
    app.include_router(router)
    app.add_middleware(AuthMiddleware)
    client = TestClient(app)
    client.events = events
    client.admin = {"Authorization": f"Bearer {issue_token(users.get_user('pawel'))}"}
    client.viewer = {"Authorization": f"Bearer {issue_token(users.get_user('gosc'))}"}
    yield client
    set_user_store(None)
    set_key_store(None)


def test_an_admin_makes_lists_and_revokes_a_key(panel, keys):
    made = panel.post("/api/api-keys", headers=panel.admin,
                      json={"name": "Claude", "scope": "write", "days": 90})
    assert made.status_code == 200
    secret, key = made.json()["secret"], made.json()["key"]
    assert key["owner"] == "pawel" and key["scope"] == "write" and "digest" not in key
    assert made.json()["mcp_name"] == "boneio"  # no running controller here; tests/unit/webui/test_mcp.py has the names
    assert keys.authenticate(secret) is not None
    assert panel.events and panel.events[0][0] == "api_key_created"

    listed = panel.get("/api/api-keys", headers=panel.admin).json()["keys"]
    assert [k["id"] for k in listed] == [key["id"]]
    assert secret not in str(listed)

    assert panel.delete(f"/api/api-keys/{key['id']}", headers=panel.admin).status_code == 200
    assert keys.authenticate(secret) is None


def test_an_admin_makes_an_integration_key_for_a_year(panel, keys):
    r = panel.post("/api/api-keys", headers=panel.admin,
                   json={"name": "Home Assistant", "scope": "integration", "days": 365})
    assert r.status_code == 200 and r.json()["key"]["scope"] == "integration"
    assert keys.authenticate(r.json()["secret"]).scope is KeyScope.INTEGRATION


def test_a_key_is_made_with_its_permissions_in_one_go(panel, keys):
    r = panel.post("/api/api-keys", headers=panel.admin,
                   json={"name": "Agent", "scope": "write", "permissions": {"names": False}})
    assert r.status_code == 200 and r.json()["key"]["permissions"] == {"control": True, "areas": True, "names": False}
    bad = panel.post("/api/api-keys", headers=panel.admin,
                     json={"name": "Agent", "scope": "write", "permissions": {"config": False}})
    assert bad.status_code == 422 and len(keys.list_keys()) == 1


def _fresh(users):
    from boneio.webui.middleware.auth import issue_token

    return {"Authorization": f"Bearer {issue_token(users.get_user('pawel'))}"}


def _stale():
    import time

    from boneio.webui.middleware.auth import REAUTH_WINDOW, create_token

    old = int(time.time() - REAUTH_WINDOW.total_seconds() - 60)
    return {"Authorization": f"Bearer {create_token({'sub': 'pawel', 'role': 'admin', 'auth_time': old})}"}


def test_an_admin_sets_a_keys_permissions_with_a_fresh_password(panel, keys):
    key, _ = keys.create("HA", "pawel", KeyScope.INTEGRATION, 30)
    url = f"/api/api-keys/{key.id}/permissions"

    refused = panel.put(url, headers=_stale(), json={"permissions": {"names": False}})
    assert refused.status_code == 403 and refused.json()["code"] == "reauth_required"
    assert keys.list_keys()[0].effective_permissions()["names"] is True

    done = panel.put(url, headers=panel.admin, json={"permissions": {"names": False, "control": False}})
    assert done.status_code == 200
    assert done.json()["key"]["permissions"] == {
        "control": False, "alarm": True, "system": True, "areas": True, "area_names": True, "names": False}
    assert panel.get("/api/api-keys", headers=panel.admin).json()["keys"][0]["permissions"]["control"] is False
    kind, event = panel.events[-1]
    assert kind == "api_key_permissions_changed" and "control off" in event["where"]


@pytest.mark.parametrize(("scope", "body", "status"), [
    (KeyScope.INTEGRATION, {"permissions": {"config": True}}, 422),
    (KeyScope.WRITE, {"permissions": {"area_names": True}}, 422),
    (KeyScope.READ, {"permissions": {"control": True}}, 422),
    (KeyScope.PROPOSE, {"permissions": {}}, 422),
    (KeyScope.WRITE, {"permissions": {"names": "yes"}}, 422),
    (KeyScope.WRITE, {"names": False}, 422),
])
def test_permissions_the_key_cannot_have_are_refused(panel, keys, scope, body, status):
    key, _ = keys.create("K", "pawel", scope, 30)
    before = key.effective_permissions()
    assert panel.put(f"/api/api-keys/{key.id}/permissions", headers=panel.admin, json=body).status_code == status
    assert key.effective_permissions() == before


def test_permissions_of_an_unknown_key_are_404(panel):
    assert panel.put("/api/api-keys/nope/permissions", headers=panel.admin,
                     json={"permissions": {"names": True}}).status_code == 404


def test_a_viewer_cannot_set_permissions(panel, keys):
    key, _ = keys.create("HA", "pawel", KeyScope.INTEGRATION, 30)
    assert panel.put(f"/api/api-keys/{key.id}/permissions", headers=panel.viewer,
                     json={"permissions": {"names": True}}).status_code == 403


@pytest.mark.parametrize("scope", list(KeyScope))
def test_no_key_changes_permissions_its_own_or_another(panel, keys, scope):
    key, secret = keys.create("Agent", "pawel", scope, 30)
    response = panel.put(f"/api/api-keys/{key.id}/permissions", headers=_bearer(secret),
                         json={"permissions": {"names": True}})
    assert response.status_code == 403
    assert not policy.key_allows(scope, "PUT", f"/api/api-keys/{key.id}/permissions")


def test_a_viewer_cannot_see_or_make_keys(panel):
    assert panel.get("/api/api-keys", headers=panel.viewer).status_code == 403
    assert panel.post("/api/api-keys", headers=panel.viewer,
                      json={"name": "x", "scope": "read"}).status_code == 403


def test_a_key_cannot_make_another_key(panel, keys):
    _, secret = keys.create("Agent", "pawel", KeyScope.WRITE, 30)
    response = panel.post("/api/api-keys", headers=_bearer(secret), json={"name": "x", "scope": "write"})
    assert response.status_code == 403


def test_a_lifetime_not_offered_is_refused(panel):
    response = panel.post("/api/api-keys", headers=panel.admin,
                          json={"name": "x", "scope": "read", "days": 10000})
    assert response.status_code == 422

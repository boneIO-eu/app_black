"""The file of paired controllers: what it keeps, what survives a bad file or a failed write."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from dataclasses import asdict

import pytest

from boneio.core.remote.controller_store import (
    CONTROLLERS_FILENAME,
    ControllerStore,
    ControllerStoreError,
    PairedController,
)

SECRET = "tajny-klucz-7f3a"
CA = "-----BEGIN CERTIFICATE-----\nMIIBsecretca\n"
PAST = "2000-01-01T00:00:00+00:00"
FUTURE = "2999-01-01T00:00:00+00:00"


def controller(serial="blk1", expires_at=FUTURE, secret=SECRET):
    return PairedController(
        serial=serial,
        trust="ca",
        ca=CA,
        key={"id": "k1", "secret": secret, "created_at": PAST, "expires_at": expires_at},
        catalogue={"outputs": [{"id": "o1"}], "covers": [], "inputs": []},
    )


@pytest.fixture
def store(tmp_path):
    return ControllerStore.beside(tmp_path / "config.yaml")


@pytest.fixture
def path(tmp_path):
    return tmp_path / CONTROLLERS_FILENAME


def reread(path):
    return ControllerStore(path)


def test_what_is_put_is_read_back_from_the_file(store, path):
    assert store.get("blk1") is None
    store.put(controller())
    assert reread(path).get("blk1") == controller()
    assert json.loads(path.read_text())["version"] == 1


def test_the_file_is_for_its_owner_only(store, path):
    path.write_text('{"version": 1, "controllers": []}')
    path.chmod(0o644)
    store.put(controller())
    assert path.stat().st_mode & 0o777 == 0o600


def test_a_change_by_another_store_is_seen(store, path):
    store.put(controller())
    reread(path).put(controller("blk2"))
    assert store.get("blk2") is not None


def test_repr_shows_neither_key_nor_ca():
    shown = repr(controller())
    assert SECRET not in shown and "secretca" not in shown and "blk1" in shown


def test_the_caller_cannot_change_the_store_through_its_objects(store):
    mine = controller()
    store.put(mine)
    mine.catalogue["outputs"].append({"id": "o2"})
    mine.key["secret"] = "other"
    got = store.get("blk1")
    got.catalogue["covers"].append({"id": "c1"})
    assert store.get("blk1") == controller()
    # Handing the changed object back is a change.
    assert store.set_catalogue("blk1", mine.catalogue) is True


def test_an_unchanged_catalogue_is_not_written(store, path):
    store.put(controller())
    before = path.stat()
    assert store.set_catalogue("blk1", controller().catalogue) is False
    assert (path.stat().st_ino, path.stat().st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    changed = {"outputs": [], "covers": [], "inputs": []}
    assert store.set_catalogue("blk1", changed) is True
    changed["outputs"].append({"id": "late"})
    assert reread(path).get("blk1").catalogue["outputs"] == []
    assert store.get("blk1").catalogue["outputs"] == []


def test_set_key_replaces_the_key(store, path):
    store.put(controller())
    key = controller(secret="nowy").key
    store.set_key("blk1", key)
    key["secret"] = "changed-after"
    assert reread(path).get("blk1").key["secret"] == "nowy"
    assert store.get("blk1").key["secret"] == "nowy"


def test_a_renewed_key_does_not_replace_that_of_a_new_pairing(store):
    store.put(controller())
    newer = {**controller(secret="nowy").key, "id": "k2"}
    store.put(PairedController("blk1", "ca", CA, newer, {}))
    with pytest.raises(KeyError):
        store.set_key("blk1", {**controller().key, "id": "k1b"}, "k1")
    assert store.get("blk1").key == newer and store.key_id("blk1") == "k2"
    store.set_key("blk1", {**newer, "id": "k3"}, "k2")
    assert store.key_id("blk1") == "k3" and store.key_id("nope") is None


def test_a_serial_is_the_same_however_it_is_spelled(store, path):
    store.put(controller("blk_AB12"))
    assert store.get("blkab12").serial == "blk_AB12"
    store.set_catalogue("BLK_ab12", {"outputs": [{"id": "o9"}]})
    assert reread(path).output("blkab12", "o9") == {"id": "o9"}
    store.put(controller("blkab12"))
    assert [entry["serial"] for entry in json.loads(path.read_text())["controllers"]] == ["blkab12"]


def test_the_address_and_name_from_the_pairing_are_kept_and_may_be_missing(store, path):
    paired = PairedController("blk1", "ca", CA, controller().key, {}, host="10.0.0.5", port=9443, name="Cellar")
    store.put(paired)
    assert reread(path).get("blk1") == paired
    entry = asdict(controller("blk2"))
    for name in ("host", "port", "name"):
        del entry[name]
    path.write_text(json.dumps({"version": 1, "controllers": [entry]}))
    old = reread(path).get("blk2")
    assert (old.host, old.port, old.name) == (None, None, None) and old.key == controller().key
    path.write_text(json.dumps({"version": 1, "controllers": [entry | {"port": "9443"}]}))
    assert reread(path).get("blk2") is None


@pytest.mark.parametrize("change", [lambda s: s.set_key("nope", {}), lambda s: s.set_catalogue("nope", {})])
def test_an_unknown_serial_cannot_be_changed(store, path, change):
    with pytest.raises(KeyError, match="nope"):
        change(store)
    assert not path.exists()


def test_put_replaces_the_controller_of_the_same_serial(store, path):
    store.put(controller())
    store.put(controller(secret="nowy"))
    assert len(json.loads(path.read_text())["controllers"]) == 1
    assert store.get("blk1").key["secret"] == "nowy"


@pytest.mark.parametrize(
    "write",
    [
        lambda s: s.put(controller("blk3")),
        lambda s: s.set_key("blk3", controller().key),
        lambda s: s.set_catalogue("blk3", {"outputs": []}),
    ],
)
def test_a_write_drops_other_expired_keys_and_keeps_the_one_written(store, path, write):
    # Both expired: writes would not leave them that way, so the file is made here.
    entries = [asdict(controller(serial, expires_at=PAST)) for serial in ("blk3", "blk1")]
    path.write_text(json.dumps({"version": 1, "controllers": entries}))
    assert store.get("blk1").key["expires_at"] == PAST  # get returns it as it is
    write(store)
    assert store.get("blk3") is not None
    assert store.get("blk1") is None
    assert reread(path).get("blk1") is None


@pytest.mark.parametrize("expires_at", ["", "soon", "2000-01-01T00:00:00", None, 5])
def test_an_expiry_that_cannot_be_read_is_not_expired(store, expires_at):
    store.put(controller("odd", expires_at=expires_at))
    store.put(controller("blk1"))
    assert store.get("odd") is not None


@pytest.mark.parametrize(
    "write",
    [
        lambda s: s.put(controller("blk1", secret="nowy")),
        lambda s: s.set_key("blk1", controller(secret="nowy").key),
        lambda s: s.set_catalogue("blk1", {"outputs": []}),
    ],
)
def test_a_failed_write_changes_nothing(store, path, monkeypatch, write):
    store.put(controller("old", expires_at=PAST))
    store.put(controller("blk1"))
    # put() of blk1 dropped "old"; bring an expired one back beside it.
    store.put(controller("old", expires_at=PAST))
    before = path.read_bytes()

    def fail(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(ControllerStoreError) as raised:
        write(store)
    assert SECRET not in str(raised.value) and "nowy" not in str(raised.value)
    assert path.read_bytes() == before
    assert store.get("blk1") == controller("blk1")
    assert store.get("old") == controller("old", expires_at=PAST)
    assert os.listdir(path.parent) == [CONTROLLERS_FILENAME]


def test_what_cannot_be_written_as_json_changes_nothing(store, path):
    store.put(controller())
    before = path.read_bytes()
    with pytest.raises(ControllerStoreError):
        store.set_catalogue("blk1", {"outputs": [{"id": object()}]})
    assert path.read_bytes() == before
    assert store.get("blk1") == controller()


@pytest.mark.parametrize(
    "content",
    [
        f'{{"controllers": [{{"key": "{SECRET}"'.encode(),
        f'["{SECRET}"]'.encode(),
        f'{{"controllers": "{SECRET}"}}'.encode(),
        f'{{"{SECRET}": 1}}'.encode(),
        b"\xff" + SECRET.encode(),
        b"[" * 100_000,
    ],
    ids=["cut", "list", "not-a-list", "no-controllers", "not-utf8", "too-deep"],
)
def test_an_unreadable_file_is_empty_and_logged_once_without_its_content(store, path, caplog, content):
    path.write_bytes(content)
    with caplog.at_level(logging.DEBUG):
        assert store.get("blk1") is None
        assert store.get("blk2") is None
    assert [r.levelno for r in caplog.records] == [logging.ERROR]
    assert SECRET not in caplog.text


@pytest.mark.parametrize(
    "bad",
    [
        SECRET,
        {"serial": "bad", "trust": "ca", "ca": None, "catalogue": {}},
        {"serial": "bad", "trust": "ca", "ca": None, "key": SECRET, "catalogue": {}},
        {"serial": ["x", SECRET], "trust": "ca", "ca": None, "key": {}, "catalogue": {}},
    ],
)
def test_one_malformed_entry_is_skipped_and_the_others_stay(store, path, caplog, bad):
    store.put(controller())
    data = json.loads(path.read_text())
    data["controllers"].insert(0, bad)
    path.write_text(json.dumps(data))
    with caplog.at_level(logging.DEBUG):
        assert store.get("blk1") == controller()
    assert [r.levelno for r in caplog.records] == [logging.WARNING]
    assert SECRET not in caplog.text


def test_fields_a_newer_version_wrote_do_not_void_an_entry(store, path):
    store.put(controller())
    data = json.loads(path.read_text())
    data["controllers"][0]["newer"] = 1
    path.write_text(json.dumps(data))
    assert store.get("blk1") == controller()


def test_a_file_that_cannot_be_opened_keeps_its_pairings(path, monkeypatch, caplog):
    ControllerStore(path).put(controller())
    kept = path.read_bytes()
    store = ControllerStore(path)
    with monkeypatch.context() as patch:
        patch.setattr(type(path), "read_text", lambda *args, **kwargs: (_ for _ in ()).throw(OSError(24, "EMFILE")))
        assert store.get("blk1") is None
        assert store.get("blk1") is None
        for change in (
            lambda: store.put(controller("blk2")),
            lambda: store.set_key("blk1", {}),
            lambda: store.set_catalogue("blk1", {}),
        ):
            with pytest.raises(ControllerStoreError):
                change()
    assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 1
    assert path.read_bytes() == kept
    assert store.get("blk1") == controller()


def test_the_module_imports_no_client_library():
    code = (
        "import sys; import boneio.core.remote.controller_store; "
        "print([m for m in ('aioboneio', 'aiohttp') if m in sys.modules])"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "[]"

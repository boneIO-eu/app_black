"""Pairing with another boneIO Black from the panel.

The other controller is the real application on the loopback, over TLS with a
certificate of its own authority; the code is issued there and the key made
there. This one is the route with a real store, configuration file, remote
device manager and reload.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aioboneio
import httpx2 as httpx
import pytest
import yaml
from fastapi import FastAPI

from boneio.core.auth.api_keys import KeyScope
from boneio.core.auth.models import Role
from boneio.core.config import yaml_patch
from boneio.core.config.yaml_util import load_yaml_file
from boneio.core.native_api.bus import Client
from boneio.core.native_api.pairing_code import codes
from boneio.core.net.mdns import FoundController
from boneio.core.remote import boneio_api
from boneio.core.remote.boneio_api import LinkState
from boneio.core.remote.controller_store import ControllerStore, ControllerStoreError
from boneio.webui.middleware import policy
from boneio.webui.rate_limit import pairing_rate_limiter
from boneio.webui.routes import config_core, mcp, remote_devices, remote_pair
from boneio.webui.routes import native_api as route
from tests import tls_material
from tests.unit.core.remote.test_boneio_api_device import (  # noqa: F401
    SERIAL,
    bus,
    ca_pem,
    helper,
    native_client,
    peer,
    quick,
    serving,
    until,
)
from tests.unit.core.test_remote_output_boneio_api import _controller, _entry

#: The real one, which ``quick`` replaces.
TLS_CONTEXT = boneio_api._tls_context

HEAD = "boneio:\n  name: here  # mine\nmqtt:\n  password: !secret broker\n"
GARAGE = """\
# the devices
remote_devices:
  # do not touch
  - id: garage   # the old one
    name: 'Garage'
    protocol: esphome_api
    device_type: esphome
    esphome_api: {host: 192.168.1.40, password: !secret garage}

"""
TAIL = "# lamps\noutput: []\n"


@pytest.fixture(autouse=True)
def _nothing_left_over():
    pairing_rate_limiter._failures.clear()
    remote_pair._spent.clear()
    remote_pair._unwritten.clear()
    yield
    pairing_rate_limiter._failures.clear()
    remote_pair._spent.clear()
    remote_pair._unwritten.clear()
    codes._held = None


async def _listening(port) -> None:
    """The server binds at once and listens a moment later; a pairing makes one attempt."""
    async with asyncio.timeout(3):
        while True:
            try:
                _, writer = await asyncio.open_connection("127.0.0.1", port)
            except OSError:
                await asyncio.sleep(0.005)
            else:
                writer.close()
                return


@pytest.fixture
async def there(peer, monkeypatch, tmp_path):  # noqa: F811
    """The other controller, served over TLS at ``port``; ``code()`` issues a code in its panel."""
    ca = tls_material.make_ca("the other")
    files = tuple(str(path) for path in tls_material.make_leaf(ca).write(tmp_path, "other"))
    monkeypatch.setattr(route.certs, "root_ca", lambda: ca.cert)
    route.forget_pairing()
    monkeypatch.setattr(boneio_api, "_tls_context", TLS_CONTEXT)
    asked = []

    async def app(scope, receive, send):
        if scope["type"] != "lifespan":
            asked.append(scope["path"])
        await peer.app(scope, receive, send)

    async with serving(app, tls=files) as port:
        await _listening(port)
        yield SimpleNamespace(peer=peer, port=port, ca=ca, asked=asked, files=files, app=app,
                              code=lambda: codes.issue("pawel", KeyScope.CONTROLLER)[0],
                              made=lambda: [k for k in peer.native.keys.list_keys() if k.name == "Kitchen"])


@pytest.fixture
async def here(peer, there, monkeypatch, tmp_path):  # noqa: F811
    """This controller: ``await here.pair(...)`` posts to the route, ``here.config`` is its file."""
    folder = tmp_path / "here"
    folder.mkdir()
    config = folder / "config.yaml"
    config.write_text(HEAD + GARAGE + TAIL, encoding="utf-8")
    (folder / "secrets.yaml").write_text("broker: haslo-brokera\ngarage: haslo-garazu\n", encoding="utf-8")
    store = ControllerStore.beside(config)
    manager = _controller({"remote_devices": [], "remote_outputs": []}, store)
    config_helper = manager._config_helper
    config_helper.serial_number = config_helper.real_serial = "blk_here"
    config_helper.name = "Kitchen"
    config_helper.get_section.side_effect = lambda name: load_yaml_file(str(config)).get(name)
    own_outputs: list[dict] = []

    def read():
        loaded = dict(load_yaml_file(str(config)))
        # An ESPHome device would be connected to.
        loaded["remote_devices"] = [d for d in loaded.get("remote_devices") or [] if d["protocol"] != "esphome_api"]
        return loaded | {"remote_outputs": list(own_outputs)}

    async def reload_config(reload_sections=None):
        config_helper.get_config.return_value = read()
        await manager._reload_remote_devices()
        return {"status": "success"}

    config_helper.get_config.return_value = read()
    manager.reload_config = AsyncMock(side_effect=reload_config)
    before = config_core._app_state
    config_core.set_app_state(SimpleNamespace(manager=manager, yaml_config_file=str(config)))
    config_core._config_cache.update(data=None, mtime=0)
    monkeypatch.setattr(config_core, "invalidate_config_cache",
                        lambda *a: config_core._config_cache.update(data=None, mtime=0))
    monkeypatch.setattr(remote_pair, "_own_authority", lambda: b"another")
    app = FastAPI()
    app.include_router(remote_pair.router)
    app.include_router(remote_devices.router)
    app.dependency_overrides[remote_devices.get_manager] = lambda: manager

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://here") as client:
        async def pair(**body):
            return await client.post("/api/remote-devices/pair-boneio",
                                     json={"host": "127.0.0.1", "port": there.port} | body)

        async def finish(serial, **more):
            return await client.post("/api/remote-devices/pair-boneio", json={"serial": serial, **more})

        async def configured(*devices, outputs=()):
            """The file with these remote devices, loaded and connected."""
            config.write_text(HEAD + "remote_devices:\n" + "".join(devices) + TAIL, encoding="utf-8")
            own_outputs[:] = outputs
            await reload_config()

        yield SimpleNamespace(client=client, pair=pair, finish=finish, config=config, store=store, manager=manager,
                              configured=configured, reload=reload_config,
                              events=lambda: [e for e in peer.native.events if e[0] == "remote_controller_paired"],
                              device=lambda name="blk_test01": manager.remote_devices.get_device(name))
    await manager.remote_devices.stop_all_connections()
    config_core.set_app_state(before)
    config_core._config_cache.update(data=None, mtime=0)


def _yaml(port, name="Cellar", serial=SERIAL) -> str:
    return (f"- id: cellar\n  name: {name}   # under the stairs\n  protocol: boneio_api\n  boneio_api:\n"
            f"    # its address\n    host: 127.0.0.1  # wired\n    port: {port}\n    serial: {serial}\n")


def _refused(reply, status: int, code: str) -> dict:
    assert (reply.status_code, reply.json()["code"]) == (status, code), reply.text
    assert reply.json()["detail"]
    return reply.json()


# ── the whole ────────────────────────────────────────────────────────────


ENTRY = """\
- id: blk_test01
  name: Cellar
  protocol: boneio_api
  device_type: boneio_black
  boneio_api:
    host: 127.0.0.1
    port: {port}
    serial: blk_test01
"""


@pytest.mark.parametrize("form", ["a list with comments", "a file of its own", "no section", "an empty list"])
async def test_a_code_from_the_other_panel_makes_a_device_that_works(here, there, caplog, form):
    caplog.set_level(logging.DEBUG)
    included = here.config.parent / "remote_devices.yaml"
    indent = "  " if form == "a list with comments" else ""
    rest = {"a list with comments": GARAGE, "a file of its own": "remote_devices: !include remote_devices.yaml\n",
            "no section": "", "an empty list": "remote_devices: []\n"}[form]
    here.config.write_text(HEAD + rest + TAIL, encoding="utf-8")
    included.write_text("- id: salon  # first\n  name: Salon\n  protocol: mqtt\n", encoding="utf-8")
    code = there.code()
    reply = await here.pair(code=f"  {code.upper().replace('-', ' ')}\n", name="Cellar")
    assert reply.status_code == 200, reply.text
    assert reply.json() == {"saved": True, "repaired": False, "id": "blk_test01", "name": "Cellar", "serial": SERIAL,
                            "host": "127.0.0.1", "port": there.port}
    entry = "".join(indent + line for line in ENTRY.format(port=there.port).splitlines(keepends=True))
    text = here.config.read_text(encoding="utf-8")
    if form == "a list with comments":
        assert text == HEAD + GARAGE.rstrip("\n") + "\n" + entry + "\n" + TAIL
    elif form == "a file of its own":
        assert text == HEAD + rest + TAIL
        assert included.read_text(encoding="utf-8").endswith("protocol: mqtt\n" + entry)
    else:
        assert text == (HEAD + TAIL + "remote_devices:\n" + entry if form == "no section"
                        else HEAD + "remote_devices:\n" + entry + TAIL)
    await until(lambda: here.device().link is LinkState.CONNECTED)
    assert await here.device().control_output("out1", "ON")
    assert there.peer.commands == [("output/out1/set", "ON")]
    # The key is named after this controller, and is of the kind that sees what a neighbour may.
    [key] = there.made()
    paired = here.store.get(SERIAL)
    assert key.scope is KeyScope.CONTROLLER and paired.key["id"] == key.id
    assert {o["id"] for o in paired.catalogue["outputs"]} >= {"out1", "out3"}
    assert paired.catalogue["covers"] and paired.catalogue["inputs"]
    assert aioboneio.authority(paired.ca) == aioboneio.authority(there.ca.cert.decode())
    assert (paired.trust, paired.host, paired.port) == ("pinned", "127.0.0.1", there.port)
    [(_, event)] = here.events()
    assert "Cellar" not in event["where"] and SERIAL in event["where"]     # the name it goes by itself
    for told in (reply.text, caplog.text, json.dumps(here.events(), default=str), text):
        for secret in (code, code[3:], code.replace("-", ""), paired.key["secret"], paired.ca.splitlines()[1]):
            assert secret.lower() not in told.lower()


async def test_without_a_name_the_neighbour_is_called_as_it_calls_itself_and_a_taken_id_is_not_used(here, there):
    here.config.write_text(HEAD + "remote_devices:\n- id: blk_test01\n  name: X\n  protocol: mqtt\n"
                           "  device_type: generic\n" + TAIL, encoding="utf-8")
    reply = await here.pair(code=there.code())
    assert (reply.status_code, reply.json()["id"]) == (200, "blk_test01_2"), reply.text
    assert reply.json()["name"] == here.store.get(SERIAL).name == "black"


# ── codes that are refused before anything is sent ───────────────────────


@pytest.mark.parametrize("code", ["HA-abcde-fghjk-mnpqrs", "abcde-fghjk-mnpqrs", "bbcde-fghjk-mnpqrs", "BB-abcde",
                                  "BB-abcde-fghjk-mnpqr!", "BB-uuuuu-uuuuu-uuuuuu", "", "BB"])
async def test_a_code_of_another_kind_is_not_sent(here, there, code):
    body = _refused(await here.pair(code=code), 422, "not_a_controller_code")
    assert "older" in body["detail"] and "BB-" in body["detail"]
    assert there.asked == []


@pytest.mark.parametrize("host", ["https://10.0.0.5", "10.0.0.5/x", "10.0.0.5:8443", "a@b", "10.0.0.999", "1.2.3",
                                  "", " ", None, "bl ack", "black_1", "-a", "a" * 64, "::1", "a..b", "żółw"])
async def test_only_an_address_or_a_host_name_is_taken(here, there, host):
    code = there.code()
    reply = await here.pair(code=code, host=host)
    _refused(reply, 422, "invalid_address")
    assert there.asked == [] and code[3:] not in reply.text


@pytest.mark.parametrize("body", [
    {"port": 0}, {"port": 65536}, {"port": "x"}, {"name": "n" * 65}, {"name": 5}, {"host": ["a"]}, {"code": None}])
async def test_an_answer_to_a_wrong_request_does_not_repeat_it(here, there, body):
    code = there.code()
    reply = await here.pair(**{"code": code} | body)
    _refused(reply, 422, "invalid_request")
    assert there.asked == [] and code[3:] not in reply.text
    raw = await here.client.post("/api/remote-devices/pair-boneio", content=f'["{code}"')
    _refused(raw, 422, "invalid_request")
    assert code[3:] not in raw.text


# ── this controller itself ───────────────────────────────────────────────


async def test_its_own_address_is_refused_before_the_code_is_sent(here, there, monkeypatch):
    monkeypatch.undo()       # the real _own_authority, reading the certificate served there
    monkeypatch.setattr(route.certs, "root_ca", lambda: b"text around it\n" + there.ca.cert + b"\n")
    monkeypatch.setattr(route, "_pairing", (float("inf"), 200, {
        "trust": "pinned", "ca": there.ca.cert.decode(),
        "code": aioboneio.comparison_code(aioboneio.authority(there.ca.cert.decode()))}))
    _refused(await here.pair(code=there.code()), 409, "this_controller")
    assert set(there.asked) == {"/api/native/pairing"} and codes.active()


async def test_its_own_serial_is_refused_too(here, there):
    here.manager._config_helper.serial_number = "BLKTEST01"
    before = here.config.read_text(encoding="utf-8")
    _refused(await here.pair(code=there.code()), 409, "this_controller")
    assert here.store.get(SERIAL) is None and here.config.read_text(encoding="utf-8") == before


# ── what the other controller answers ────────────────────────────────────


async def test_each_reason_has_its_own_code(here, there, monkeypatch, tmp_path):
    before = here.config.read_text(encoding="utf-8")
    _refused(await here.pair(code="BB-00000-00000-000000"), 409, "no_pairing_code")
    code = there.code()
    _refused(await here.pair(code="BB-00000-00000-000000"), 422, "wrong_code")
    for _ in range(10):
        pairing_rate_limiter.record_failure("ip:127.0.0.1")
    reply = await here.pair(code=code)
    assert _refused(reply, 429, "rate_limited")["retry_after"] == int(reply.headers["Retry-After"]) > 0
    pairing_rate_limiter._failures.clear()
    bus = route._bus                                                                                    # noqa: F811
    monkeypatch.setattr(route, "_bus", None)
    _refused(await here.pair(code=code), 409, "api_off")
    monkeypatch.setattr(route, "_bus", bus)
    _refused(await here.pair(code=code, port=1), 502, "unreachable")
    monkeypatch.setattr(aioboneio, "pair_with_code", AsyncMock(side_effect=aioboneio.PairingNotSupported("x")))
    _refused(await here.pair(code=code), 409, "version")
    monkeypatch.setattr(aioboneio, "fetch_pairing", AsyncMock(side_effect=aioboneio.NotReady("x")))
    _refused(await here.pair(code=code), 409, "not_ready")
    monkeypatch.setattr(aioboneio, "fetch_pairing", AsyncMock(side_effect=aioboneio.PairingError("x")))
    _refused(await here.pair(code=code), 502, "certificate")
    assert codes.active() and here.config.read_text(encoding="utf-8") == before and here.events() == []


async def test_a_certificate_of_another_authority_never_gets_the_code(here, there, tmp_path):
    files = tuple(str(p) for p in tls_material.make_leaf(tls_material.make_ca("false")).write(tmp_path, "false"))
    async with serving(there.app, tls=files) as port:
        await _listening(port)
        _refused(await here.pair(code=there.code(), port=port), 502, "certificate")
    assert there.asked == ["/api/native/pairing"] and codes.active()


# ── a pairing that breaks half way ───────────────────────────────────────


async def test_the_same_code_goes_on_after_the_neighbour_could_not_be_connected_to(here, there, monkeypatch):
    others = [Client() for _ in range(route.MAX_CLIENTS)]
    there.peer.bus.native.clients.update(others)
    code = there.code()
    assert _refused(await here.pair(code=code), 409, "full")["key_kept"] is True
    assert not codes.active() and here.store.get(SERIAL) is None
    there.peer.bus.native.clients.difference_update(others)
    monkeypatch.setattr(remote_pair, "CONNECT_SECONDS", 0)
    assert _refused(await here.pair(code=code), 502, "unreachable")["key_kept"] is True
    monkeypatch.setattr(remote_pair, "CONNECT_SECONDS", 10)
    real = here.store.put
    monkeypatch.setattr(here.store, "put", lambda paired: (_ for _ in ()).throw(ControllerStoreError("full disk")))
    assert _refused(await here.pair(code=code), 500, "not_stored")["key_kept"] is True
    monkeypatch.setattr(here.store, "put", real)
    assert (await here.pair(code=code.lower())).status_code == 200
    assert there.asked.count("/api/native/pair") == 1 and len(there.made()) == 1 and len(here.events()) == 1
    # Once stored, or after a while, the code is not good for anything here.
    assert "key_kept" not in _refused(await here.pair(code=code), 409, "no_pairing_code")


async def test_a_key_not_stored_is_forgotten_after_a_while_and_when_it_is_refused(here, there, monkeypatch):
    monkeypatch.setattr(remote_pair, "CONNECT_SECONDS", 0)
    monkeypatch.setattr(remote_pair, "KEEP_SECONDS", 0)
    code = there.code()
    _refused(await here.pair(code=code), 502, "unreachable")
    monkeypatch.setattr(remote_pair, "CONNECT_SECONDS", 10)
    _refused(await here.pair(code=code), 409, "no_pairing_code")
    monkeypatch.setattr(remote_pair, "KEEP_SECONDS", 600)
    monkeypatch.setattr(remote_pair, "CONNECT_SECONDS", 0)
    code = there.code()
    _refused(await here.pair(code=code), 502, "unreachable")
    monkeypatch.setattr(remote_pair, "CONNECT_SECONDS", 10)
    for key in there.made():
        there.peer.native.keys.revoke(key.id)
    assert "key_kept" not in _refused(await here.pair(code=code), 409, "key_refused")
    _refused(await here.pair(code=code), 409, "no_pairing_code")


async def test_a_kept_key_ends_by_itself_and_is_not_shown(here, there, monkeypatch):
    monkeypatch.setattr(remote_pair, "CONNECT_SECONDS", 0)
    monkeypatch.setattr(remote_pair, "KEEP_SECONDS", 0.2)
    code = there.code()
    _refused(await here.pair(code=code), 502, "unreachable")
    [kept] = remote_pair._spent.values()
    shown = repr(remote_pair._spent)
    for secret in (code[3:].replace("-", ""), repr(aioboneio.normalize_code(code[3:])), kept.key.secret, kept.key.id):
        assert secret not in shown
    await until(lambda: not remote_pair._spent)                          # no other request was made


async def test_a_key_that_could_not_be_stored_is_kept_as_long_as_it_says(here, there, monkeypatch):
    monkeypatch.setattr(remote_pair, "KEEP_SECONDS", 0.2)
    real_look, real_put = remote_pair._look, here.store.put

    async def long_look(*args):
        found = await real_look(*args)
        await asyncio.sleep(0.3)
        return found

    monkeypatch.setattr(remote_pair, "_look", long_look)
    monkeypatch.setattr(here.store, "put", lambda paired: (_ for _ in ()).throw(ControllerStoreError("full disk")))
    code = there.code()
    assert _refused(await here.pair(code=code), 500, "not_stored")["key_kept"] is True
    monkeypatch.setattr(here.store, "put", real_put)
    assert (await here.pair(code=code)).status_code == 200


async def test_pairing_another_one_meanwhile_keeps_the_first_key(here, there, monkeypatch):
    monkeypatch.setattr(remote_pair, "CONNECT_SECONDS", 0)
    codes_made = []
    for _ in range(5):
        codes_made.append(there.code())
        _refused(await here.pair(code=codes_made[-1]), 502, "unreachable")
    assert len(remote_pair._spent) == 4                                  # the oldest went
    keys, kept = there.made(), list(remote_pair._spent.values())
    monkeypatch.setattr(remote_pair, "CONNECT_SECONDS", 10)
    assert (await here.pair(code=codes_made[1])).status_code == 200
    assert here.store.get(SERIAL).key["id"] == kept[0].key.id and len(there.made()) == len(keys) == 5
    assert kept[0].ending.cancelled() and len(remote_pair._spent) == 3
    _refused(await here.pair(code=codes_made[0]), 409, "no_pairing_code")


@contextlib.asynccontextmanager
async def _recording(files):
    """A server that keeps what it is asked, headers and all."""
    seen = []

    async def app(scope, receive, send):
        if scope["type"] != "lifespan":
            seen.append((scope["path"], scope["headers"]))

    async with serving(app, tls=files) as port:
        await _listening(port)
        seen.clear()
        yield SimpleNamespace(port=port, seen=seen)


@pytest.fixture
def public(there, monkeypatch, tmp_path):
    """The other controller has a certificate this computer's own authorities vouch for, and says so."""
    file = tmp_path / "public.pem"
    file.write_bytes(there.ca.cert)
    monkeypatch.setenv("SSL_CERT_FILE", str(file))
    monkeypatch.setattr(route, "_pairing", (float("inf"), 200, {"trust": "hostname", "ca": None, "code": None}))
    there.elsewhere = tuple(str(path) for path in tls_material.make_leaf(there.ca).write(tmp_path, "elsewhere"))


async def test_one_trusted_by_its_host_name_is_paired_and_used(here, there, public):
    reply = await here.pair(code=there.code(), host="localhost", name="Cellar")
    assert reply.status_code == 200, reply.text
    paired = here.store.get(SERIAL)
    assert (paired.trust, paired.ca, paired.host) == ("hostname", None, "localhost")
    await until(lambda: here.device().link is LinkState.CONNECTED)
    assert await here.device().control_output("out1", "ON")
    assert there.peer.commands == [("output/out1/set", "ON")]


async def test_a_key_for_a_host_name_goes_only_where_the_code_went(here, there, public, monkeypatch):
    """Anybody may have a certificate for a name of their own."""
    monkeypatch.setattr(remote_pair, "CONNECT_SECONDS", 0)
    code = there.code()
    _refused(await here.pair(code=code, host="localhost"), 502, "unreachable")
    monkeypatch.setattr(remote_pair, "CONNECT_SECONDS", 10)
    async with _recording(there.elsewhere) as other:
        for host, port in (("localhost", other.port), ("127.0.0.1", other.port), ("127.0.0.1", there.port)):
            body = _refused(await here.pair(code=code, host=host, port=port), 409, "other_address")
            assert body["key_kept"] is True and f"localhost:{there.port}" in body["detail"]
            assert (body["host"], body["port"]) == ("localhost", there.port)
        assert other.seen == []
    assert (await here.pair(code=code, host="LOCALHOST")).status_code == 200


async def test_a_key_for_an_authority_goes_to_any_address_that_has_it(here, there, monkeypatch, tmp_path):
    monkeypatch.setattr(remote_pair, "CONNECT_SECONDS", 0)
    code = there.code()
    _refused(await here.pair(code=code), 502, "unreachable")
    monkeypatch.setattr(remote_pair, "CONNECT_SECONDS", 10)
    false = tuple(str(p) for p in tls_material.make_leaf(tls_material.make_ca("false")).write(tmp_path, "false"))
    async with _recording(false) as other:
        assert _refused(await here.pair(code=code, port=other.port), 502, "certificate")["key_kept"] is True
        assert other.seen == []
    async with serving(there.app, tls=there.files) as port:
        await _listening(port)
        reply = await here.pair(code=code, port=port)
        assert (reply.status_code, reply.json()["port"]) == (200, port), reply.text


@pytest.mark.parametrize("serial", ["blk_1\n  evil: yes", "", "a" * 65, "blk 1", "żółw"])
async def test_a_serial_that_is_none_is_not_stored_or_told(here, there, monkeypatch, caplog, serial):
    before = here.config.read_text(encoding="utf-8")
    monkeypatch.setattr(there.peer.bus.native, "_serial", serial)
    reply = await here.pair(code=there.code())
    _refused(reply, 502, "invalid_serial")
    assert here.config.read_text(encoding="utf-8") == before and here.events() == []
    assert not (here.config.parent / "controllers.json").exists() and not remote_pair._spent
    if serial:
        assert serial not in reply.text and serial not in caplog.text


async def test_after_a_failed_write_the_serial_alone_finishes_it(here, there, monkeypatch):
    before = here.config.read_text(encoding="utf-8")
    real = yaml_patch.append_list_entries
    monkeypatch.setattr(yaml_patch, "append_list_entries", lambda *a: (_ for _ in ()).throw(OSError("no space left")))
    body = _refused(await here.pair(code=there.code(), name="Cellar"), 500, "not_saved")
    assert body["serial"] == SERIAL and "no space left" in body["detail"]
    assert here.config.read_text(encoding="utf-8") == before and here.store.get(SERIAL) is not None
    monkeypatch.setattr(yaml_patch, "append_list_entries", real)
    asked = len(there.asked)
    reply = await here.finish("BLKTEST01", name="Cellar")
    assert (reply.status_code, reply.json()["name"], reply.json()["port"]) == (200, "Cellar", there.port), reply.text
    await until(lambda: here.device().link is LinkState.CONNECTED)
    assert "/api/native/pair" not in there.asked[asked:] and len(here.events()) == 1
    _refused(await here.finish("blk_other"), 404, "not_paired")


async def test_a_reload_that_fails_is_told_apart_from_a_write_that_failed(here, there):
    here.manager.reload_config.side_effect = None
    here.manager.reload_config.return_value = {"status": "error", "message": "no"}
    body = _refused(await here.pair(code=there.code()), 500, "not_applied")
    assert body["serial"] == SERIAL and SERIAL in here.config.read_text(encoding="utf-8")
    assert _refused(await here.finish(SERIAL), 500, "not_applied")["serial"] == SERIAL


@pytest.mark.parametrize("section", ["remote_inputs", "remote_devices"])
async def test_another_entry_that_cannot_work_does_not_fail_a_pairing(here, there, section):
    real = here.manager.reload_config.side_effect

    async def partly(reload_sections=None):
        await real(reload_sections)
        return {"status": "partial", "failed_sections": [{"section": section, "error": "'x': no"}]}

    here.manager.reload_config.side_effect = partly
    reply = await here.pair(code=there.code())
    assert reply.status_code == 200, reply.text
    assert (await here.finish(SERIAL)).status_code == 200


async def test_a_paired_device_that_does_not_load_is_told_with_the_reason(here, there):
    here.manager.reload_config.side_effect = None
    here.manager.reload_config.return_value = {
        "status": "error", "failed_sections": [{"section": "remote_devices", "error": "remote device 'blk_test01': no"}]}
    body = _refused(await here.pair(code=there.code()), 500, "not_applied")
    assert "remote device 'blk_test01': no" in body["detail"]


async def test_only_one_pairing_at_a_time(here, there):
    code = there.code()
    replies = await asyncio.gather(here.pair(code=code), here.pair(code=code))
    assert sorted(r.status_code for r in replies) == [200, 409]
    _refused(next(r for r in replies if r.status_code == 409), 409, "busy")
    assert here.config.read_text(encoding="utf-8").count(f"serial: {SERIAL}") == 1


# ── one that is configured already ───────────────────────────────────────


async def _paired(here, there, port=None, **more):
    """Configured, paired and connected, with a lamp on its out1; its device."""
    there.peer.publish("boneio/blk_test01/output/out1", {"state": "ON"}, retain=True)
    here.store.put(there.peer.store.get(SERIAL))
    paired = here.store.get(SERIAL)
    paired.ca = there.ca.cert.decode()
    here.store.put(paired)
    await here.configured(GARAGE.partition("remote_devices:\n")[2].replace("  -", "-").replace("\n  ", "\n"),
                          _yaml(port or there.port), outputs=[_entry("lamp", "out1", on_disconnect="turn_off")])
    device = here.device("cellar")
    await until(lambda: device.link is LinkState.CONNECTED)
    return device


@pytest.mark.parametrize("link", ["connected", "given up", "refused at a found address"])
async def test_pairing_again_replaces_the_key_in_every_state_of_the_link(here, there, monkeypatch, link):
    around = AsyncMock(return_value=[FoundController(SERIAL, "Cellar", "127.0.0.1", there.port, "32x10a", True, True)])
    monkeypatch.setattr(boneio_api, "browse", around)
    revoke = there.peer.native.keys.revoke
    if link == "refused at a found address":
        here.store.put(there.peer.store.get(SERIAL))
        paired = here.store.get(SERIAL)
        paired.ca = there.ca.cert.decode()
        here.store.put(paired)
        revoke(there.peer.key.id)
        await here.configured(_yaml(1))
        old = here.device("cellar")
        await until(lambda: old.link is LinkState.PAIR_AGAIN)
        assert not old._task.done()
    else:
        old = await _paired(here, there)
        if link == "given up":
            revoke(there.peer.key.id)
            await until(lambda: old.link is LinkState.PAIR_AGAIN and old._task.done())
    before = here.config.read_text(encoding="utf-8")
    reply = await here.pair(code=there.code(), name="ignored")
    assert reply.status_code == 200, reply.text
    assert reply.json() == {"saved": True, "repaired": True, "id": "cellar", "name": "Cellar", "serial": SERIAL,
                            "host": "127.0.0.1", "port": there.port}
    assert here.config.read_text(encoding="utf-8") == before.replace("port: 1\n", f"port: {there.port}\n")
    device = here.device("cellar")
    assert device is not old and old._task.done()
    await until(lambda: device.link is LinkState.CONNECTED)
    [key] = there.made()
    assert here.store.get(SERIAL).key["id"] == device._key_id == key.id
    assert {client.key_id for client in there.peer.bus.native.clients} == {key.id}
    if link == "connected":
        lamp = here.manager.outputs.get_output("lamp")
        await until(lambda: lamp.available)
        assert lamp.state == "ON" and there.peer.commands == []       # it was never lost
    assert await device.control_output("out1", "OFF")


async def test_pairing_at_another_address_changes_only_that(here, there):
    await _paired(here, there)
    before = here.config.read_text(encoding="utf-8")
    async with serving(there.app, tls=there.files) as port:
        await _listening(port)
        reply = await here.pair(code=there.code(), host="localhost", port=port)
        assert reply.status_code == 200, reply.text
        assert here.config.read_text(encoding="utf-8") == before.replace(
            "host: 127.0.0.1  # wired", "host: localhost  # wired").replace(f"port: {there.port}", f"port: {port}")
        await until(lambda: here.device("cellar").link is LinkState.CONNECTED)
        assert here.device("cellar")._at == ("localhost", port)


async def test_the_serial_alone_moves_an_entry_only_to_finish_a_pairing(here, there, monkeypatch):
    async with serving(there.app, tls=there.files) as port:
        await _listening(port)
        await _paired(here, there)
        real = yaml_patch.set_entry_scalars
        monkeypatch.setattr(yaml_patch, "set_entry_scalars", lambda *a: (_ for _ in ()).throw(OSError("no space left")))
        _refused(await here.pair(code=there.code(), port=port), 500, "not_saved")
        monkeypatch.setattr(yaml_patch, "set_entry_scalars", real)
        reply = await here.finish(SERIAL)
        assert (reply.status_code, reply.json()["port"]) == (200, port) and f"port: {port}\n" in here.config.read_text()
        await until(lambda: here.device("cellar").link is LinkState.CONNECTED)
        # Corrected by a person since: that is where it is.
        corrected = here.config.read_text(encoding="utf-8").replace(f"port: {port}\n", f"port: {there.port}\n")
        here.config.write_text(corrected, encoding="utf-8")
        await here.reload()
        await until(lambda: here.device("cellar").link is LinkState.CONNECTED)
        for link in (LinkState.CONNECTED, LinkState.OFFLINE):
            reply = await here.finish(SERIAL)
            assert reply.json() == {"saved": True, "repaired": True, "id": "cellar", "name": "Cellar", "serial": SERIAL,
                                    "host": "127.0.0.1", "port": there.port}, link
            assert here.config.read_text(encoding="utf-8") == corrected
            await here.device("cellar").disconnect()


@pytest.mark.parametrize("corrected", [False, True])
async def test_after_a_failed_write_a_reload_does_not_keep_the_old_address(here, there, monkeypatch, corrected):
    async with serving(there.app, tls=there.files) as port, serving(there.app, tls=there.files) as third:
        await _listening(port)
        await _paired(here, there)
        real = yaml_patch.set_entry_scalars
        monkeypatch.setattr(yaml_patch, "set_entry_scalars", lambda *a: (_ for _ in ()).throw(OSError("no space left")))
        _refused(await here.pair(code=there.code(), port=port), 500, "not_saved")
        _refused(await here.finish(SERIAL), 500, "not_saved")            # and again
        monkeypatch.setattr(yaml_patch, "set_entry_scalars", real)
        if corrected:
            here.config.write_text(here.config.read_text().replace(f"port: {there.port}\n", f"port: {third}\n"))
        await here.reload()
        await until(lambda: here.device("cellar").link is LinkState.CONNECTED)
        expected = third if corrected else port
        assert (await here.finish(SERIAL)).json()["port"] == expected
        assert f"port: {expected}\n" in here.config.read_text(encoding="utf-8") and not remote_pair._unwritten


async def test_an_entry_a_person_wrote_after_a_failed_append_stays(here, there, monkeypatch):
    real = yaml_patch.append_list_entries
    monkeypatch.setattr(yaml_patch, "append_list_entries", lambda *a: (_ for _ in ()).throw(OSError("no space left")))
    _refused(await here.pair(code=there.code()), 500, "not_saved")
    monkeypatch.setattr(yaml_patch, "append_list_entries", real)
    here.config.write_text(HEAD + "remote_devices:\n" + _yaml(1) + TAIL, encoding="utf-8")
    before = here.config.read_text(encoding="utf-8")
    assert (await here.finish(SERIAL)).json()["port"] == 1
    assert here.config.read_text(encoding="utf-8") == before


async def test_a_reload_during_the_pairing_does_not_undo_it(here, there, monkeypatch):
    old = await _paired(here, there)
    real = remote_pair._look

    async def reloading(*args):
        found = await real(*args)
        await here.reload()
        assert here.device("cellar") is old                             # the key in use is the stored one yet
        return found

    monkeypatch.setattr(remote_pair, "_look", reloading)
    assert (await here.pair(code=there.code())).status_code == 200
    await until(lambda: here.device("cellar").link is LinkState.CONNECTED)
    assert here.device("cellar") is not old
    assert {client.key_id for client in there.peer.bus.native.clients} == {key.id for key in there.made()}


async def test_a_reload_right_after_the_key_is_stored_does_not_keep_the_old_address(here, there, monkeypatch):
    await _paired(here, there)
    real = remote_pair._configure

    async def reloaded_first(*args, **kwargs):
        await here.reload()
        await until(lambda: here.device("cellar").link is LinkState.CONNECTED)   # with the new key, at the old address
        return await real(*args, **kwargs)

    monkeypatch.setattr(remote_pair, "_configure", reloaded_first)
    async with serving(there.app, tls=there.files) as port:
        await _listening(port)
        assert (await here.pair(code=there.code(), port=port)).json()["port"] == port
        assert f"port: {port}\n" in here.config.read_text(encoding="utf-8")


@pytest.mark.parametrize("device_id", ["blk_test01", "BLKTEST01"])
async def test_one_configured_over_mqtt_is_left_as_it_is(here, there, device_id):
    here.config.write_text(HEAD + f"remote_devices:\n- id: {device_id}\n  name: Cellar\n  protocol: mqtt\n" + TAIL,
                           encoding="utf-8")
    before = here.config.read_text(encoding="utf-8")
    body = _refused(await here.pair(code=there.code()), 409, "configured_over_mqtt")
    assert (body["id"], body["serial"]) == (device_id, SERIAL)
    assert here.config.read_text(encoding="utf-8") == before and here.store.get(SERIAL).key["secret"]
    here.manager.reload_config.assert_not_awaited()
    # The entry taken out, no other code is needed.
    here.config.write_text(HEAD + TAIL, encoding="utf-8")
    assert (await here.finish(SERIAL)).status_code == 200


async def test_a_neighbour_still_starting_does_not_replace_a_fuller_list(here, there, monkeypatch):
    fuller = there.peer.store.get(SERIAL)
    fuller.catalogue = {"outputs": [{"id": "fuller"}]}
    here.store.put(fuller)
    monkeypatch.setattr(there.peer.bus.native, "ready", False)
    assert (await here.pair(code=there.code())).status_code == 200
    assert here.store.get(SERIAL).catalogue == {"outputs": [{"id": "fuller"}]}


# ── the address in the file ──────────────────────────────────────────────


@pytest.mark.parametrize(("before", "after"), [
    ("s:\n- b: {h: a, p: 1, s: x}  # c\n- b: {h: a}\n", "s:\n- b: {h: new, p: 9, s: x}  # c\n- b: {h: a}\n"),
    ("s:\n- b: {h: a}\nt: 1", "s:\n- b: {h: new, p: 9}\nt: 1"),
    ("s:\n  - b:\n      h: \"ż\"  # mine\n      s: x\n", "s:\n  - b:\n      h: new  # mine\n      s: x\n      p: 9\n"),
    ("s:\r\n- b:\r\n    h: a\r\nt: ł\r\n", "s:\r\n- b:\r\n    h: new\r\n    p: 9\r\nt: ł\r\n"),
    ("s:\n- b:\n    s: x\n    h: !secret where\n    p: 1", "s:\n- b:\n    s: x\n    h: new\n    p: 9"),
    ("s:\n- b:\n    h:\n    p: ~  # none\n", "s:\n- b:\n    h: new\n    p: 9  # none\n"),
    ("s:\n- b:\n    s: x", "s:\n- b:\n    s: x\n    h: new\n    p: 9"),
])
def test_a_scalar_of_one_entry_is_changed_and_nothing_else(tmp_path, before, after):
    file = tmp_path / "config.yaml"
    file.write_bytes(before.encode())
    yaml_patch.set_entry_scalars(file, "s", 0, "b", {"h": "new", "p": 9})
    assert file.read_bytes() == after.encode()
    file.write_text("s: !include s.yaml\n", encoding="utf-8")
    (tmp_path / "s.yaml").write_text("# x\n- b:\n    h: a\n    p: 1\n", encoding="utf-8")
    yaml_patch.set_entry_scalars(file, "s", 0, "b", {"h": "1e5", "p": 9})
    assert file.read_text(encoding="utf-8") == "s: !include s.yaml\n"
    assert yaml.safe_load((tmp_path / "s.yaml").read_text(encoding="utf-8")) == [{"b": {"h": "1e5", "p": 9}}]


@pytest.mark.parametrize("text", ["s: 5\n", "s: []\n", "s:\n- b: 1\n", "s:\n- b: {h: [1]}\n", "t: 1\n", "s:\n- !include x.yaml\n",
                                  "a: &h a\ns:\n- b: {h: *h}\n", "s:\n- b: {h: &h a}\n- b: {h: *h}\n"])
def test_what_cannot_be_changed_so_is_left_and_said(tmp_path, text):
    file = tmp_path / "config.yaml"
    file.write_text(text, encoding="utf-8")
    with pytest.raises(yaml_patch.YamlPatchError):
        yaml_patch.set_entry_scalars(file, "s", 0, "b", {"h": "new"})
    assert file.read_text(encoding="utf-8") == text


# ── what there is ────────────────────────────────────────────────────────


async def test_a_scan_lists_each_controller_once_and_says_what_is_known_of_it(here, there, monkeypatch):
    def found(serial, host, **more):
        return FoundController(**{"serial": serial, "name": "N", "host": host, "port": 8443, "device_type": "32x10a",
                                  "api": True, "https": True} | more)

    asked = []

    async def browse(timeout=3.0, own_serials=()):
        asked.append(set(own_serials))
        return [found("BLKTEST01", "10.0.0.4", api=False), found("blk_test01", "10.0.0.5"), found("blk_m", "10.0.0.6"),
                found("blk_new", "10.0.0.7", https=False)]

    monkeypatch.setattr(remote_pair, "browse", browse)
    await _paired(here, there)
    with here.config.open("a", encoding="utf-8") as file:
        file.write("")
    here.config.write_text(here.config.read_text(encoding="utf-8").replace(
        "# lamps", "- id: BLK_M\n  name: M\n  protocol: mqtt\n# lamps"), encoding="utf-8")
    await here.reload()
    reply = await here.client.get("/api/remote-devices/scan-boneio")
    assert reply.status_code == 200, reply.text
    assert asked == [{"blk_here"}]
    assert reply.json() == {"devices": [
        {"serial": SERIAL, "name": "N", "host": "10.0.0.5", "port": 8443, "device_type": "32x10a", "api": True,
         "https": True, "configured": True, "over_mqtt": None, "paired": True,
         "addresses": [{"host": "10.0.0.5", "port": 8443}, {"host": "10.0.0.4", "port": 8443}]},
        {"serial": "blk_m", "name": "N", "host": "10.0.0.6", "port": 8443, "device_type": "32x10a", "api": True,
         "https": True, "configured": False, "over_mqtt": "BLK_M", "paired": False},
        {"serial": "blk_new", "name": "N", "host": "10.0.0.7", "port": 8443, "device_type": "32x10a", "api": True,
         "https": False, "configured": False, "over_mqtt": None, "paired": False},
    ]}


async def test_the_links_say_how_each_controller_is_reached(here, there, monkeypatch):
    assert (await here.client.get("/api/remote-devices/boneio-links")).json() == {"links": []}
    monkeypatch.setattr(boneio_api, "browse", AsyncMock(return_value=[
        FoundController(SERIAL, "Cellar", "127.0.0.1", there.port, "32x10a", True, True)]))
    await _paired(here, there, port=1)
    [link] = (await here.client.get("/api/remote-devices/boneio-links")).json()["links"]
    since = link.pop("since")
    assert link == {"id": "cellar", "serial": SERIAL, "link": "connected",
                    "address": {"host": "127.0.0.1", "port": there.port}}
    assert since == here.device("cellar").since.isoformat(timespec="seconds") and since.endswith("+00:00")
    await here.pair(code=there.code())
    await until(lambda: here.device("cellar").link is LinkState.CONNECTED)
    [link] = (await here.client.get("/api/remote-devices/boneio-links")).json()["links"]
    assert link["address"] is None


async def test_the_lists_for_a_picker_come_from_the_store_while_it_is_away(here, there):
    device = await _paired(here, there)
    await until(lambda: here.store.get(SERIAL).catalogue.get("outputs"))

    async def lists():
        [listed] = [d for d in (await here.client.get("/api/remote-devices/all")).json()["devices"] if d["id"] == "cellar"]
        outputs = (await here.client.get("/api/remote-devices/cellar/outputs")).json()
        covers = (await here.client.get("/api/remote-devices/cellar/covers")).json()
        assert outputs == {"outputs": listed["outputs"], "link": listed["link"]}
        assert covers == {"covers": listed["covers"], "link": listed["link"]}
        return listed

    live = await lists()
    assert live["link"] == "connected"
    assert {"id", "name", "type"} <= live["outputs"][0].keys() and {"id", "name", "kind"} <= live["covers"][0].keys()
    assert {i["mode"] for i in live["inputs"]} == {"event", "binary_sensor"}
    await device.disconnect()
    assert await lists() == live | {"link": "offline"}
    assert "serial" not in live                                          # a viewer reads this too


async def test_no_answer_to_an_agent_holds_a_key_an_authority_or_a_code(here, there, monkeypatch):
    monkeypatch.setattr(remote_pair, "browse", AsyncMock(return_value=[]))
    for scan in ("scan_esphome_network", "scan_wled_network"):
        monkeypatch.setattr(remote_devices, scan, AsyncMock(return_value={"devices": []}))
    here.manager.canopen = None
    code = there.code()
    assert (await here.pair(code=code)).status_code == 200
    await until(lambda: here.device().link is LinkState.CONNECTED)
    request = SimpleNamespace(state=SimpleNamespace(api_key=SimpleNamespace(scope=KeyScope.WRITE)))
    found = await mcp._discover(request, {"scan_network": True})
    [neighbour] = found["boneio_over_api"]
    assert (neighbour["serial"], neighbour["link"]) == (SERIAL, "connected") and neighbour["outputs"]
    told = json.dumps([found, await mcp._get_config(request, {"section": "remote_devices"})], default=str)
    paired = here.store.get(SERIAL)
    for secret in (paired.key["secret"], paired.key["id"], code[3:], "BEGIN CERTIFICATE", paired.ca.splitlines()[1]):
        assert secret not in told


# ── who may ──────────────────────────────────────────────────────────────


def test_only_an_administrator_with_a_recent_password_pairs():
    pair, scan, links = (f"/api/remote-devices/{name}" for name in ("pair-boneio", "scan-boneio", "boneio-links"))
    assert policy.requires_recent_auth("POST", pair)
    assert all(policy.required_role(*asked) is Role.ADMIN for asked in (("POST", pair), ("GET", scan), ("GET", links)))
    for scope in KeyScope:
        assert not policy.key_allows(scope, "POST", pair) and not policy.key_allows(scope, "GET", links)
    assert [s for s in KeyScope if policy.key_allows(s, "GET", scan)] == [KeyScope.READ, KeyScope.PROPOSE, KeyScope.WRITE]


def test_no_device_id_swallows_the_routes(native_client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(remote_pair, "browse", AsyncMock(return_value=[]))
    admin = native_client.panel.admin
    assert native_client.tc.get("/api/remote-devices/scan-boneio", headers=admin).json() == {"devices": []}
    assert native_client.tc.get("/api/remote-devices/boneio-links", headers=admin).json() == {"links": []}
    viewer = native_client.panel.viewer
    assert native_client.tc.get("/api/remote-devices/boneio-links", headers=viewer).status_code == 403


def test_the_client_library_is_not_imported_with_the_routes():
    code = ("import sys\nfrom unittest.mock import MagicMock\n"
            "sys.modules['gpiod'] = sys.modules['gpiod.line'] = MagicMock()\n"
            "import boneio.webui.routes.remote_pair, boneio.webui.routes.mcp, boneio.webui.routes.remote_devices\n"
            "assert not {'aioboneio', 'aiohttp'} & set(sys.modules)")
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)

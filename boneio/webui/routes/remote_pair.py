"""Pairing with another boneIO Black over its native API, and what there is to pair with.

A person takes a code from the other controller's panel; this one spends it on
a key there and adds the device to ``remote_devices``.

Invariants:

- the code goes only to who the certificate authority was read from and checked
  with, and never to this controller itself;
- the code works once. The key it made is stored before the configuration is
  touched, so whatever fails from then on is finished with the serial alone.
  While the key is not stored, as the serial is only told on the first
  connection, it is kept in memory for ``KEEP_SECONDS`` and used when the same
  code is sent again;
- the key goes only to who has the authority the code was bound to. Where a host
  name is what is trusted, that is the address the code was sent to and no other:
  anybody has a certificate for a name of their own;
- what the other controller says it is, is checked before it is stored or told;
- one pairing runs at a time;
- neither the code, the key nor the authority is in an answer, a log line, an
  error's text or a security event. The request is therefore not described by
  a parameter: the framework's own answer to a wrong one repeats it.

``aioboneio`` and ``aiohttp`` are imported by the first pairing, not with this
module.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import ipaddress
import logging
import re
import ssl
from dataclasses import dataclass, field
from importlib import import_module
from typing import TYPE_CHECKING, Any, cast

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from boneio.core.auth.api_keys import KeyScope
from boneio.core.config import yaml_patch
from boneio.core.config.write_lock import CONFIG_WRITE_LOCK
from boneio.core.config.yaml_util import load_yaml_file
from boneio.core.net.mdns import browse
from boneio.core.remote.base import RemoteDeviceProtocol
from boneio.core.remote.controller_store import ControllerStore, ControllerStoreError, PairedController
from boneio.core.security import certificate as certs
from boneio.core.utils.naming import is_serial, serial_key
from boneio.webui import security_events
from boneio.webui.routes import config_core, remote_add
from boneio.webui.routes import proposals as proposal_routes

if TYPE_CHECKING:
    from aioboneio import BoneIOError, Client, Key, PairingOffer

_LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix="/api/remote-devices", tags=["remote_devices"])

SECTION = remote_add.SECTION
#: Seconds the first connection with a new key may take.
CONNECT_SECONDS = 10
#: Seconds a key that could not be stored is kept for the same code to be sent again.
KEEP_SECONDS = 600
#: Most such keys at a time; the oldest goes.
MAX_KEPT = 4

_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOST = re.compile(rf"(?=.{{1,253}}\Z){_LABEL}(?:\.{_LABEL})*")
#: Status and text of each reason the other controller, or the way there, gives.
_REASONS = {
    "wrong_code": (422, "The other controller refused the code. Check it, or take a new one there."),
    "no_pairing_code": (409, "The other controller has no pairing code to compare with: none was issued, or it expired or "
                             "was used. Take a new one there."),
    "api_off": (409, "Nothing serves the native API at that address. Turn it on in the other controller's panel."),
    "unreachable": (502, "No boneIO Black answered at that address."),
    "certificate": (502, "The certificate at that address does not prove that it is the controller that issued the "
                         "code, so nothing was trusted. One with a certificate of its own is paired by the host name "
                         "that is for."),
    "rate_limited": (429, "The other controller refuses more attempts for now."),
    "full": (409, "The other controller serves as many clients of its native API as it can."),
    "version": (409, "The versions of the two controllers do not fit. Update the older one."),
    "not_ready": (409, "The other controller has no certificate yet. Try again in a minute."),
    "key_refused": (409, "The other controller refused the key it had just made. Take a new code there."),
}
_AGAIN = " The code was used, but the key is kept: send the same code again within ten minutes."


@dataclass(frozen=True, slots=True)
class _Spent:
    """A key made with a code and not stored yet."""

    offer: PairingOffer = field(repr=False)
    key: Key = field(repr=False)
    #: Forgets it.
    ending: asyncio.TimerHandle = field(repr=False)


_pairing = asyncio.Lock()
#: SHA-256 of the code -> the key it made.
_spent: dict[bytes, _Spent] = {}
#: Serials (``serial_key``) paired whose entry may not have the new address yet -> the one it had; None if not read.
_unwritten: dict[str, tuple[Any, Any] | None] = {}


def _keep(code: bytes, offer: PairingOffer, key: Key) -> _Spent:
    ending = asyncio.get_running_loop().call_later(KEEP_SECONDS, _forget, code)
    spent = _spent[code] = _Spent(offer, key, ending)
    if len(_spent) > MAX_KEPT:
        _forget(next(iter(_spent)))
    return spent


def _forget(code: bytes) -> None:
    if (spent := _spent.pop(code, None)) is not None:
        spent.ending.cancel()


class PairRequest(BaseModel):
    """``host``, ``port`` and ``code``, or the ``serial`` of a controller whose key is stored."""

    host: str | None = None
    port: int = Field(8443, ge=1, le=65535)
    code: str | None = None
    name: str | None = Field(None, max_length=64)
    serial: str | None = None


class Refused(Exception):
    """What a request is answered with instead of done; ``more`` goes beside ``code`` and ``detail``."""

    def __init__(self, status: int, code: str, detail: str, **more: Any) -> None:
        super().__init__(code)
        self.status = status
        self.body = {"code": code, "detail": detail, **more}


def _store() -> ControllerStore:
    return config_core._get_app_state().manager.remote_devices.controllers


# ── the configuration ────────────────────────────────────────────────────


def neighbour_entry(entries: list, serial: str) -> dict | None:
    """The entry of ``remote_devices`` that reaches the controller of this serial over its native API."""
    return next((
        entry for entry in entries
        if isinstance(entry, dict) and entry.get("protocol") == "boneio_api"
        and serial_key(str((entry.get("boneio_api") or {}).get("serial"))) == serial_key(serial)
    ), None)


def _mqtt_id(entries: list, serial: str) -> str | None:
    """The id of the entry that reaches it over MQTT: its id is the serial its topics are under."""
    return next((
        str(entry["id"]) for entry in entries
        if isinstance(entry, dict) and entry.get("protocol") == "mqtt"
        and entry.get("device_type", "boneio_black") == "boneio_black"
        and serial_key(str(entry.get("id"))) == serial_key(serial)
    ), None)


def _entries(config_file: str) -> list:
    return (load_yaml_file(config_file) or {}).get(SECTION) or []


def _repoint(config_file: str, paired: PairedController) -> tuple[dict | None, list]:
    """Put the address of the pairing in the controller's entry, if it has one; that entry, and all there are.

    Only while that was not done since the pairing (``_unwritten``), nor the entry's address changed by a person.
    """
    serial = serial_key(paired.serial)
    with CONFIG_WRITE_LOCK:
        entries = _entries(config_file)
        entry = neighbour_entry(entries, paired.serial)
        if entry is not None and serial in _unwritten:
            now = {"port": 8443, **entry["boneio_api"]}
            at = (now.get("host"), now["port"])
            if _unwritten[serial] in (None, at):
                _unwritten[serial] = at
                changed = {key: value for key, value in (("host", paired.host), ("port", paired.port)) if now.get(key) != value}
                if changed:
                    index = next(i for i, other in enumerate(entries) if other is entry)
                    yaml_patch.set_entry_scalars(config_file, SECTION, index, "boneio_api", changed)
                    config_core.invalidate_config_cache()
                    entry["boneio_api"] |= changed
        _unwritten.pop(serial, None)
        return entry, entries


async def _configure(paired: PairedController, name: str | None, request: Request) -> dict:
    """Make the configuration reach the paired controller, and apply it.

    The key is stored: whatever is refused here is finished with the serial.
    A device already there is replaced by the reload if its key is not the stored one.
    """
    config_file = config_core._get_app_state().yaml_config_file
    try:
        entry, entries = await asyncio.to_thread(_repoint, config_file, paired)
    except Exception as err:  # noqa: BLE001 - say why, as a section save does
        raise _not_saved(paired, err) from err
    if entry is not None:
        running = _running(entry)
        _applied(paired, entry, running, await config_core.reload_after_save([SECTION], request))
        at = entry["boneio_api"]
        return {"saved": True, "repaired": True, "id": str(entry.get("id")), "name": entry.get("name"),
                "serial": paired.serial, "host": at.get("host"), "port": at.get("port") or 8443}
    if (mqtt := _mqtt_id(entries, paired.serial)) is not None:
        raise Refused(
            409, "configured_over_mqtt",
            f"This controller is configured already, over MQTT, as '{mqtt}'. The pairing is kept and nothing was "
            "changed. Keep that device, or remove it and add this one again: no new code is needed.",
            id=mqtt, serial=paired.serial,
        )
    taken = {str(other.get("id")) for other in entries if isinstance(other, dict)}
    base = remote_add._slug(paired.serial)
    entry = {
        "id": next(i for i in (base, *(f"{base}_{n}" for n in range(2, len(taken) + 3))) if i not in taken),
        "name": name or paired.name or f"boneIO Black {paired.serial}",
        "protocol": "boneio_api",
        "device_type": "boneio_black",
        "boneio_api": {"host": paired.host, "port": paired.port, "serial": paired.serial},
    }
    try:
        shown = copy.deepcopy(await proposal_routes._current(SECTION) or [])
        saved = await remote_add._save_or_propose(
            {SECTION: (shown, [entry])}, "", request, "The new device would not save")
    except HTTPException as err:
        try:
            written = neighbour_entry(await asyncio.to_thread(_entries, config_file), paired.serial) is not None
        except Exception:  # noqa: BLE001 - the first reason is the one to tell
            written = False
        raise (_not_applied if written else _not_saved)(paired, err) from err
    _applied(paired, entry, None, saved.get("not_applied") or [])
    return {"saved": True, "repaired": False, "id": entry["id"], "name": entry["name"],
            "serial": paired.serial, "host": paired.host, "port": paired.port}


def _why(err: Exception) -> str:
    detail = err.detail if isinstance(err, HTTPException) else str(err)
    if isinstance(detail, dict):
        return "; ".join(map(str, detail.get("errors") or [detail.get("message")]))
    return str(detail)


def _not_saved(paired: PairedController, err: Exception) -> Refused:
    return Refused(500, "not_saved", "The controllers are paired, but the configuration could not be changed: "
                    f"{_why(err)}. Try again: no new code is needed.", serial=paired.serial)


def _running(entry: dict) -> Any:
    """The device that runs under the entry's id, or None."""
    return config_core._get_app_state().manager.remote_devices.get_device(str(entry.get("id")))


def _applied(paired: PairedController, entry: dict, before: Any, not_applied: list[dict]) -> None:
    """Refused unless the paired controller's device runs as its entry says.

    Another device that cannot work, or an input or output that the reload
    rebuilds, is no matter of this pairing. ``before`` is the device that ran
    before the reload: kept, it has to use the stored key.
    """
    why = [failed["error"] for failed in not_applied if failed["section"] == SECTION]
    if not why:
        return
    at, now = entry["boneio_api"], _running(entry)
    if (
        getattr(now, "protocol", None) is RemoteDeviceProtocol.BONEIO_API
        and now.is_at(at.get("host"), at.get("port") or 8443, str(at.get("serial")))
        and (now is not before or now.goes_on)
    ):
        _LOGGER.warning("%s is paired; not all remote devices were loaded: %s", paired.serial, "; ".join(why))
        return
    raise _not_applied(paired, Exception("; ".join(why)))


def _not_applied(paired: PairedController, err: Exception) -> Refused:
    return Refused(500, "not_applied", "The controllers are paired and the configuration is saved, but it could not be "
                    f"loaded: {_why(err)}. Restart boneIO.", serial=paired.serial)


# ── the other controller ─────────────────────────────────────────────────


def checked_host(text: str | None) -> str:
    """An IPv4 address or a host name; the last label of a name is not a number."""
    host = (text or "").strip()
    try:
        if not _HOST.fullmatch(host):
            raise ValueError
        if host.rpartition(".")[2].isdigit():
            ipaddress.IPv4Address(host)
    except ValueError:
        raise Refused(422, "invalid_address", "Give the other controller's IPv4 address or host name alone, such as "
                       "192.168.1.50 or black.local.") from None
    return host


def _not_a_controller_code() -> Refused:
    return Refused(
        422, "not_a_controller_code",
        "That is not a pairing code for another controller, which starts with BB-. A code that starts with HA- is for "
        "Home Assistant. If the other controller shows only those, its application is older: update it first.",
    )


def _controller_code(text: str) -> str:
    """The code without its prefix, which says what it is for."""
    # Nothing of the native API is loaded while it is off here.
    from boneio.core.native_api.pairing_code import PREFIXES

    chars = "".join(text.split()).replace("-", "")
    if len(chars) != 18 or chars[:2].upper() != PREFIXES[KeyScope.CONTROLLER]:
        raise _not_a_controller_code()
    return chars[2:]


def _own_authority() -> bytes | None:
    """This controller's certificate authority as DER, or None. Asks the root helper: in a thread."""
    pem = certs.root_ca()
    try:
        return pem and x509.load_pem_x509_certificate(pem).public_bytes(serialization.Encoding.DER)
    except ValueError:
        return None


def _this_controller() -> Refused:
    return Refused(409, "this_controller", "That is the address of this controller. Give that of the other one.")


def _reason(error: BoneIOError) -> str:
    """The code of ``_REASONS`` for what pairing or connecting ended with."""
    import aioboneio

    from boneio.core.remote.boneio_api import LinkState, link_after

    for kind, code in (
        (aioboneio.WrongCode, "wrong_code"),
        (aioboneio.NoPairingCode, "no_pairing_code"),
        (aioboneio.NotEnabled, "api_off"),
        (aioboneio.PairingNotSupported, "version"),
        (aioboneio.PairingError, "certificate"),
        (aioboneio.RateLimited, "rate_limited"),
        (aioboneio.NotReady, "not_ready"),
    ):
        if isinstance(error, kind):
            return code
    return {
        LinkState.PAIR_AGAIN: "key_refused",
        LinkState.VERSION: "version",
        LinkState.CERTIFICATE_CHANGED: "certificate",
        LinkState.API_OFF: "api_off",
        LinkState.FULL: "full",
    }.get(link_after(error), "unreachable")


async def _look(session: Any, host: str, port: int, spent: _Spent) -> tuple[Client, bool]:
    """Connect once with the new key: the client, stopped, with who answered and what it has, and whether that is all."""
    import aioboneio

    client = aioboneio.Client(session, host, spent.key, tls=spent.offer.tls, port=port)
    try:
        async with asyncio.timeout(CONNECT_SECONDS):
            await client.start()
        ready = client.ready
    except TimeoutError:
        raise aioboneio.CannotConnect("no answer in time") from None
    finally:
        await client.stop()
    return client, ready


async def _pair(host: str, port: int, code: str) -> PairedController:
    """Spend the code on a key, or take the one it was spent on before, and store it."""
    # Seconds of module-level work: off the event loop.
    boneio_api = await asyncio.to_thread(import_module, "boneio.core.remote.boneio_api")
    import aioboneio
    import aiohttp

    try:
        kept = hashlib.sha256(aioboneio.normalize_code(code)).digest()
    except ValueError:
        raise _not_a_controller_code() from None
    spent = _spent.get(kept)
    if spent is not None and spent.offer.ca is None and (
        (host.lower(), port) != (spent.offer.host.lower(), spent.offer.port)
    ):
        at = f"{spent.offer.host}:{spent.offer.port}"
        raise Refused(
            409, "other_address",
            f"This code was used at {at} and its key is good only there, as that controller is known by its host name. "
            f"Try again with {at}, or take a new code.",
            key_kept=True, host=spent.offer.host, port=spent.offer.port,
        )
    helper = config_core._get_app_state().manager.config_helper
    try:
        async with aiohttp.ClientSession() as session:
            if spent is None:
                offer = await aioboneio.fetch_pairing(session, host, port)
                if offer.ca is not None and offer.ca == await asyncio.to_thread(_own_authority):
                    raise _this_controller()
                own_name = security_events.clean_username(helper.name or "") or helper.serial_number
                key = await aioboneio.pair_with_code(session, offer, code, name=own_name)
                spent = _keep(kept, offer, key)
            client, ready = await _look(session, host, port, spent)
    except aioboneio.BoneIOError as err:
        reason = _reason(err)
        status, detail = _REASONS[reason]
        if reason == "key_refused":
            _forget(kept)
        more: dict[str, Any] = {}
        if kept in _spent:
            more, detail = {"key_kept": True}, detail + _AGAIN
        if isinstance(err, aioboneio.RateLimited):
            more["retry_after"] = round(err.retry_after or 60)
        _LOGGER.warning("Could not pair with a boneIO Black at %s:%s: %s", host, port, reason)
        raise Refused(status, reason, detail, **more) from None
    hello, offer = cast(Any, client.hello), spent.offer
    if not is_serial(hello.serial):
        _forget(kept)
        _LOGGER.warning("The controller at %s:%s has a serial that is none; not paired", host, port)
        raise Refused(502, "invalid_serial", "What answered there gives a serial number no boneIO Black has, so nothing "
                      "was stored.")
    if serial_key(hello.serial) in {serial_key(serial) for serial in config_core._controller_serials()}:
        _forget(kept)
        raise _this_controller()
    before = await asyncio.to_thread(_store().get, hello.serial)
    paired = PairedController(
        serial=hello.serial,
        trust=offer.trust,
        ca=ssl.DER_cert_to_PEM_cert(offer.ca) if offer.ca is not None else None,
        key=spent.key.to_dict(),
        # One still starting tells less than it has.
        catalogue=boneio_api.catalogue_of(client) if ready or before is None else before.catalogue,
        host=host,
        port=port,
        name=security_events.clean_username(hello.name) or None,
    )
    try:
        await asyncio.to_thread(_store().put, paired)
    except ControllerStoreError as err:
        # Kept from now on, as the first time may be over.
        _forget(kept)
        _keep(kept, offer, spent.key)
        raise Refused(500, "not_stored", f"The key could not be stored: {err}.{_AGAIN}", key_kept=True) from err
    _forget(kept)
    _unwritten[serial_key(paired.serial)] = None
    return paired


@router.post("/pair-boneio")
async def pair_boneio(request: Request) -> JSONResponse:
    """Pair with another boneIO Black by the code its panel shows, and add it to ``remote_devices``.

    ``{host, port, code, name}`` pairs. One configured already gets the new key
    and address and stays as it is otherwise. ``{serial, name}`` adds one whose
    key is stored, at the address it was paired at. Every refusal is
    ``{code, detail}``; with ``key_kept`` the same request may be sent again,
    and with ``serial`` that alone finishes it.
    """
    try:
        try:
            body = PairRequest.model_validate_json(await request.body())
        except ValidationError as err:
            wrong = ", ".join(sorted({str(e["loc"][0]) for e in err.errors(include_input=False) if e["loc"]}))
            raise Refused(422, "invalid_request", f"Not a pairing request: {wrong or 'it is not JSON'}.") from None
        if body.code is None and body.serial is None:
            raise Refused(422, "invalid_request", "Give the other controller's address and its pairing code.")
        if _pairing.locked():
            raise Refused(409, "busy", "Another pairing is under way. Wait for it to end.")
        async with _pairing:
            if body.code is None:
                paired = await asyncio.to_thread(_store().get, cast(str, body.serial))
                if paired is None or paired.host is None or paired.port is None:
                    raise Refused(404, "not_paired", "That controller is not paired. Take a pairing code there.")
            else:
                code = _controller_code(body.code)
                paired = await _pair(checked_host(body.host), body.port, code)
                security_events.emit(
                    "remote_controller_paired",
                    username=getattr(request.state, "user", None) or "",
                    client=request.client.host if request.client else None,
                    where=f"'{paired.name or paired.serial}' ({paired.serial})",
                )
            name = security_events.clean_username(body.name or "") or None
            return JSONResponse(await _configure(paired, name, request))
    except Refused as err:
        headers = {"Retry-After": str(err.body["retry_after"])} if "retry_after" in err.body else None
        return JSONResponse(err.body, status_code=err.status, headers=headers)


# ── what there is ────────────────────────────────────────────────────────


@router.get("/scan-boneio")
async def scan_boneio() -> dict[str, list[dict[str, Any]]]:
    """The other controllers that announce themselves on the network, one row each; takes 3 seconds.

    ``configured`` with an entry over the native API, ``over_mqtt`` the id of
    one over MQTT, ``paired`` when a key is stored. ``addresses`` is there when
    it was seen at more than one, the likeliest first.
    """
    seen: dict[str, list] = {}
    for found in await browse(own_serials=config_core._controller_serials()):
        seen.setdefault(serial_key(found.serial), []).append(found)
    entries = await proposal_routes._current(SECTION) or []
    store = _store()
    rows = []
    for serial, at in seen.items():
        at.sort(key=lambda found: not (found.api and found.https))
        first = at[0]
        rows.append({
            "serial": first.serial, "name": first.name, "host": first.host, "port": first.port,
            "device_type": first.device_type, "api": first.api, "https": first.https,
            "configured": neighbour_entry(entries, serial) is not None,
            "over_mqtt": _mqtt_id(entries, serial),
            "paired": await asyncio.to_thread(store.get, serial) is not None,
            **({"addresses": [{"host": found.host, "port": found.port} for found in at]} if len(at) > 1 else {}),
        })
    return {"devices": rows}


@router.get("/boneio-links")
async def boneio_links() -> dict[str, list[dict[str, Any]]]:
    """How each controller over the native API is reached: ``link``, since when, and ``address`` if not the configured one."""
    links = []
    for device in config_core._get_app_state().manager.remote_devices.get_all_devices().values():
        if device.protocol != RemoteDeviceProtocol.BONEIO_API:
            continue
        neighbour = cast(Any, device)
        followed = neighbour.followed
        links.append({
            "id": device.id,
            "serial": neighbour.serial,
            "link": neighbour.link.value,
            "since": neighbour.since.isoformat(timespec="seconds"),
            "address": {"host": followed[0], "port": followed[1]} if followed else None,
        })
    return {"links": links}

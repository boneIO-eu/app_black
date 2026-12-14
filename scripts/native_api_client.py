#!/usr/bin/env python3
"""Try a boneIO Black's native API: pair, what it holds, what it says, one command, a new key, areas.

``pair`` makes a key of the kind ``integration`` with an administrator's login
and saves the controller's authority; the password is asked for, never taken
from an argument or the environment. Every other command reads the key from
the BONEIO_KEY environment variable, so it stays out of the shell's history::

    python scripts/native_api_client.py --url wss://<controller>:8443/api/native/ws pair --ca-out root.crt
    read -rs BONEIO_KEY && export BONEIO_KEY
    python scripts/native_api_client.py --url wss://<controller>:8443/api/native/ws --cafile root.crt snapshot
    python scripts/native_api_client.py --url wss://<controller>:8443/api/native/ws --cafile root.crt rotate
    python scripts/native_api_client.py --url ws://127.0.0.1:8701/api/native/ws watch --entity <id>
    python scripts/native_api_client.py --url ws://127.0.0.1:8701/api/native/ws command <id> turn_on '{"brightness": 128}'
    python scripts/native_api_client.py --url ws://127.0.0.1:8701/api/native/ws area <device id> "Living room"
    python scripts/native_api_client.py --url ws://127.0.0.1:8701/api/native/ws area <device id> --clear
    python scripts/native_api_client.py --url ws://127.0.0.1:8701/api/native/ws rename-area Salon "Living room"

``--cafile`` is the controller's authority, as ``pair`` saved it.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import getpass
import hashlib
import json
import os
import re
import ssl
import sys
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import aiohttp

#: How long ``command`` waits for the entity's state after the result,
#: ``snapshot`` for ``ready`` and ``rotate`` for its answer.
WAIT_SECONDS = 5.0
PAIRING = "/api/native/pairing"
#: One PEM certificate and nothing else: its base64 body is group 1.
_PEM_CERTIFICATE = re.compile(r"-----BEGIN CERTIFICATE-----([A-Za-z0-9+/=\s]+)-----END CERTIFICATE-----")


def _ssl(args: argparse.Namespace) -> ssl.SSLContext | bool:
    if args.insecure:
        return False
    return ssl.create_default_context(cafile=args.cafile) if args.cafile else True


async def _next(ws: aiohttp.ClientWebSocketResponse, timeout: float | None = None) -> dict[str, Any] | None:
    """The next message, or None when the socket closed (its code printed) or the time ran out."""
    try:
        frame = await ws.receive(timeout)
    except TimeoutError:
        return None
    if frame.type == aiohttp.WSMsgType.TEXT:
        return json.loads(frame.data)
    # The code the controller sent: aiohttp's own close_code turns 1006 when
    # the connection is gone before its answering close frame is written.
    print(f"closed: {frame.data if frame.type == aiohttp.WSMsgType.CLOSE else ws.close_code}")
    return None


def _unknown(entity: dict[str, Any]) -> bool:
    state = entity["state"]
    if entity["platform"] in ("event", "button"):
        return False
    return state is None or all(v is None for k, v in state.items() if k != "attributes")


async def snapshot(ws: aiohttp.ClientWebSocketResponse, hello: dict[str, Any], args: argparse.Namespace) -> None:
    await ws.send_json({"type": "subscribe", "version": 1})
    snap = await _next(ws)
    if snap is None:
        return
    entities = snap["entities"]
    print(f"areas: {len(snap['areas'])}")
    print("devices: " + ", ".join(f"{n} {kind}" for kind, n in sorted(Counter(
        d["kind"] for d in snap["devices"]).items())) + f" ({len(snap['devices'])})")
    print(f"entities: {len(entities)}")
    for platform, n in sorted(Counter(e["platform"] for e in entities).items()):
        print(f"  {platform}: {n}")
    unknown = [e["id"] for e in entities if _unknown(e)]
    unavailable = [e["id"] for e in entities if not e["available"]]
    print(f"unknown state: {len(unknown)}" + (f" {unknown}" if unknown else ""))
    print(f"unavailable: {len(unavailable)}" + (f" {unavailable}" if unavailable else ""))
    if hello["ready"]:
        print("ready: yes")
        return
    deadline = asyncio.get_running_loop().time() + WAIT_SECONDS
    while (left := deadline - asyncio.get_running_loop().time()) > 0:
        message = await _next(ws, left)
        if message is None:
            break
        if message["type"] == "ready":
            print("ready: yes, after the snapshot")
            return
    print(f"ready: not within {WAIT_SECONDS:g} s")


async def watch(ws: aiohttp.ClientWebSocketResponse, hello: dict[str, Any], args: argparse.Namespace) -> None:
    await ws.send_json({"type": "subscribe", "version": 1, "entities": args.entity})
    while (message := await _next(ws)) is not None:
        print(json.dumps(message, ensure_ascii=False), flush=True)


async def command(ws: aiohttp.ClientWebSocketResponse, hello: dict[str, Any], args: argparse.Namespace) -> None:
    # Subscribed to the one entity, so its state comes back.
    await ws.send_json({"type": "subscribe", "version": 1, "entities": [args.id]})
    snap = await _next(ws)
    if snap is None:
        return
    before = next((e["state"] for e in snap["entities"] if e["id"] == args.id), None)
    print(f"before: {json.dumps(before, ensure_ascii=False)}")
    await ws.send_json({"type": "command", "id": 1, "entity": args.id, "command": args.command,
                        "args": json.loads(args.args) if args.args else {}})
    result = state = None
    loop = asyncio.get_running_loop()
    deadline = loop.time() + WAIT_SECONDS
    while (left := deadline - loop.time()) > 0 and not (result and (state or not result["ok"])):
        message = await _next(ws, left)
        if message is None:
            break
        if message["type"] == "result" and message["id"] == 1:
            result = message
            print(f"result: {json.dumps(result)}")
        elif message["type"] == "state" and message["entity"] == args.id and state is None:
            state = message
            print(f"state: {json.dumps(state['state'], ensure_ascii=False)} available={state['available']}")
    if result is None:
        print(f"result: none within {WAIT_SECONDS:g} s")
    elif result["ok"] and state is None:
        print(f"state: none within {WAIT_SECONDS:g} s (unchanged?)")


async def rotate(ws: aiohttp.ClientWebSocketResponse, hello: dict[str, Any], args: argparse.Namespace) -> None:
    await ws.send_json({"type": "rotate_key", "id": 1})
    while (message := await _next(ws, WAIT_SECONDS)) is not None:
        if message["type"] == "result" and message["id"] == 1:
            if not message["ok"]:
                print(f"not renewed: {message['error']}")
                return
            key = message["key"]
            print(f"new key {key['id']}, until {key['expires_at']}; the old one works until this one is "
                  f"first used, so store it before you connect with it. Shown this once:")
            print(key["secret"])
            return
    print(f"no answer within {WAIT_SECONDS:g} s")


async def area(ws: aiohttp.ClientWebSocketResponse, hello: dict[str, Any], args: argparse.Namespace) -> None:
    await _ask(ws, {"type": "set_area", "id": 1, "device": args.device, "area_name": None if args.clear else args.name})


async def rename_area(ws: aiohttp.ClientWebSocketResponse, hello: dict[str, Any], args: argparse.Namespace) -> None:
    await _ask(ws, {"type": "rename_area", "id": 1, "area_name": args.old, "new_name": args.new})


async def rename(ws: aiohttp.ClientWebSocketResponse, hello: dict[str, Any], args: argparse.Namespace) -> None:
    await _ask(ws, {"type": "rename", "id": 1, "device": args.device, "name": args.name})


async def _ask(ws: aiohttp.ClientWebSocketResponse, message: dict[str, Any]) -> None:
    """Send one request and print whether it was done."""
    await ws.send_json(message)
    while (reply := await _next(ws, WAIT_SECONDS)) is not None:
        if reply["type"] == "result" and reply["id"] == message["id"]:
            print("done" if reply["ok"] else f"not done: {reply['error']}")
            return
    print(f"no answer within {WAIT_SECONDS:g} s")


def authority(ca: object) -> bytes:
    """The DER of the one certificate authority a pairing answer's ``ca`` holds.

    ``ca`` is exactly one PEM certificate, with nothing but whitespace around
    it, of a certificate that may sign others. A TLS context trusts every
    certificate it is given while the code names one, so a second one would
    be trusted without the person ever comparing it.

    Raises:
        ValueError: For anything else.
    """
    if not isinstance(ca, str):
        raise ValueError("ca is not a string")
    match = _PEM_CERTIFICATE.fullmatch(ca.strip())
    if match is None:
        raise ValueError("ca is not exactly one PEM certificate")
    der = base64.b64decode("".join(match.group(1).split()), validate=True)
    store = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    try:
        store.load_verify_locations(cadata=der)
    except ssl.SSLError as err:
        raise ValueError(f"ca does not load: {err}") from None
    stats = store.cert_store_stats()
    if stats["x509"] != 1 or stats["x509_ca"] != 1:
        raise ValueError("ca is not exactly one certificate authority")
    return der


def comparison_code(der: bytes) -> str:
    """The code of a certificate authority: the first 80 bits of its SHA-256 fingerprint, in base32."""
    code = base64.b32encode(hashlib.sha256(der).digest()[:10]).decode()
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4))


async def pair(args: argparse.Namespace) -> int:
    """Learn whom to trust, have a person compare the code, and only then send a password.

    The pairing answer comes over a connection nothing vouches for, so on its
    own it proves nothing: it is asked again over a connection checked against
    the authority it named, and the code shown is computed here from that
    authority, not taken from the controller's word.
    """
    url = urlsplit(args.url)
    if url.scheme != "wss":
        print("Pairing needs the controller's wss:// address.", file=sys.stderr)
        return 2
    base = f"https://{url.netloc}"
    async with aiohttp.ClientSession() as session:
        async with session.get(base + PAIRING, ssl=False) as answer:
            if answer.status != 200:
                print(f"pairing refused: HTTP {answer.status} {await answer.text()}", file=sys.stderr)
                return 1
            told = await answer.json()
        der = None
        if told["trust"] == "pinned":
            try:
                der = authority(told["ca"])
            except ValueError as err:
                print(f"The pairing answer is not exactly one certificate authority ({err}); not pairing.",
                      file=sys.stderr)
                return 1
            # The code and the context from the one certificate, so what is trusted is what is compared.
            context = ssl.create_default_context(cadata=der)
            # Reached by its address or .local name, which the authority vouches for.
            context.check_hostname = False
            code = comparison_code(der)
            if told["code"] != code:
                print("The controller's code is not its certificate's; not pairing.", file=sys.stderr)
                return 1
        else:
            context = ssl.create_default_context()
            code = None
        try:
            async with session.get(base + PAIRING, ssl=context) as answer:
                again = await answer.json() if answer.status == 200 else None
        except aiohttp.ClientError as err:
            print(f"The controller's certificate does not check against what it named: {err}", file=sys.stderr)
            return 1
        if again != told:
            print("The controller answered differently once checked; not pairing.", file=sys.stderr)
            return 1
        if code:
            print(f"Comparison code: {code}")
            print("Check that the controller's panel shows the same code.")
        else:
            print("The controller's certificate checks against this computer's trusted authorities.")
        if input("Type yes to go on: ").strip().lower() != "yes":
            return 1
        login = {"username": input("Administrator: "), "password": getpass.getpass("Password: ")}
        async with session.post(base + "/api/login", json=login, ssl=context) as answer:
            if answer.status != 200:
                print(f"login refused: HTTP {answer.status}", file=sys.stderr)
                return 1
            token = (await answer.json())["token"]
        del login
        async with session.post(base + "/api/api-keys", ssl=context, headers={"Authorization": f"Bearer {token}"},
                                json={"name": args.name, "scope": "integration", "days": 365}) as answer:
            if answer.status != 200:
                print(f"no key made: HTTP {answer.status} {await answer.text()}", file=sys.stderr)
                return 1
            made = await answer.json()
    if der is not None:
        Path(args.ca_out).write_text(ssl.DER_cert_to_PEM_cert(der), encoding="utf-8")
        print(f"authority saved to {args.ca_out}")
    print(f"key {made['key']['id']}, until {made['key']['expires_at']}. Shown this once:")
    print(made["secret"])
    return 0


async def run(args: argparse.Namespace) -> int:
    if args.run is None:
        return await pair(args)
    key = os.environ.get("BONEIO_KEY", "")
    if not key:
        print("Set BONEIO_KEY to a key of the kind 'integration'.", file=sys.stderr)
        return 2
    async with aiohttp.ClientSession() as session:
        try:
            ws = await session.ws_connect(args.url, headers={"Authorization": f"Bearer {key}"},
                                          heartbeat=20, ssl=_ssl(args))
        except aiohttp.WSServerHandshakeError as err:
            print(f"refused: HTTP {err.status}", file=sys.stderr)
            return 1
        async with ws:
            hello = await _next(ws)
            if hello is None:
                return 1
            print(f"{hello['name']} {hello['serial']} ({hello['model']} {hello['device_type']}, "
                  f"{hello['app_version']}), protocol {hello['version']}, ready={hello['ready']}")
            await args.run(ws, hello, args)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", required=True, help="ws[s]://<controller>[:port]/api/native/ws")
    trust = parser.add_mutually_exclusive_group()
    trust.add_argument("--cafile", help="the controller's authority, to check its certificate")
    trust.add_argument("--insecure", action="store_true", help="do not check the certificate")
    commands = parser.add_subparsers(required=True)
    commands.add_parser("snapshot", help="what the controller holds").set_defaults(run=snapshot)
    watching = commands.add_parser("watch", help="print every message")
    watching.add_argument("--entity", action="append", help="only this entity (repeatable)")
    watching.set_defaults(run=watch)
    commanding = commands.add_parser("command", help="send one command, print its result and the state")
    commanding.add_argument("id", help="the entity's id")
    commanding.add_argument("command")
    commanding.add_argument("args", nargs="?", help="its args as a JSON object")
    commanding.set_defaults(run=command)
    commands.add_parser("rotate", help="renew the key, print the new one once").set_defaults(run=rotate)
    moving = commands.add_parser("area", help="put a device in an area, made if no area has that name")
    moving.add_argument("device", help="the device's id")
    where = moving.add_mutually_exclusive_group(required=True)
    where.add_argument("name", nargs="?", help="the area's name")
    where.add_argument("--clear", action="store_true", help="put it in no area")
    moving.set_defaults(run=area)
    renaming = commands.add_parser("rename-area", help="give an area another name")
    renaming.add_argument("old", help="its name now")
    renaming.add_argument("new", help="its new name")
    renaming.set_defaults(run=rename_area)
    naming = commands.add_parser("rename", help="give a device another name, if the controller lets a client")
    naming.add_argument("device", help="the device's id")
    naming.add_argument("name", help="its new name")
    naming.set_defaults(run=rename)
    pairing = commands.add_parser("pair", help="make a key with an administrator's login, after comparing the code")
    pairing.add_argument("--ca-out", default="root.crt", help="where to save the controller's authority")
    pairing.add_argument("--name", default="native API client", help="the key's name")
    pairing.set_defaults(run=None)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    try:
        sys.exit(asyncio.run(run(args)))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()

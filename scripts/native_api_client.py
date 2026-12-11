#!/usr/bin/env python3
"""Try a boneIO Black's native API: what it holds, what it says, and one command.

The key, of the kind ``integration``, is read from the BONEIO_KEY environment
variable, never from an argument, so it stays out of the shell's history::

    read -rs BONEIO_KEY && export BONEIO_KEY
    python scripts/native_api_client.py --url wss://<controller>:8443/api/native/ws --cafile root.crt snapshot
    python scripts/native_api_client.py --url ws://127.0.0.1:8701/api/native/ws watch --entity <id>
    python scripts/native_api_client.py --url ws://127.0.0.1:8701/api/native/ws command <id> turn_on '{"brightness": 128}'

``--cafile`` is the controller's authority, from ``GET /api/security/root-ca``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import ssl
import sys
from collections import Counter
from typing import Any

import aiohttp

#: How long ``command`` waits for the entity's state after the result, and
#: ``snapshot`` for ``ready``.
WAIT_SECONDS = 5.0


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
    print(f"closed: {ws.close_code}")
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


async def run(args: argparse.Namespace) -> int:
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


def main() -> None:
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
    args = parser.parse_args()
    try:
        sys.exit(asyncio.run(run(args)))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()

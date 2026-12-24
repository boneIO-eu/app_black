"""mDNS, as ``_boneio._tcp``: announce the panel, find the other controllers.

Lets anything on the LAN - Home Assistant first of all - find a controller
without being told its address. Done through avahi-daemon, which the system
image already runs: it owns the host name, follows address changes and answers
queries in its own process, not in boneIO's event loop. ``avahi-publish`` holds
the announcement for as long as it runs, as the boneio user, no root needed.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import re
import shutil
from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING

from boneio.core.config.models.remote_devices import serial_key

if TYPE_CHECKING:
    from boneio.core.config.config_helper import ConfigHelper

_LOGGER = logging.getLogger(__name__)

SERVICE_TYPE = "_boneio._tcp"
#: How often the announcement is checked against the current panel port and
#: name, and against avahi-publish still running.
RECHECK_SECONDS = 60


def publish_command(config_helper: ConfigHelper) -> list[str] | None:
    """The avahi-publish command line, or None when there is no panel to find.

    Args:
        config_helper: Where the identity and the panel port come from.

    Returns:
        The argv to run, or None.
    """
    if not config_helper.is_web_active:
        return None
    serial = config_helper.real_serial
    command = [
        "avahi-publish",
        "--service",
        # The serial, not the configured name: names repeat on a LAN full of
        # controllers left at the default, and avahi would rename one of them
        # by whichever happened to boot second. Not withheld as it is from
        # anonymous API replies: mDNS stays on the link, where the MAC the
        # serial is made from is already in every ARP reply.
        serial,
        SERVICE_TYPE,
        str(config_helper.web_configuration_port),
        f"serial={serial}",
        f"name={config_helper.name}",
        f"device_type={config_helper.device_type}",
        f"board={config_helper.version}",
        f"proto={config_helper.http_proto}",
        # The serial the controller's topics and entities are named after.
        f"effective_serial={config_helper.serial_number}",
    ]
    # Absent means the controller takes no pairing over its own API.
    if config_helper.native_api_enabled:
        command.append("api=1")
    return command


async def _stop(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        proc.terminate()
    await proc.wait()


async def advertise(config_helper: ConfigHelper) -> None:
    """Keep the announcement in step with the controller until cancelled.

    avahi-publish is started again when what it announces changes, and when it
    has exited - an avahi-daemon restart takes it down with it. Cancelling
    stops it, and avahi sends the goodbye that takes the controller off the
    browsers.

    Args:
        config_helper: Passed to :func:`publish_command` on every check.
    """
    if shutil.which("avahi-publish") is None:
        _LOGGER.info("avahi-publish not installed, not announcing on the LAN")
        return
    proc: asyncio.subprocess.Process | None = None
    published: list[str] | None = None
    try:
        while True:
            wanted = publish_command(config_helper)
            if proc is not None and (wanted != published or proc.returncode is not None):
                if proc.returncode is not None:
                    _LOGGER.warning("avahi-publish exited with %s, starting it again", proc.returncode)
                await _stop(proc)
                proc = None
            if proc is None and wanted is not None:
                try:
                    # stderr is inherited, so avahi's own complaint lands in
                    # the journal next to ours.
                    proc = await asyncio.create_subprocess_exec(
                        *wanted, stdout=asyncio.subprocess.DEVNULL
                    )
                    published = wanted
                    _LOGGER.info("mDNS: announcing %s on port %s", wanted[2], wanted[4])
                except OSError:
                    _LOGGER.warning("Could not start avahi-publish", exc_info=True)
            await asyncio.sleep(RECHECK_SECONDS)
    finally:
        if proc is not None:
            await _stop(proc)


#: Longest name or device type taken from another controller's announcement.
_TEXT_CAP = 64
#: Most output of one search that is read.
_OUTPUT_CAP = 1 << 20
_SERIAL = re.compile(r"[A-Za-z0-9_-]{1,64}")
_TXT_RECORD = re.compile(rb'"((?:\\.|[^"\\])*)"')
_ESCAPE = re.compile(rb"\\(\d{3}|.)")


@dataclass(frozen=True, slots=True)
class FoundController:
    """A controller as it announces itself. Nothing here is proven."""

    serial: str
    name: str
    host: str
    port: int
    device_type: str
    api: bool
    https: bool


def _unescape(raw: bytes) -> str:
    """Undo avahi's escaping: a backslash before a character or a decimal byte."""

    def byte(match: re.Match[bytes]) -> bytes:
        code = match[1]
        if len(code) == 1:
            return code
        return bytes([int(code)]) if int(code) < 256 else b""

    return _ESCAPE.sub(byte, raw).decode("utf-8", "replace")


def _text(value: str) -> str:
    return "".join(char for char in value if char.isprintable())[:_TEXT_CAP]


def _resolved(line: bytes) -> FoundController | None:
    """The controller on one line of ``avahi-browse --parsable``, if it can be used."""
    # =;interface;protocol;name;type;domain;host name;address;port;TXT. Only the
    # TXT records, the last field, may hold a bare semicolon.
    fields = line.split(b";", 9)
    if len(fields) != 10 or fields[0] != b"=" or fields[2] != b"IPv4":
        return None
    records = (_unescape(record).partition("=") for record in _TXT_RECORD.findall(fields[9]))
    txt = {key: value for key, _, value in records}
    serial = txt.get("effective_serial") or txt.get("serial", "")
    try:
        host = str(ipaddress.IPv4Address(fields[7].decode("ascii")))
        port = int(fields[8])
    except ValueError:
        return None
    if not _SERIAL.fullmatch(serial) or not 1 <= port <= 65535:
        return None
    return FoundController(
        serial=serial,
        name=_text(txt.get("name", "")) or serial,
        host=host,
        port=port,
        device_type=_text(txt.get("device_type", "")),
        api=txt.get("api") == "1",
        https=txt.get("proto") == "https",
    )


async def browse(timeout: float = 3.0, own_serials: Collection[str] = ()) -> list[FoundController]:
    """The controllers announcing themselves on the local network.

    Asks avahi-daemon through ``avahi-browse``. There is one entry for each
    address and port a serial is announced at, however many interfaces it was
    seen on: anything may announce any serial, and which one is the controller
    only its certificate says.

    Args:
        timeout: Seconds to wait; what was read by then is returned.
        own_serials: This controller's serials, which are left out.

    Returns:
        The controllers found, sorted; empty when there is no way to look.
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            "avahi-browse",
            "--resolve",
            "--parsable",
            "--terminate",
            SERVICE_TYPE,
            stdout=asyncio.subprocess.PIPE,
        )
    except OSError as err:
        _LOGGER.info("Cannot run avahi-browse, not looking for controllers: %s", err)
        return []
    output = bytearray()
    try:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(timeout):
                while len(output) < _OUTPUT_CAP and (chunk := await proc.stdout.read(65536)):
                    output += chunk
    finally:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        # Reads what is left in the pipe, which wait() alone could stall on.
        await proc.communicate()
    found: dict[tuple[str, str, int], FoundController] = {}
    own = {serial_key(serial) for serial in own_serials}
    # What follows the last newline is a line cut short.
    for line in bytes(output).split(b"\n")[:-1]:
        controller = _resolved(line)
        if controller is not None and (serial := serial_key(controller.serial)) not in own:
            found.setdefault((serial, controller.host, controller.port), controller)
    return [found[key] for key in sorted(found)]

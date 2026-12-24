"""LSS master (CiA 305) that only talks to modules this controller knows.

python-canopen's ``LssMaster.fast_scan`` finds whatever unconfigured slave has
the lowest 128-bit identity. Here vendor and product are compared in whole -
CiA 305 fastscan with ``BitChecker = 0`` checks all 32 bits of one identity
word in a single frame, and the Edge Input 4 firmware supports it - so a
device of someone else never answers, and can never hide our modules. The
remaining words (revision, serial) are scanned bit by bit as usual.

Every method blocks on the bus: call them through ``asyncio.to_thread``.
"""

from __future__ import annotations

import contextlib
import queue
import struct
import time
from typing import Any

LSS_TX = 0x7E5
LSS_RX = 0x7E4

CS_SWITCH_STATE_GLOBAL = 0x04
CS_CONFIGURE_NODE_ID = 0x11
CS_STORE_CONFIGURATION = 0x17
CS_IDENTIFY_SLAVE = 0x4F
CS_FAST_SCAN = 0x51

WAITING_STATE = 0x00
# BitChecker value that resets every slave's fastscan and asks "anyone?".
FASTSCAN_CONFIRM = 0x80
# A fastscan answer carries nothing to match it to its request, so one lost
# or late answer turns a 0 bit into a 1 (or the other way round). Each word is
# checked in whole before moving on, and scanned again if the check fails: a
# slave moves to the next word only on a match. A lost answer to the last
# check leaves the slave selected, where it ignores fastscan - so every scan
# starts by switching all slaves back to waiting.
WORD_ATTEMPTS = 3
# Seconds by which one slave's fastscan answer may trail the first one: an
# answer is under 1 ms on the wire at 125 kbit/s, the rest is the slaves' own
# pace.
ANSWER_SPREAD = 0.02


class LssError(Exception):
    """An LSS request was not answered, or answered with an error."""


class LssScanner:
    """Filtered fastscan and node-id assignment on one canopen network.

    Args:
        network: A connected canopen network.
        response_timeout: How long to wait for a slave's answer. Every bit of
            revision and serial that is 1 costs one full timeout.
    """

    def __init__(self, network: Any, response_timeout: float = 0.1) -> None:
        self._network = network
        self._timeout = response_timeout
        self._responses: queue.Queue[bytes] = queue.Queue()
        network.subscribe(LSS_RX, self._on_response)
        # python-canopen's own LSS master also queues every answer and nobody
        # reads it here: it would grow for as long as the controller runs.
        lss = getattr(network, "lss", None)
        if lss is not None:
            with contextlib.suppress(KeyError, ValueError):
                network.unsubscribe(LSS_RX, lss.on_message_received)

    def close(self) -> None:
        self._network.unsubscribe(LSS_RX, self._on_response)

    def _on_response(self, can_id: int, data: bytearray, timestamp: float) -> None:
        self._responses.put(bytes(data))

    def _request(self, message: bytes, expect: int | None) -> bytes | None:
        """Send one LSS frame; return the answer with command ``expect``."""
        while not self._responses.empty():  # stale answers of an earlier request
            self._responses.get_nowait()
        self._network.send_message(LSS_TX, message.ljust(8, b"\0"))
        if expect is None:
            return None
        try:
            while True:
                answer = self._responses.get(timeout=self._timeout)
                if answer and answer[0] == expect:
                    return answer
        except queue.Empty:
            return None

    def _fastscan(self, value: int, bit: int, word: int, next_word: int) -> bool:
        message = struct.pack("<BIBBB", CS_FAST_SCAN, value, bit, word, next_word)
        if self._request(message, CS_IDENTIFY_SLAVE) is None:
            return False
        # Every matching slave answers, not all at once, and nothing tells an
        # answer's question apart: one still on its way would pass for a "yes"
        # to the next question. So the others get time to answer before that is
        # asked; the next request drops what came.
        time.sleep(ANSWER_SPREAD)
        return True

    def anyone_waiting(self) -> bool:
        """Whether any unconfigured LSS slave is on the bus (ours or not)."""
        return self._fastscan(0, FASTSCAN_CONFIRM, 0, 0)

    def scan_known(self, vendor: int, product: int) -> tuple[int, int, int, int] | None:
        """Find the waiting module of ``vendor``/``product`` with the lowest identity.

        On success that module is selected (LSS configuration state) and the
        next :meth:`assign` gives it a node-id.

        Returns:
            (vendor, product, revision, serial), or None if none is waiting.
        """
        self._request(bytes([CS_SWITCH_STATE_GLOBAL, WAITING_STATE]), None)
        if not self.anyone_waiting():
            return None
        for word, value in ((0, vendor), (1, product)):
            if not any(self._fastscan(value, 0, word, word + 1) for _ in range(WORD_ATTEMPTS)):
                return None
        found = [vendor, product]
        for word in (2, 3):
            for _ in range(WORD_ATTEMPTS):
                value = self._scan_word(word)
                # All 32 bits: move on to the next word; after the last one
                # the slave is selected.
                if self._fastscan(value, 0, word, (word + 1) & 3):
                    break
            else:
                return None
            found.append(value)
        return found[0], found[1], found[2], found[3]

    def _scan_word(self, word: int) -> int:
        value = 0
        for bit in range(31, -1, -1):
            # An answer means a slave has 0 here (and matches above it).
            if not self._fastscan(value, bit, word, word):
                value |= 1 << bit
        return value

    def assign_none(self) -> None:
        """Release the selected module without a node-id (back to waiting)."""
        self._request(bytes([CS_SWITCH_STATE_GLOBAL, WAITING_STATE]), None)

    def assign(self, node_id: int) -> None:
        """Give the selected module ``node_id``, store it, switch all to waiting.

        Raises:
            LssError: The module did not confirm.
        """
        try:
            for message, cs in (
                (bytes([CS_CONFIGURE_NODE_ID, node_id]), CS_CONFIGURE_NODE_ID),
                (bytes([CS_STORE_CONFIGURATION]), CS_STORE_CONFIGURATION),
            ):
                answer = self._request(message, cs)
                if answer is None:
                    raise LssError(f"no answer to LSS command 0x{cs:02X}")
                if answer[1] != 0:
                    raise LssError(f"LSS command 0x{cs:02X} failed with error {answer[1]}")
        finally:
            # Back to waiting either way: a selected slave would otherwise
            # stay out of the next fastscan.
            self._request(bytes([CS_SWITCH_STATE_GLOBAL, WAITING_STATE]), None)

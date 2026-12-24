"""A stand-in for a boneIO Edge Input 4 module on a python-can virtual bus.

It answers the way the firmware (``boneio-edge-input4``, ``co.c``) does, on
real CAN frames: expedited SDO uploads of its object dictionary, the LSS slave
commands a master uses (switch state global, fastscan, configure node-id,
store, inquire), and on request it sends heartbeats, TPDO1 input states and
TPDO2 click events. So tests drive Black's real client, not a mocked one.

Unlike the firmware it starts with a node-id assigned by LSS as soon as the
master switches back to waiting, without the 1.5-2.5 s listening window, and
never gives one up.
"""

from __future__ import annotations

import struct
import threading

import can

EIN4_PRODUCT = 0x45494E34
EIN4_REVISION = 0x00010000
UNSET = 0xFF


class FakeEdgeInput4:
    """A fake Edge Input 4 module.

    Args:
        channel: python-can virtual channel shared with the code under test.
        serial: 0x1018:4.
        node_id: Node-id it starts with, or None for an unconfigured module.
        revision: 0x1018:3.
        vendor: 0x1018:1.
        product: 0x1018:2.
        sdo: False makes it ignore SDO requests (a node that never answers).
    """

    def __init__(
        self,
        channel: str,
        serial: int,
        node_id: int | None = None,
        revision: int = EIN4_REVISION,
        vendor: int = 0,
        product: int = EIN4_PRODUCT,
        sdo: bool = True,
    ) -> None:
        self.channel = channel
        self.ident = [vendor, product, revision, serial]
        self.node_id = node_id if node_id is not None else UNSET
        self.pending = self.node_id
        self.stored_node_id: int | None = None
        self.inputs = [0, 0, 0, 0]
        self.heartbeat_ms = 1000
        # 0x2100:1-4 TPDO2 event masks (0xFF button, 0x00 binary sensor).
        self.event_masks = [0xFF, 0xFF, 0xFF, 0xFF]
        self.saved_masks: list[int] | None = None
        self.downloads: list[tuple[int, int, bytes]] = []
        self.answer_sdo = sdo
        self.seq = 0
        self.lss_configuration = False
        self._configured = False
        self.fs_pos = 0
        # Fastscan answers to leave out (counted from 0), as if lost or late.
        self.drop_fastscan_answers: set[int] = set()
        self._fastscan_answers = 0
        # Seconds this module takes over a fastscan answer, beyond the others.
        self.fastscan_delay = 0.0
        self._bus: can.BusABC | None = None
        self._notifier: can.Notifier | None = None
        self._lock = threading.Lock()

    def serial_hex(self) -> str:
        return f"{self.ident[3]:08x}"

    # ------------------------------------------------------------------ bus

    def start(self) -> FakeEdgeInput4:
        self._bus = can.Bus(interface="virtual", channel=self.channel)
        self._notifier = can.Notifier(self._bus, [self._on_message], timeout=0.05)
        return self

    def stop(self) -> None:
        if self._notifier is not None:
            self._notifier.stop()
        if self._bus is not None:
            self._bus.shutdown()
        self._notifier = self._bus = None

    def _send(self, cob_id: int, data: bytes) -> None:
        assert self._bus is not None, "start() first"
        self._bus.send(can.Message(arbitration_id=cob_id, data=data, is_extended_id=False))

    # ------------------------------------------------------- what it sends

    def send_heartbeat(self, state: int = 0x05) -> None:
        self._send(0x700 + self.node_id, bytes([state]))

    def send_boot_up(self) -> None:
        self.seq = 0
        self.send_heartbeat(0x00)

    def set_input(self, n: int, value: int) -> None:
        self.inputs[n - 1] = value

    def send_state(self, inputs: list[int] | None = None) -> None:
        if inputs is not None:
            self.inputs = list(inputs)
        self._send(0x180 + self.node_id, bytes(self.inputs))

    def send_event(self, input_no: int, event: int) -> None:
        self._send(0x280 + self.node_id, bytes([input_no, event, self.seq]))
        self.seq = (self.seq + 1) & 0xFF

    # --------------------------------------------------- what it answers

    def _object(self, index: int, sub: int) -> bytes | None:
        if index == 0x1000 and sub == 0:
            return struct.pack("<I", 0)
        if index == 0x1017 and sub == 0:
            return struct.pack("<H", self.heartbeat_ms)
        if index == 0x1018 and 1 <= sub <= 4:
            return struct.pack("<I", self.ident[sub - 1])
        if index == 0x100A and sub == 0:
            return b"0.1"
        if index in (0x2011, 0x2021, 0x2031, 0x2041) and sub == 1:
            return bytes([self.inputs[(index - 0x2011) >> 4]])
        if index == 0x2100 and 1 <= sub <= 4:
            return bytes([self.event_masks[sub - 1]])
        if index == 0x2100 and sub == 0:
            return bytes([4])
        return None

    def _write(self, index: int, sub: int, value: bytes) -> int:
        """Expedited SDO download; returns an abort code, 0 when taken."""
        if index == 0x2100 and 1 <= sub <= 4 and len(value) == 1:
            self.event_masks[sub - 1] = value[0]
            return 0
        if index == 0x1010 and sub == 1 and value == b"save":
            self.saved_masks = list(self.event_masks)
            return 0
        return 0x06010002  # read only / no such object

    def _on_message(self, msg: can.Message) -> None:
        with self._lock:
            cob, d = msg.arbitration_id, bytes(msg.data)
            if cob == 0x7E5:
                self._on_lss(d)
            elif self.node_id != UNSET and cob == 0x600 + self.node_id and self.answer_sdo:
                self._on_sdo(d)

    def _on_sdo(self, d: bytes) -> None:
        index, sub = struct.unpack_from("<HB", d, 1)
        if d[0] & 0xE3 == 0x23:  # expedited download, size indicated
            value = d[4 : 4 + 4 - ((d[0] >> 2) & 3)]
            self.downloads.append((index, sub, value))
            abort = self._write(index, sub, value)
            if abort:
                self._send(0x580 + self.node_id, bytes([0x80]) + d[1:4] + struct.pack("<I", abort))
            else:
                self._send(0x580 + self.node_id, bytes([0x60]) + d[1:4] + b"\0\0\0\0")
            return
        if d[0] != 0x40:
            self._send(0x580 + self.node_id, bytes([0x80]) + d[1:4] + struct.pack("<I", 0x05040001))
            return
        value = self._object(index, sub)
        if value is None:
            self._send(0x580 + self.node_id, bytes([0x80]) + d[1:4] + struct.pack("<I", 0x06020000))
            return
        n = len(value)
        cmd = 0x43 | ((4 - n) << 2)
        self._send(0x580 + self.node_id, bytes([cmd]) + d[1:4] + value.ljust(4, b"\0"))

    def _lss_reply(self, cs: int, payload: bytes = b"") -> None:
        self._send(0x7E4, (bytes([cs]) + payload).ljust(8, b"\0"))

    def _on_lss(self, d: bytes) -> None:
        cs = d[0]
        if cs == 0x04:  # switch state global
            self.lss_configuration = d[1] == 1
            if not self.lss_configuration and self._configured:
                # Back to waiting after a configure: start with the new node-id.
                self.node_id = self.pending
                self._configured = False
            return
        if not self.lss_configuration:
            if cs == 0x51 and self.node_id == UNSET and self.pending == UNSET:
                val = struct.unpack_from("<I", d, 1)[0]
                bit, word, nxt = d[5], d[6], d[7]
                if (bit > 31 and bit != 0x80) or word > 3 or nxt > 3:
                    return
                if bit == 0x80:
                    self.fs_pos = 0
                    self._lss_reply(0x4F)
                    return
                if self.fs_pos != word or ((self.ident[word] ^ val) & ((0xFFFFFFFF << bit) & 0xFFFFFFFF)):
                    return
                self.fs_pos = nxt
                if bit == 0 and nxt < word:
                    self.lss_configuration = True
                n, self._fastscan_answers = self._fastscan_answers, self._fastscan_answers + 1
                if n in self.drop_fastscan_answers:
                    return
                if self.fastscan_delay:
                    threading.Timer(self.fastscan_delay, self._lss_reply, (0x4F,)).start()
                else:
                    self._lss_reply(0x4F)
            return
        if cs == 0x11:  # configure node-id
            node = d[1]
            if 1 <= node <= 127 or node == UNSET:
                self.pending = node
                self._configured = True
                self._lss_reply(0x11, b"\0")
            else:
                self._lss_reply(0x11, b"\x01")
        elif cs == 0x17:  # store
            self.stored_node_id = self.pending
            self._lss_reply(0x17, b"\0")
        elif cs == 0x5E:  # inquire node-id
            self._lss_reply(0x5E, bytes([self.node_id]))
        elif 0x5A <= cs <= 0x5D:  # inquire identity
            self._lss_reply(cs, struct.pack("<I", self.ident[cs - 0x5A]))

"""What a slave Black has: its outputs, covers and inputs, as the master reads them.

The slave keeps it in its object dictionary (0x2120, UTF-8 JSON, read with a
segmented SDO) with a CRC of it (0x2121), and sends that CRC in TPDO4 when it
changes, so the master reads it again after the slave's configuration was
reloaded. The master builds its view of the slave from it: names and types
for Home Assistant, ids for actions, inputs for "Add" in the CAN panel. A
slave keeps one source of truth; nothing is typed in twice.

Outputs and covers are numbered as CAN commands number them (the place in
the board's output list, see ``CANopenManager._can_outputs``); a cover by
its open relay. Inputs by their IN number.

The JSON is lists rather than objects, to keep the read short at 125 kbit/s:
``{"v": 1, "net": false, "o": [[index, id, name, type], ...],
"c": [[index, id, name, device_class, tilt], ...],
"i": [[number, id, name, mode, device_class], ...]}``.
"""

from __future__ import annotations

import json
import zlib
from dataclasses import asdict, dataclass, field
from typing import Any

FORMAT = 1

# Object dictionary of a Black.
DESCRIPTION = 0x2120
DESCRIPTION_CRC = 0x2121

OUTPUT_TYPES = ("switch", "light", "valve", "led")  # led: a light with brightness
INPUT_MODES = ("event", "binary_sensor")


@dataclass(frozen=True)
class DescribedOutput:
    index: int
    id: str
    name: str
    type: str


@dataclass(frozen=True)
class DescribedCover:
    index: int
    id: str
    name: str
    device_class: str | None
    tilt: bool


@dataclass(frozen=True)
class DescribedInput:
    number: int
    id: str
    name: str
    mode: str
    device_class: str | None


@dataclass(frozen=True)
class SlaveDescription:
    """A slave's outputs, covers and inputs; ``own_network``: it has its own MQTT."""

    own_network: bool = False
    outputs: tuple[DescribedOutput, ...] = field(default_factory=tuple)
    covers: tuple[DescribedCover, ...] = field(default_factory=tuple)
    inputs: tuple[DescribedInput, ...] = field(default_factory=tuple)

    def to_bytes(self) -> bytes:
        data = {
            "v": FORMAT,
            "net": self.own_network,
            "o": [[o.index, o.id, o.name, o.type] for o in sorted(self.outputs, key=lambda o: o.index)],
            "c": [
                [c.index, c.id, c.name, c.device_class, int(c.tilt)] for c in sorted(self.covers, key=lambda c: c.index)
            ],
            "i": [
                [i.number, i.id, i.name, i.mode, i.device_class] for i in sorted(self.inputs, key=lambda i: i.number)
            ],
        }
        return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()

    @staticmethod
    def from_bytes(raw: bytes) -> SlaveDescription:
        """Parse what a slave sent.

        Raises:
            ValueError: Not a description this controller reads (another
                format, or not one at all).
        """
        try:
            data = json.loads(raw.rstrip(b"\0").decode())
            if not isinstance(data, dict) or data.get("v") != FORMAT:
                raise ValueError(f"description format {data.get('v') if isinstance(data, dict) else '?'}")
            return SlaveDescription(
                own_network=bool(data.get("net")),
                outputs=tuple(
                    DescribedOutput(int(n), str(i), str(name), str(t) if t in OUTPUT_TYPES else "switch")
                    for n, i, name, t in data.get("o", [])
                ),
                covers=tuple(
                    DescribedCover(int(n), str(i), str(name), dc if isinstance(dc, str) else None, bool(tilt))
                    for n, i, name, dc, tilt in data.get("c", [])
                ),
                inputs=tuple(
                    DescribedInput(int(n), str(i), str(name), m if m in INPUT_MODES else "event",
                                   dc if isinstance(dc, str) else None)
                    for n, i, name, m, dc in data.get("i", [])
                ),
            )
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as err:
            raise ValueError(str(err)) from err

    def to_dict(self) -> dict[str, Any]:
        """For the API and the state file."""
        return asdict(self)

    @staticmethod
    def from_dict(data: dict[str, Any]) -> SlaveDescription:
        return SlaveDescription(
            own_network=bool(data.get("own_network")),
            outputs=tuple(DescribedOutput(**o) for o in data.get("outputs", [])),
            covers=tuple(DescribedCover(**c) for c in data.get("covers", [])),
            inputs=tuple(DescribedInput(**i) for i in data.get("inputs", [])),
        )

    def output(self, output_id: str) -> DescribedOutput | None:
        return next((o for o in self.outputs if o.id == output_id), None)

    def cover(self, cover_id: str) -> DescribedCover | None:
        return next((c for c in self.covers if c.id == cover_id), None)


def crc(raw: bytes) -> int:
    return zlib.crc32(raw) & 0xFFFFFFFF

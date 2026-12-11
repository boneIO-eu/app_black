"""What every bus agrees on: how a payload reaches the broker."""

from __future__ import annotations

import json
from typing import Any, Final

#: Key of the metadata a discovery payload carries for this process only.
PRIVATE_META_KEY: Final = "_boneio"


def encode_payload(payload: str | int | bytes | dict[str, Any] | None) -> str | bytes:
    """Turn a payload into what the broker gets.

    Nothing under ``PRIVATE_META_KEY`` reaches the broker; the caller's
    dictionary (the discovery cache keeps it) is left as it was, key included.
    A dict becomes JSON, ``None`` an empty payload (a discovery removal), an
    int its decimal text; text and bytes pass through.
    """
    if isinstance(payload, dict):
        if PRIVATE_META_KEY in payload:
            payload = {k: v for k, v in payload.items() if k != PRIVATE_META_KEY}
        return json.dumps(payload)
    if payload is None:
        return b""
    if isinstance(payload, int):
        return str(payload)
    return payload

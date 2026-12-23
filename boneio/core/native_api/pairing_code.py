"""The pairing code an administrator issues in the panel, and the proof both sides give of knowing it.

Invariants:

- At most one code is held, in memory only; issuing another replaces it, a
  restart loses it. It is never logged and never leaves except as the
  return value of ``issue``.
- A code is valid for ``LIFETIME`` seconds and works once: a successful
  ``verify`` consumes it, a failed one leaves it as it was (no counter burns
  it, or anybody on the network could keep pairing from ever succeeding).
- A code makes a key of the kind it was issued for. Its prefix says which
  (``PREFIXES``), so a client can tell a code meant for another kind before
  it sends anything.
- The code is 80 random bits, because the ``answer`` a client sends is
  enough to guess it offline.
- Both sides compute the same HMACs over the code, the trust mode, the
  authority and the client's nonce (``docs/NATIVE_API.md``); comparisons are
  constant-time.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from boneio.core.auth.api_keys import KeyScope

#: Crockford's base32 without I, L, O, U, lower case.
ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"
#: How long a code is valid, in seconds.
LIFETIME = 600.0
#: The kinds of key a code can be for, and what each one's code starts with.
PREFIXES = {KeyScope.INTEGRATION: "HA", KeyScope.CONTROLLER: "BB"}
_B64URL = re.compile(r"[A-Za-z0-9_-]*")
_KEY_LABEL = b"boneio-pair-v1 key"


def format_code(raw: bytes, scope: KeyScope = KeyScope.INTEGRATION) -> str:
    """The 10 bytes as ``HA-xxxxx-xxxxx-xxxxxx``, or with the prefix of another ``scope``."""
    number = int.from_bytes(raw, "big")
    text = "".join(ALPHABET[(number >> shift) & 31] for shift in range(75, -1, -5))
    return f"{PREFIXES[scope]}-{text[:5]}-{text[5:10]}-{text[10:]}"


def b64(data: bytes) -> str:
    """base64url without padding, as the protocol carries bytes in JSON."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    """Inverse of ``b64``; ValueError for anything that is not exactly that."""
    if not isinstance(text, str) or not _B64URL.fullmatch(text):
        raise ValueError("not base64url")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except ValueError as err:
        raise ValueError("not base64url") from err


def _key(raw: bytes) -> bytes:
    return hmac.digest(raw, _KEY_LABEL, "sha256")


def _bound(trust: str, ca_der: bytes) -> bytes:
    return trust.encode() + b"\x00" + ca_der


def client_answer(raw: bytes, trust: str, ca_der: bytes, client_nonce: bytes) -> bytes:
    """What a client that knows the code sends for this authority and nonce."""
    return hmac.digest(_key(raw), b"client" + _bound(trust, ca_der) + client_nonce, "sha256")


def controller_proof(raw: bytes, trust: str, ca_der: bytes, client_nonce: bytes, secret: str) -> bytes:
    """What the controller sends with a new key, proving it knows the code."""
    return hmac.digest(
        _key(raw),
        b"controller" + _bound(trust, ca_der) + client_nonce + hashlib.sha256(secret.encode("utf-8")).digest(),
        "sha256",
    )


class PairingCodes:
    """The one code that may be held, who issued it and for which kind of key. Thread-safe."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._held: tuple[bytes, str, float, KeyScope] | None = None

    def issue(self, issuer: str, scope: KeyScope = KeyScope.INTEGRATION) -> tuple[str, str]:
        """Replace any held code with a new one for ``issuer``; the code and its expiry as ISO 8601 UTC.

        Raises:
            KeyError: For a ``scope`` no code is for; the held code stays.
        """
        raw = secrets.token_bytes(10)
        code = format_code(raw, scope)
        expires = self._clock() + LIFETIME
        with self._lock:
            self._held = (raw, issuer, expires, scope)
        return code, datetime.fromtimestamp(expires, UTC).isoformat(timespec="seconds")

    def active(self) -> bool:
        """Whether a code is held and not expired."""
        with self._lock:
            return self._live() is not None

    def _live(self) -> tuple[bytes, str, float, KeyScope] | None:
        if self._held is not None and self._clock() >= self._held[2]:
            self._held = None
        return self._held

    def verify(
        self, trust: str, ca_der: bytes, client_nonce: bytes, answer: bytes
    ) -> tuple[str, bytes, KeyScope] | None:
        """The issuer, the code's bytes and the kind of key it is for, when ``answer`` is right for the held code.

        The code is then used up. None for a wrong answer or when no code is held. The answer is
        compared in constant time and a wrong one changes nothing.
        """
        with self._lock:
            held = self._live()
            if held is None:
                return None
            raw, issuer, _, scope = held
            if not hmac.compare_digest(client_answer(raw, trust, ca_der, client_nonce), answer):
                return None
            self._held = None
            return issuer, raw, scope


#: The controller's holder.
codes = PairingCodes()

"""What started a change: a context variable that follows the work the initiator starts."""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

_cause: ContextVar[dict[str, Any] | None] = ContextVar("boneio_cause", default=None)
_sequence = itertools.count(1)


def current() -> dict[str, Any] | None:
    """The cause of what is running now, or None. The returned dictionary is shared and must not be modified."""
    return _cause.get()


@contextmanager
def caused(kind: str | None, **details: Any) -> Iterator[None]:
    """Everything started inside this block is caused by `kind`; `None` means nothing is.

    Each block gets the next sequence number. Details that are None are left out.
    The previous cause is back when the block ends.
    """
    cause = None if kind is None else {
        "kind": kind, "seq": next(_sequence), **{k: v for k, v in details.items() if v is not None},
    }
    token = _cause.set(cause)
    try:
        yield
    finally:
        _cause.reset(token)

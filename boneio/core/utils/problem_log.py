"""The warnings and errors since the application started, in words that quote nothing.

For a reader who may not see the log: an API key's agent. A line of the log
quotes names, addresses, what was written into an entry and what another
program answered. Which part of a finished text is safe cannot be told from
the text - and looking for a secret in it would let whoever can get a text of
their own logged try values out. So nothing is taken from the text: a line is
told by the words standing in the program's code, with ``…`` for every value
filled in, and by where and how often it was logged. Whoever needs the values
reads the log in the panel.
"""

from __future__ import annotations

import errno
import logging
import re
import sys
import time
from datetime import datetime
from typing import Any

#: How far up the calls the words are looked for: past those of ``logging``, the code that logs and two that called it.
_FRAMES = 10

#: A place where the logging call fills in an argument, or ``%%``.
_PLACEHOLDER = re.compile(r"%(?:\(\w+\))?[-#0 +]*\d*(?:\.\d+)?[a-zA-Z%]")


def at(moment: float) -> str:
    """A ``time.monotonic()`` moment by the clock as it is now, in local time.

    The clock may have been years off then: the controller has no battery for it.
    """
    return datetime.fromtimestamp(time.time() - (time.monotonic() - moment)).strftime("%Y-%m-%d %H:%M:%S")


def _kind(err: BaseException) -> str:
    """The class of an exception and, of an operating system's, its number by name; nothing of its text."""
    name = type(err).__name__
    number = errno.errorcode.get(err.errno) if isinstance(err, OSError) and isinstance(err.errno, int) else None
    return f"{name} {number}" if number else name


def _words(record: logging.LogRecord) -> str | None:
    """The message as the code has it, or None when it was put together before it was logged.

    Told by the object, not by its text: a constant of the code that is
    logging, or of one that called it. An f-string makes a new one.
    """
    message = record.msg
    if not isinstance(message, str):
        return None
    frame: Any = sys._getframe(1)
    for _ in range(_FRAMES):
        if frame is None or any(constant is message for constant in frame.f_code.co_consts):
            break
        frame = frame.f_back
    else:
        frame = None
    if frame is None:
        return None
    if not record.args:
        return message
    values = iter(record.args if isinstance(record.args, tuple) else ())

    def fill(place: re.Match) -> str:
        if place[0].endswith("%"):
            return "%"
        value = next(values, None)
        return _kind(value) if isinstance(value, BaseException) else "…"

    told = _PLACEHOLDER.sub(fill, message)
    return told if any(c.isalpha() for c in _PLACEHOLDER.sub("", message)) else None


class ProblemLog(logging.Handler):
    """Keeps each place that logged a warning or an error once: when first and last, and how often."""

    #: Places kept; the one silent for the longest goes first.
    KEPT = 200

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        #: When the application started, by ``time.monotonic()``.
        self.started = time.monotonic()
        self._lines: dict[tuple, dict[str, Any]] = {}

    def emit(self, record: logging.LogRecord) -> None:
        try:
            words = _words(record)
            now = time.monotonic()
            key = (record.name, record.pathname, record.lineno, record.levelno, words)
            line = self._lines.pop(key, None) or {
                "first": now, "count": 0, "level": record.levelname.lower(), "module": record.name, "message": words,
                **({} if words else {"function": record.funcName}),
            }
            line["last"], line["count"] = now, line["count"] + 1
            line.pop("exception", None)
            if record.exc_info and record.exc_info[1] is not None:
                line["exception"] = _kind(record.exc_info[1])
            self._lines[key] = line
            if len(self._lines) > self.KEPT:
                del self._lines[next(iter(self._lines))]
        except Exception:  # noqa: BLE001 - as every handler: logging stops nothing
            self.handleError(record)

    def recent(self, seconds: float, limit: int) -> tuple[list[dict[str, Any]], int]:
        """The lines last logged within ``seconds``, the newest first, at most ``limit``; and how many more there are."""
        since = time.monotonic() - seconds
        with self.lock:
            found = [dict(line) for line in reversed(self._lines.values()) if line["last"] >= since]
        told = []
        for line in found[:limit]:
            first, last = line.pop("first"), line.pop("last")
            told.append({"last": at(last), **({"first": at(first)} if line["count"] > 1 else {}), **line})
        return told, len(found) - len(told)


PROBLEMS = ProblemLog()

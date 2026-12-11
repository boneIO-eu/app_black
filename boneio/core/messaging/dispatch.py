"""What every bus agrees on: how a payload reaches the broker, and how an
incoming message reaches its listeners."""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Container, Mapping
from typing import Any, Final

_LOGGER = logging.getLogger(__name__)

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


def topic_matches(topic: str, topic_filter: str) -> bool:
    """Whether ``topic`` matches an MQTT filter (``+`` and ``#`` wildcards).

    A filter without wildcards is compared as text: nearly every listener
    has one, and this runs for each of them on every message. Not a valid
    topic or filter: no match.
    """
    if "+" not in topic_filter and "#" not in topic_filter:
        return topic == topic_filter
    from aiomqtt import Topic

    try:
        return Topic(topic).matches(topic_filter)
    except (TypeError, ValueError):
        return False


async def dispatch_inbound(
    topic: str,
    payload: str,
    *,
    listeners: Mapping[str, Callable[..., Awaitable[None]]],
    retain_aware: Container[str],
    fallback: Callable[[str, str], Awaitable[None]] | None,
    retained: bool = False,
) -> bool:
    """Hand an incoming message to every listener whose filter matches.

    A wildcard listener neither takes a message from, nor loses it to, a
    listener on a topic beneath it. One failing listener does not stop the
    others. Listeners registered as retain-aware are also told ``retained``.
    A message no listener claims goes to ``fallback``, if any. The listeners
    are read from a copy, as one may subscribe or unsubscribe while it runs.

    Returns:
        True when a listener took the message.
    """
    claimed = False
    for topic_filter, callback in list(listeners.items()):
        if not topic_matches(topic, topic_filter):
            continue
        claimed = True
        try:
            if topic_filter in retain_aware:
                await callback(topic, payload, retained=retained)
            else:
                await callback(topic, payload)
        except Exception as exc:
            _LOGGER.error("Error in listener callback for topic %s: %s", topic, exc, exc_info=True)
    if not claimed and fallback is not None:
        _LOGGER.debug("Received message topic: %s, payload: %s", topic, payload)
        try:
            await fallback(topic, payload)
        except Exception as exc:
            _LOGGER.error("Error handling message on %s: %s", topic, exc, exc_info=True)
    return claimed

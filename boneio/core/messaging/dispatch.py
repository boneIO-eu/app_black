"""What every bus agrees on: how a payload reaches the broker, and how an
incoming message reaches its listeners."""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Hashable, Mapping
from typing import Any, Final, NamedTuple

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


class Listener(NamedTuple):
    callback: Callable[..., Awaitable[None]]
    #: Also told ``retained=``.
    retain_aware: bool


#: Listeners by topic filter, then by owner, in the order they registered.
Listeners = dict[str, dict[Hashable, Listener]]


def add_listener(
    listeners: Listeners,
    topic: str,
    callback: Callable[..., Awaitable[None]],
    owner: Hashable | None,
    retain_aware: bool,
) -> bool:
    """Register ``callback`` on ``topic`` for ``owner`` (the callback itself when None).

    An owner already on the filter is replaced where it stands, so
    registering again never delivers twice.

    Returns:
        True when the owner is new on the filter.
    """
    owners = listeners.setdefault(topic, {})
    key = callback if owner is None else owner
    new = key not in owners
    owners[key] = Listener(callback, retain_aware)
    return new


def remove_listener(listeners: Listeners, topic: str, owner: Hashable) -> bool:
    """Drop ``owner``'s listener from ``topic``; other owners keep theirs.

    Returns:
        True when that was the filter's last listener.
    """
    owners = listeners.get(topic)
    if owners is None or owners.pop(owner, None) is None:
        return False
    if owners:
        return False
    del listeners[topic]
    return True


async def dispatch_inbound(
    topic: str,
    payload: str,
    *,
    listeners: Mapping[str, Mapping[Hashable, Listener]],
    fallback: Callable[[str, str], Awaitable[None]] | None,
    retained: bool = False,
) -> bool:
    """Hand an incoming message to every listener whose filter matches.

    Listeners on one filter get it in the order they registered. A wildcard
    listener neither takes a message from, nor loses it to, a listener on a
    topic beneath it. One failing listener does not stop the others.
    Retain-aware listeners are also told ``retained``. A message no listener
    claims goes to ``fallback``, if any. The listeners are read from a copy,
    as one may subscribe or unsubscribe while it runs.

    Returns:
        True when a listener took the message.
    """
    claimed = False
    for topic_filter, owners in list(listeners.items()):
        if not topic_matches(topic, topic_filter):
            continue
        claimed = True
        for callback, retain_aware in list(owners.values()):
            try:
                if retain_aware:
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

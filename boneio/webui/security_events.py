"""Security events the web UI tells Home Assistant about.

The security entity says how the device is configured; this is about what
happens to it. A password being guessed, or a session signed out for guessing,
is worth a push notification — and nobody reads the controller's log to find
out. Home Assistant gets them on an MQTT event entity, where an automation can
listen for them like for a button press.

The web UI does not own MQTT, so init_app hands in a publisher. Emitting never
raises: a device without MQTT, or with the broker down, still signs people in.
"""

from __future__ import annotations

import ipaddress
import logging
import unicodedata
from collections.abc import Callable

_LOGGER = logging.getLogger(__name__)

#: What the entity declares to Home Assistant. An event of any other type is
#: refused there with an error in HA's log, so emit() only sends these.
EVENT_TYPES = (
    "password_guessing", "session_signed_out", "api_key_created",
    "config_saved_by_key", "proposal_filed", "api_key_new_source", "api_key_permissions_changed",
    "remote_controller_paired",
)

# The username in a guessing event is whatever was typed at the login form,
# and it ends up in somebody's notification. Kept short and printable.
_MAX_USERNAME = 64

_MESSAGES = {
    "password_guessing": "Too many wrong passwords for '{username}' ({where}).",
    "session_signed_out": "A session of '{username}' was signed out after too many wrong passwords.",
    # A key outlives the session that made it: if that session was not the
    # owner's, this is how the owner finds out.
    "api_key_created": "An API key was made by '{username}': {where}.",
    "api_key_permissions_changed": "What an API key may do was changed by '{username}': {where}.",
    # What an agent changed without asking, and what it asks to change: the
    # owner hears of both without opening the panel.
    "config_saved_by_key": "An API key of '{username}' saved the configuration: {where}.",
    "proposal_filed": "A configuration change waits for approval in the panel: {where}.",
    # One key per tool is the advice; the same key from a second address is
    # either a new machine or a copied key, and only the owner knows which.
    "api_key_new_source": "An API key of '{username}' was used from a new address: {where}.",
    # From then on this controller can switch what the other one has.
    "remote_controller_paired": "Another boneIO Black was paired by '{username}': {where}.",
}

_publisher: Callable[[dict], None] | None = None


def set_publisher(publisher: Callable[[dict], None] | None) -> None:
    """Attach what sends events on, or detach it with None.

    Args:
        publisher: Called with the event payload.
    """
    global _publisher
    _publisher = publisher


def emit(event_type: str, *, username: str, client: str | None = None, where: str) -> None:
    """Tell Home Assistant about a security event.

    Args:
        event_type: One of EVENT_TYPES.
        username: The account concerned — for a guessed login, what was typed.
        client: The caller's address. Left out when it is the controller's own
            loopback, which says nothing about who it was.
        where: Which form the passwords were typed into: ``login``,
            ``confirm``, ``password_change`` or ``ssh_password``; for an API
            key's event, the key and what it did.
    """
    if event_type not in EVENT_TYPES:
        _LOGGER.error("Not an event the security entity declares: %s", event_type)
        return

    name = clean_username(username)
    payload: dict = {
        "event_type": event_type,
        "username": name,
        "where": where,
        "message": _MESSAGES[event_type].format(username=name, where=where),
    }
    if client and not _is_loopback(client):
        payload["client"] = client

    _LOGGER.warning("Security event %s: %s", event_type, payload["message"])
    publisher = _publisher
    if publisher is None:
        return
    try:
        publisher(payload)
    except Exception as err:  # noqa: BLE001 - never let a notification break a login
        _LOGGER.warning("Could not publish the security event: %s", err)


def clean_username(username: str) -> str:
    """Make a typed username safe to put in a notification.

    Args:
        username: As typed.

    Returns:
        Printable characters only, at most _MAX_USERNAME of them.
    """
    printable = "".join(
        ch for ch in str(username) if unicodedata.category(ch)[0] != "C"
    ).strip()
    if len(printable) > _MAX_USERNAME:
        printable = printable[: _MAX_USERNAME - 1] + "…"
    return printable


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return True

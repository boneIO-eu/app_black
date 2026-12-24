"""API keys: credentials an AI agent or a script uses instead of a login.

A key is ``boneio_pat_`` and 43 characters of randomness, shown once when it
is made. Only its SHA-256 is stored, in ``api_keys.json`` beside
``users.json``: with 256 bits of randomness a slow hash adds nothing, and
scrypt would cost close to a second on a BeagleBone on every request.

A key belongs to an administrator and acts within one scope. It expires,
and it stops working the moment it is revoked or its owner is no longer an
administrator - no restart, as the file is re-read when it changes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from boneio.core.atomic_file import write_atomically
from boneio.core.auth.models import Role
from boneio.core.auth.store import UserStore

_LOGGER = logging.getLogger(__name__)

API_KEYS_FILENAME = "api_keys.json"
KEY_PREFIX = "boneio_pat_"
#: The lifetimes offered, in days. There is no "never": a key pasted into an
#: agent's configuration will leak sooner or later.
LIFETIMES_DAYS = (7, 30, 90, 365)
DEFAULT_LIFETIME_DAYS = 30
#: last_used is kept in memory and written at most this often per key: a
#: write per request would be an SD card write per request.
_LAST_USED_PERSIST_S = 3600


class KeyScope(StrEnum):
    """What a key may do; see boneio.webui.middleware.policy for the routes."""

    READ = "read"
    PROPOSE = "propose"
    WRITE = "write"
    #: The controller's own API (/api/native/ws), and no HTTP route.
    INTEGRATION = "integration"
    #: The same socket for another boneIO Black, which may do less there; no HTTP route either.
    CONTROLLER = "controller"


#: What a key may be allowed to do beyond its scope, with the default of each. A
#: ``read`` key changes nothing and a ``propose`` key only files proposals a
#: person approves, so neither has a field. Permissions only narrow: the scope
#: still decides which routes a key reaches at all, and whether a ``write`` key
#: saves is its scope's to say, not a field's.
PERMISSION_DEFAULTS: dict[KeyScope, dict[str, bool]] = {
    KeyScope.INTEGRATION: {"control": True, "alarm": True, "system": True, "areas": True, "area_names": True,
                           "names": True},
    KeyScope.CONTROLLER: {"control": True},
    KeyScope.WRITE: {"control": True, "areas": True, "names": True},
    KeyScope.READ: {},
    KeyScope.PROPOSE: {},
}

#: What a key that predates permissions may do. Frozen: a permission added
#: later is off for such a key, as for any key that has no value stored for
#: it, so an update never widens what an existing key may do. New keys store
#: every field of their scope.
PERMISSIONS_OF_EARLIER_KEYS: dict[KeyScope, dict[str, bool]] = {
    KeyScope.INTEGRATION: {"control": True, "alarm": True, "system": True, "areas": True, "area_names": True,
                           "names": False},
    KeyScope.CONTROLLER: {"control": True},
    KeyScope.WRITE: {"control": True, "areas": True, "names": True},
    KeyScope.READ: {},
    KeyScope.PROPOSE: {},
}


class ApiKeyError(Exception):
    """A key could not be made, found or stored."""


def _checked(scope: KeyScope, changes: dict) -> dict:
    """``changes``, if every name is a permission of ``scope`` and every value a boolean.

    Raises:
        ApiKeyError: Otherwise.
    """
    unknown = sorted(set(changes) - set(PERMISSION_DEFAULTS[scope]))
    if unknown:
        raise ApiKeyError(f"A {scope} key has no permission {', '.join(unknown)}.")
    if any(type(value) is not bool for value in changes.values()):
        raise ApiKeyError("A permission is on or off.")
    return changes


def _saves_nothing(key: "ApiKey") -> bool:
    """Whether ``key`` is a write key stored with saving turned off, as an earlier field allowed."""
    return key.scope is KeyScope.WRITE and isinstance(key.permissions, dict) and key.permissions.get("config") is False


@dataclass(slots=True)
class ApiKey:
    id: str
    name: str
    owner: str
    scope: KeyScope
    digest: str
    created_at: str
    expires_at: str
    last_used: str = ""
    #: Where the key was last used from, and by what program.
    last_ip: str = ""
    last_agent: str = ""
    #: The id of the key this one renews, until this one is first used; "" otherwise.
    renews: str = ""
    #: What the administrator allowed, as stored; read it through ``effective_permissions``.
    #: None when the file holds no permissions for the key: the scope's defaults apply.
    permissions: dict | None = None

    def effective_permissions(self) -> dict[str, bool]:
        """Every permission field of the key's scope, and whether it is on.

        A field with no stored value is off, so a permission added in a later
        version is never granted to an existing key without an administrator
        turning it on. A key that predates permissions has what earlier keys
        had (:data:`PERMISSIONS_OF_EARLIER_KEYS`). A stored value that is not
        a boolean is off, and so is every field when the stored permissions
        are not a mapping: a damaged file never grants anything.
        """
        fields_ = PERMISSION_DEFAULTS[self.scope]
        stored = PERMISSIONS_OF_EARLIER_KEYS[self.scope] if self.permissions is None else self.permissions
        if not isinstance(stored, dict):
            return dict.fromkeys(fields_, False)
        return {name: stored.get(name) is True for name in fields_}

    def public(self) -> dict:
        """What the panel may see: everything but the digest and the renewal link."""
        data = asdict(self)
        del data["digest"], data["renews"]
        data["scope"] = str(self.scope)
        data["permissions"] = self.effective_permissions()
        return data


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


_KEY_FIELDS = frozenset(f.name for f in fields(ApiKey))


class ApiKeyStore:
    """Loads, checks and persists API keys."""

    def __init__(self, path: str | Path, users: UserStore) -> None:
        self._path = Path(path)
        self._users = users
        self._keys: dict[str, ApiKey] = {}
        #: Entries of a kind this version does not know, as read.
        self._foreign: list[dict] = []
        self._extras: dict[str, dict] = {}
        self._stamp: tuple[int, int] | None = None
        self._loaded = False
        self._lock = threading.RLock()
        self._persisted_use: dict[str, float] = {}

    @classmethod
    def beside(cls, users: UserStore) -> ApiKeyStore:
        """The store next to ``users.json``."""
        return cls(users.path.parent / API_KEYS_FILENAME, users)

    # ---------------------------------------------------------------- file

    def _file_stamp(self) -> tuple[int, int] | None:
        try:
            info = self._path.stat()
        except OSError:
            return None
        return (info.st_mtime_ns, info.st_size)

    def _ensure_loaded(self) -> None:
        """Read the key file again if it changed.

        A kind this version does not know is neither usable nor lost: a
        downgrade must not void or delete the keys a newer version made.
        """
        stamp = self._file_stamp()
        if self._loaded and stamp == self._stamp:
            return
        keys: dict[str, ApiKey] = {}
        foreign: list[dict] = []
        extras: dict[str, dict] = {}
        narrowed: list[ApiKey] = []
        if stamp is not None:
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                for entry in raw.get("keys", []):
                    if entry["scope"] not in KeyScope:
                        _LOGGER.warning("API key %s is of a kind this version does not know (%s); skipped",
                                        entry.get("id"), entry["scope"])
                        foreign.append(entry)
                        continue
                    known = {k: v for k, v in entry.items() if k in _KEY_FIELDS}
                    key = ApiKey(**{**known, "scope": KeyScope(entry["scope"])})
                    if _saves_nothing(key):
                        # Saving was a field of write keys before it was the
                        # scope alone; one an administrator kept from saving
                        # only proposes, and never gains a save.
                        key.scope, key.permissions = KeyScope.PROPOSE, {}
                        narrowed.append(key)
                    keys[entry["id"]] = key
                    if extra := {k: v for k, v in entry.items() if k not in _KEY_FIELDS}:
                        extras[entry["id"]] = extra
            except (OSError, ValueError, TypeError, KeyError) as err:
                # A key file that cannot be read grants nothing; keys must be
                # made again, but no request is let through on a guess.
                _LOGGER.error("Cannot read %s, no API key is accepted: %s", self._path, err)
                keys, foreign, extras, narrowed = {}, [], {}, []
        self._keys, self._foreign, self._stamp, self._loaded = keys, foreign, stamp, True
        self._extras = extras
        for key in narrowed:
            _LOGGER.warning("API key '%s' (%s) was kept from saving the configuration; it now only proposes",
                            key.name, key.id)
        if narrowed:
            self._save_quietly("store the keys that now only propose")

    def _save(self) -> None:
        # Fields a newer version wrote are kept with their key.
        entries = [{**self._extras.get(k.id, {}), **asdict(k)} for k in self._keys.values()]
        payload = {"version": 1, "keys": entries + self._foreign}
        try:
            write_atomically(self._path, json.dumps(payload, indent=2), mode=0o600)
        except OSError as err:
            raise ApiKeyError(f"Cannot write {self._path}: {err}") from err
        self._stamp = self._file_stamp()

    # ------------------------------------------------------------- queries

    def list_keys(self) -> list[ApiKey]:
        with self._lock:
            self._ensure_loaded()
            return sorted(self._keys.values(), key=lambda k: k.created_at)

    def create(
        self, name: str, owner: str, scope: KeyScope, days: int, permissions: dict | None = None
    ) -> tuple[ApiKey, str]:
        """Make a key and return it with its secret, which is never stored.

        Args:
            permissions: Fields of the scope to set otherwise than their
                default, chosen with the key; the others keep the default.

        Raises:
            ApiKeyError: For a missing name, an unknown lifetime, an owner
                who is not an administrator, or a permission the scope has
                not or that is not a boolean.
        """
        name = (name or "").strip()
        if not name or len(name) > 64:
            raise ApiKeyError("Give the key a name of up to 64 characters.")
        if days not in LIFETIMES_DAYS:
            raise ApiKeyError(f"A key lasts one of {', '.join(map(str, LIFETIMES_DAYS))} days.")
        user = self._users.get_user(owner)
        if user is None or user.role is not Role.ADMIN:
            raise ApiKeyError("Only an administrator can make an API key.")
        secret = KEY_PREFIX + secrets.token_urlsafe(32)
        now = _now()
        key = ApiKey(
            id=secrets.token_hex(4),
            name=name,
            owner=user.username,
            scope=KeyScope(scope),
            digest=_digest(secret),
            created_at=now.isoformat(timespec="seconds"),
            expires_at=(now + timedelta(days=days)).isoformat(timespec="seconds"),
            permissions={**PERMISSION_DEFAULTS[KeyScope(scope)], **_checked(KeyScope(scope), permissions or {})},
        )
        with self._lock:
            self._ensure_loaded()
            self._keys[key.id] = key
            self._save()
        _LOGGER.info("API key '%s' (%s, %s) made by %s", key.name, key.id, key.scope, key.owner)
        return key, secret

    def rotate(self, key_id: str) -> tuple[ApiKey, str]:
        """Make a successor to a key and return it with its secret, which is never stored.

        The successor has the key's name, owner, kind and permissions, and the lifetime on
        offer closest to the key's own, and names the key it renews in its
        ``renews``, on file. The key keeps working until the successor is first
        used and is retired then; a key has at most one successor not used
        yet, which the next renewal replaces.

        Raises:
            KeyError: If there is no such key.
            ApiKeyError: If the key file cannot be written.
        """
        secret = KEY_PREFIX + secrets.token_urlsafe(32)
        now = _now()
        with self._lock:
            self._ensure_loaded()
            old = self._keys[key_id]
            lifetime = datetime.fromisoformat(old.expires_at) - datetime.fromisoformat(old.created_at)
            days = min(LIFETIMES_DAYS, key=lambda d: abs(timedelta(days=d) - lifetime))
            for unused in [k.id for k in self._keys.values() if k.renews == key_id]:
                del self._keys[unused]
            key = ApiKey(
                id=secrets.token_hex(4),
                name=old.name,
                owner=old.owner,
                scope=old.scope,
                digest=_digest(secret),
                created_at=now.isoformat(timespec="seconds"),
                expires_at=(now + timedelta(days=days)).isoformat(timespec="seconds"),
                renews=key_id,
                permissions=old.effective_permissions(),
            )
            self._keys[key.id] = key
            self._save()
        _LOGGER.info("API key '%s' (%s) renewed as %s", key.name, key_id, key.id)
        return key, secret

    def set_permissions(self, key_id: str, changes: dict[str, bool]) -> list[ApiKey]:
        """Change some of a key's permissions; the keys changed, which are the key and its half of a renewal in progress.

        A successor not yet in use, or the key it renews, takes the same
        change: whichever of the two ends up as the key in use has what was
        last decided.

        Raises:
            ApiKeyError: If there is no such key, a name is no permission of the
                key's scope, or a value is not a boolean; nothing is changed.
        """
        with self._lock:
            self._ensure_loaded()
            key = self._keys.get(key_id)
            if key is None:
                raise ApiKeyError("There is no such API key.")
            if not PERMISSION_DEFAULTS[key.scope]:
                raise ApiKeyError(f"A {key.scope} key has no permissions to set.")
            _checked(key.scope, changes)
            affected = [key] + [k for k in self._keys.values() if k.renews == key_id]
            if key.renews in self._keys:
                affected.append(self._keys[key.renews])
            for each in affected:
                each.permissions = {**each.effective_permissions(), **changes}
            self._save()
        _LOGGER.info("API key '%s' (%s) permissions now %s", key.name, key.id, key.permissions)
        return affected

    def revoke(self, key_id: str) -> ApiKey:
        """Remove a key; it stops working at once, and so does the other half of a renewal in progress.

        Raises:
            ApiKeyError: If there is no such key.
        """
        with self._lock:
            self._ensure_loaded()
            key = self._keys.pop(key_id, None)
            if key is None:
                raise ApiKeyError("There is no such API key.")
            partners = {k.id for k in self._keys.values() if k.renews == key_id}
            if key.renews in self._keys:
                partners.add(key.renews)
            for partner in partners:
                del self._keys[partner]
            self._save()
        _LOGGER.info("API key '%s' (%s) revoked%s", key.name, key.id,
                     f", and with it {', '.join(sorted(partners))}" if partners else "")
        return key

    def authenticate(self, secret: str) -> ApiKey | None:
        """The key this secret belongs to, if it is current; None otherwise."""
        if not secret.startswith(KEY_PREFIX):
            return None
        digest = _digest(secret)
        with self._lock:
            self._ensure_loaded()
            key = next((k for k in self._keys.values() if secrets.compare_digest(k.digest, digest)), None)
            if key is None:
                return None
            if datetime.fromisoformat(key.expires_at) <= _now():
                return None
            user = self._users.get_user(key.owner)
            if user is None or user.role is not Role.ADMIN:
                return None
            self._note_use(key)
            if key.renews:
                retired, key.renews = key.renews, ""
                if self._keys.pop(retired, None) is not None:
                    _LOGGER.info("API key %s retired: %s, its renewal, is in use", retired, key.id)
                # On the event loop: written by a thread, as last use is.
                threading.Thread(target=self._save_quietly, args=(f"retire API key {retired}",),
                                 name="api-key-retire", daemon=True).start()
            return key

    def note_source(self, key: ApiKey, ip: str, agent: str) -> str | None:
        """Record where a key is used from.

        Returns:
            The address it was used from before, when this one differs - a key
            showing up somewhere new is worth telling its owner about. None on
            first use and when nothing changed.
        """
        agent = agent[:120]
        with self._lock:
            if (key.last_ip, key.last_agent) == (ip, agent):
                return None
            previous = key.last_ip
            key.last_ip, key.last_agent = ip, agent
        threading.Thread(target=self._save_use, args=(key.id,), name="api-key-last-used", daemon=True).start()
        return previous if previous and previous != ip else None

    def _note_use(self, key: ApiKey) -> None:
        key.last_used = _now().isoformat(timespec="seconds")
        if time.monotonic() - self._persisted_use.get(key.id, float("-inf")) < _LAST_USED_PERSIST_S:
            return
        self._persisted_use[key.id] = time.monotonic()
        # In a thread of its own: authenticate() runs on the event loop, and
        # an SD card write can take long enough to stall it.
        threading.Thread(target=self._save_use, args=(key.id,), name="api-key-last-used", daemon=True).start()

    def _save_use(self, key_id: str) -> None:
        self._save_quietly(f"record when API key {key_id} was used")

    def _save_quietly(self, what: str) -> None:
        """Save what no request waits for, unless the file changed since it was read.

        Such a change stands and is read at the next use.
        """
        with self._lock:
            if self._file_stamp() != self._stamp:
                return
            try:
                self._save()
            except ApiKeyError as err:
                _LOGGER.warning("Could not %s: %s", what, err)

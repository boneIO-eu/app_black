"""The controllers this one is paired with, and the key each of them gave it.

They are kept in ``controllers.json`` beside the configuration, for its owner
only: a key and a CA certificate are not configuration, and no editor, backup
or diagnostic bundle carries them. A controller is found by its serial however
that is spelled (``serial_key``).
"""

from __future__ import annotations

import json
import logging
import threading
from copy import deepcopy
from dataclasses import MISSING, asdict, dataclass, field, fields, replace
from datetime import UTC, datetime
from pathlib import Path

from boneio.core.atomic_file import write_atomically
from boneio.core.utils.naming import serial_key

_LOGGER = logging.getLogger(__name__)

CONTROLLERS_FILENAME = "controllers.json"


class ControllerStoreError(Exception):
    """The file of paired controllers could not be written."""


@dataclass(slots=True)
class PairedController:
    serial: str
    trust: str
    #: The certificate authority in PEM; None when the hostname is what is trusted.
    ca: str | None = field(repr=False)
    #: aioboneio ``Key.to_dict()``.
    key: dict[str, str] = field(repr=False)
    #: "outputs", "covers" and "inputs" of that controller.
    catalogue: dict[str, list[dict]]
    #: Where it was paired and what it is called, for adding it to the configuration without another code.
    host: str | None = None
    port: int | None = None
    name: str | None = None


_REQUIRED = tuple(f.name for f in fields(PairedController) if f.default is MISSING)
_OPTIONAL = tuple(f.name for f in fields(PairedController) if f.default is not MISSING)


def _parse(entry: object) -> PairedController:
    """An entry of the file, without the fields this version does not know.

    Raises:
        TypeError, KeyError: If the entry is not a controller.
    """
    controller = PairedController(
        **{name: entry[name] for name in _REQUIRED}, **{name: entry.get(name) for name in _OPTIONAL}
    )
    if not (
        isinstance(controller.serial, str)
        and isinstance(controller.trust, str)
        and isinstance(controller.ca, str | None)
        and isinstance(controller.key, dict)
        and isinstance(controller.catalogue, dict)
        and isinstance(controller.host, str | None)
        and isinstance(controller.port, int | None)
        and isinstance(controller.name, str | None)
    ):
        raise TypeError
    return controller


def _expired(controller: PairedController) -> bool:
    """Whether the key is past its expiry; a date that cannot be read is not."""
    try:
        return datetime.fromisoformat(controller.key["expires_at"]) <= datetime.now(UTC)
    except (KeyError, TypeError, ValueError):
        return False


class ControllerStore:
    """Loads and persists paired controllers; safe to call from any thread.

    What goes in and comes out is copied, and the file is read again when it
    changes.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        #: By ``serial_key``.
        self._controllers: dict[str, PairedController] = {}
        self._stamp: tuple[int, int] | None = None
        self._loaded = False
        self._lock = threading.RLock()

    @classmethod
    def beside(cls, config_file: str | Path) -> ControllerStore:
        """The store next to the configuration file."""
        return cls(Path(config_file).parent / CONTROLLERS_FILENAME)

    def get(self, serial: str) -> PairedController | None:
        """The controller of this serial, its key expired or not."""
        with self._lock:
            self._ensure_loaded()
            return deepcopy(self._controllers.get(serial_key(serial)))

    def output(self, serial: str, output_id: str) -> dict | None:
        """What is stored of one output of a controller; None if it is not known. As quick as ``key_id``."""
        controller = self._in_memory(serial)
        outputs = controller.catalogue.get("outputs", []) if controller is not None else []
        return deepcopy(next((entry for entry in outputs if entry.get("id") == output_id), None))

    def key_id(self, serial: str) -> str | None:
        """The id of the key stored for a controller; None if there is none.

        Once the file was read this takes neither the lock nor the disk, so it
        can be asked on the event loop: what is in memory is only replaced whole.
        """
        controller = self._in_memory(serial)
        return controller.key.get("id") if controller is not None else None

    def _in_memory(self, serial: object) -> PairedController | None:
        if not self._loaded:
            with self._lock:
                self._ensure_loaded()
        return self._controllers.get(serial_key(str(serial)))

    def put(self, controller: PairedController) -> None:
        """Store a controller in place of any of the same serial.

        Raises:
            ControllerStoreError: If the file cannot be read or written; nothing changes.
        """
        with self._lock:
            self._load_to_change()
            self._write(deepcopy(controller))

    def set_key(self, serial: str, key: dict[str, str], renewed: str | None = None) -> None:
        """Replace the key of a stored controller; one that renews the key of the id ``renewed``, only that one.

        Raises:
            KeyError: If there is no such controller, or it was paired again since: its key is another.
            ControllerStoreError: If the file cannot be read or written; nothing changes.
        """
        with self._lock:
            self._load_to_change()
            current = self._controllers[serial_key(serial)]
            if renewed is not None and current.key.get("id") != renewed:
                raise KeyError(serial)
            self._write(replace(current, key=deepcopy(key)))

    def set_catalogue(self, serial: str, catalogue: dict[str, list[dict]]) -> bool:
        """Replace the catalogue of a stored controller; False, and nothing written, if it is the same.

        Raises:
            KeyError: If there is no such controller.
            ControllerStoreError: If the file cannot be read or written; nothing changes.
        """
        with self._lock:
            self._load_to_change()
            current = self._controllers[serial_key(serial)]
            if current.catalogue == catalogue:
                return False
            self._write(replace(current, catalogue=deepcopy(catalogue)))
            return True

    def _file_stamp(self) -> tuple[int, int] | None:
        try:
            info = self._path.stat()
        except OSError:
            return None
        return (info.st_mtime_ns, info.st_size)

    def _load_to_change(self) -> None:
        """Load before a write, which would erase whatever is in a file that could not be read."""
        self._ensure_loaded()
        if not self._loaded:
            raise ControllerStoreError(f"Cannot read {self._path}")

    def _ensure_loaded(self) -> None:
        """Read the file again if it changed, or if it could not be opened the last time.

        No log line carries what is in the file, nor the text of an exception,
        which may quote it.
        """
        stamp = self._file_stamp()
        if self._loaded and stamp == self._stamp:
            return
        controllers: dict[str, PairedController] = {}
        entries: list = []
        opened = True
        if stamp is not None:
            try:
                entries = json.loads(self._path.read_text(encoding="utf-8"))["controllers"]
                if not isinstance(entries, list):
                    raise TypeError
            except OSError as err:
                opened = False
                if stamp != self._stamp:
                    _LOGGER.error("Cannot read %s, no controller is paired: %s", self._path, type(err).__name__)
            except (ValueError, TypeError, KeyError, RecursionError) as err:
                _LOGGER.error("Cannot read %s, no controller is paired: %s", self._path, type(err).__name__)
                entries = []
        for entry in entries:
            try:
                controller = _parse(entry)
            except (TypeError, KeyError):
                serial = entry.get("serial") if isinstance(entry, dict) else None
                _LOGGER.warning(
                    "Skipped a malformed entry in %s (serial %s)",
                    self._path,
                    serial if isinstance(serial, str) else "unknown",
                )
                continue
            controllers[serial_key(controller.serial)] = controller
        self._controllers, self._stamp, self._loaded = controllers, stamp, opened

    def _write(self, controller: PairedController) -> None:
        """Write the file with ``controller`` in it and without other expired keys, then take that as what is stored."""
        own = serial_key(controller.serial)
        controllers = {
            serial: other for serial, other in self._controllers.items() if serial == own or not _expired(other)
        }
        controllers[own] = controller
        try:
            payload = {"version": 1, "controllers": [asdict(c) for c in controllers.values()]}
            write_atomically(self._path, json.dumps(payload, indent=2), mode=0o600)
        except (OSError, TypeError, ValueError) as err:
            raise ControllerStoreError(f"Cannot write {self._path}: {type(err).__name__}") from err
        self._controllers, self._stamp = controllers, self._file_stamp()

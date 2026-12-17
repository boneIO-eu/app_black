"""Areas a client of the native API names, and the configuration entry behind a device.

On the wire an area is its name: area ids are the controller's own and mean
nothing to a client. Names are compared as Home Assistant compares area
names, ``casefold()`` with ASCII spaces removed and nothing else, so
"Salon Duży" and "salonduży" are one area and "Lazienka" and "Łazienka" two.

A device whose area a client may set is a child device of this controller,
``<serial>_<source>_<id>``. Its ``id`` is the item's id as its manager
derives it from the configuration entry, and ``entry_id`` derives it the
same way:

==================================  ===========================================================
Section                             Item id
==================================  ===========================================================
``output``                          ``id``; else ``boneio_output`` as written; else ``name``
                                    without accents and spaces
``output_group``                    ``id`` lowercased, spaces as ``_``, without accents and
                                    anything but ``a-z``, ``0-9``, ``_`` and ``-``
``cover``                           ``id`` without accents and spaces; else
                                    ``cover_<open_relay>_<close_relay>`` lowercased, spaces as ``_``
``cover_group``                     ``id`` without accents and spaces
``event``, ``binary_sensor``        ``id``; else ``boneio_input`` lowercased; else ``pin``
==================================  ===========================================================
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable
from typing import Any, Literal

from boneio.core.messaging.dispatch import PRIVATE_META_KEY
from boneio.core.native_api.entities import Entity
from boneio.core.utils.naming import slugify_id
from boneio.core.utils.util import sanitize_string, strip_accents

#: The longest area name a client may send, in characters.
MAX_AREA_NAME = 100
#: The most area names of one ``client_areas`` message the controller keeps.
MAX_CLIENT_AREAS = 1000
#: The section of each source whose devices' area a client may set; an input's follows its platform.
SUPPORTED = {"output": "output", "group": "output_group", "cover": "cover"}
_INPUT_SECTIONS = {"event": "event", "binary_sensor": "binary_sensor"}
#: Characters no area name holds: control characters, lone surrogates, and
#: line and paragraph separators, which YAML reads as line breaks.
_REFUSED = frozenset({"Cc", "Cs", "Zl", "Zp"})


def normalize(name: str) -> str:
    """The form in which two area names are the same area."""
    return name.casefold().replace(" ", "")


def clean_name(raw: object) -> str | None:
    """``raw`` stripped, if it can name an area: a string of 1 to MAX_AREA_NAME characters, none refused."""
    if not isinstance(raw, str):
        return None
    name = raw.strip()
    if not name or len(name) > MAX_AREA_NAME:
        return None
    if any(unicodedata.category(char) in _REFUSED for char in name):
        return None
    return name


def client_areas(raw: list[str]) -> list[str]:
    """The area names of a ``client_areas`` message as kept: cleaned, the first of names that compare equal, at most MAX_CLIENT_AREAS."""
    kept: dict[str, str] = {}
    for item in raw:
        name = clean_name(item)
        if name is not None:
            kept.setdefault(normalize(name), name)
        if len(kept) == MAX_CLIENT_AREAS:
            break
    return list(kept.values())


def find_area(areas: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    """The first area, in configuration order, whose name is ``name`` as Home Assistant compares them."""
    wanted = normalize(name)
    return next((area for area in areas if normalize(str(area.get("name", ""))) == wanted), None)


def new_area_id(areas: list[dict[str, Any]], name: str) -> str:
    """An id for a new area called ``name``: never empty, and none of ``areas`` has it."""
    base = slugify_id(name) or "area"
    taken = {str(area.get("id")) for area in areas}
    candidate, suffix = base, 2
    while candidate in taken:
        candidate, suffix = f"{base}_{suffix}", suffix + 1
    return candidate


def target_of(entities: Iterable[Entity], device: str) -> tuple[str, str, str] | Literal["unsupported"] | None:
    """What stands behind ``device``: (source, section, item id), ``"unsupported"``, or None for no such device.

    Only a child device of an output, group, cover or input of this
    controller is supported; the controller, a Modbus or CAN device and
    anything on one, a template and irrigation are not.
    """
    entities = list(entities)
    own = [entity for entity in entities if entity.device["id"] == device]
    if not own:
        # A CAN device whose entities each have a device of their own.
        return "unsupported" if any(e.via is not None and e.via["id"] == device for e in entities) else None
    entity = own[0]
    meta = entity.config.get(PRIVATE_META_KEY) or {}
    source = meta.get("source")
    section = _INPUT_SECTIONS.get(entity.platform) if source == "input" else SUPPORTED.get(source)
    if entity.device["kind"] != "child" or section is None or meta.get("id") is None:
        return "unsupported"
    return source, section, str(meta["id"])


def entry_id(section: str, entry: Any) -> str | None:
    """The id the manager of ``section`` registers ``entry`` under, as the table above says; None if it has none."""
    if not isinstance(entry, dict):
        return None
    if section == "output":
        if "id" in entry:
            return str(entry["id"])
        if "boneio_output" in entry:
            return str(entry["boneio_output"])
        return strip_accents(str(entry["name"])) if entry.get("name") else None
    if section == "output_group":
        return sanitize_string(str(entry["id"])) if entry.get("id") else None
    if section == "cover_group":
        return strip_accents(str(entry["id"])) if entry.get("id") else None
    if section == "cover":
        if entry.get("id"):
            return strip_accents(str(entry["id"]))
        return f"cover_{entry.get('open_relay', '')}_{entry.get('close_relay', '')}".lower().replace(" ", "_")
    if section in _INPUT_SECTIONS:
        if "id" in entry:
            return str(entry["id"])
        if "boneio_input" in entry:
            return str(entry["boneio_input"]).lower()
        return str(entry["pin"]) if entry.get("pin") else None
    return None

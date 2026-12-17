"""Which areas the configuration points at, and whether each one exists.

An entry names its area by id in ``area``; the ids that exist are the ones in
the ``areas`` section. A save refuses a reference to an area that is not
there, so the file never holds one; a file edited by hand may, and loading it
only warns (see :func:`warn_dangling_areas`): the device is then announced
without an area, as Home Assistant discovery over MQTT always did.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Any

_LOGGER = logging.getLogger(__name__)

#: The sections whose entries carry an ``area``.
AREA_SECTIONS = (
    "output",
    "output_group",
    "cover",
    "cover_group",
    "event",
    "binary_sensor",
    "remote_inputs",
    "remote_outputs",
    "template",
    "threshold",
    "virtual_switch",
    "irrigation",
    "sensor",
    "adc",
    "modbus_devices",
    "virtual_energy_sensor",
)

_LABEL_KEYS = ("id", "name", "boneio_output", "boneio_input", "pin", "address")


def _label(entry: Mapping[str, Any]) -> str:
    for key in _LABEL_KEYS:
        if entry.get(key):
            return str(entry[key])
    return "without a name"


def dangling_area_errors(config: Mapping[str, Any], sections: Iterable[str] = AREA_SECTIONS) -> list[str]:
    """One ``path: message`` line per entry whose ``area`` is not in ``config['areas']``.

    Args:
        config: Sections by name; the ones this does not look at may be absent.
        sections: Which sections' entries to check.

    Returns:
        The lines, naming the area and the device; empty when every reference holds.
    """
    areas = config.get("areas")
    known = {str(a["id"]) for a in areas if isinstance(a, Mapping) and a.get("id") is not None} if isinstance(areas, list) else set()
    errors = []
    for section in sections:
        entries = config.get(section)
        for index, entry in enumerate(entries if isinstance(entries, list) else []):
            area = entry.get("area") if isinstance(entry, Mapping) else None
            if area not in (None, "") and str(area) not in known:
                errors.append(
                    f"{section}[{index}].area: there is no area '{area}' ({section} '{_label(entry)}' is in it); "
                    "add it to areas or clear the field."
                )
    return errors


def warn_dangling_areas(config: Mapping[str, Any]) -> None:
    """Say in the log, once per entry, which areas a loaded config names that it does not have."""
    for line in dangling_area_errors(config):
        _LOGGER.warning("%s Its device is left without an area.", line)

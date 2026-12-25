"""Migration v5: Convert 'ina219' OLED screen name to generic 'ina'.

Before: oled.screens: [- ina219]
After:  oled.screens: [- ina]
"""

from __future__ import annotations

import logging

import yaml

from boneio.core.config.migrations import edit_scalars, in_place_of, register_migration

_LOGGER = logging.getLogger(__name__)


def _persist_ina_screen(config_file: str) -> None:
    """Rename the screen in the file. Left as it is, it still shows: both names are read."""

    def change(_section: str, oled: yaml.Node) -> list[tuple[int, int, str]]:
        pairs = oled.value if isinstance(oled, yaml.MappingNode) else []
        screens = [item for key, value in pairs if key.value == "screens" for item in value.value]
        return [in_place_of(item, "ina") for item in screens if isinstance(item, yaml.ScalarNode) and item.value == "ina219"]

    edit_scalars(config_file, ("oled",), change, migrate_v5_ina_screen)


@register_migration(
    version=5,
    name="Convert OLED screen name 'ina219' to generic 'ina'",
    migrate_file=_persist_ina_screen,
)
def migrate_v5_ina_screen(doc: dict) -> dict:
    """Replace 'ina219' with 'ina' in oled.screens list.

    Args:
        doc: Raw config dictionary.

    Returns:
        Migrated config dictionary.
    """
    oled = doc.get("oled")
    if isinstance(oled, dict):
        screens = oled.get("screens")
        if isinstance(screens, list) and "ina219" in screens:
            doc["oled"]["screens"] = [
                "ina" if s == "ina219" else s for s in screens
            ]
            _LOGGER.info("Migrated oled.screens: replaced 'ina219' with 'ina'")
    return doc

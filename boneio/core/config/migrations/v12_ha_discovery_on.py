"""Migration v12: MQTT discovery stays on where it was always published.

Until 1.7 the "Enable HA Autodiscovery" switch did not stop the discovery
messages: a config with ``mqtt.ha_discovery.enabled: false`` had its entities
in Home Assistant all the same. From 1.7 the switch keeps discovery off the
broker, so such a config would stop updating its entities. The explicit
``false`` becomes ``true``, and the controller goes on publishing what it
always has; whoever wants discovery off switches it off again.

Before:
    ha_discovery:
      enabled: no  # off
After:
    ha_discovery:
      enabled: true  # off

Only that one scalar changes, in config.yaml or the file ``mqtt`` is
``!include``d from, so comments and ``!secret`` survive. A missing key, a
``null`` and a ``true`` are left as they are. The changed file is copied to
``backups/<name>.pre-v12`` first, and an edit that does not read back as
intended is undone; the files then keep their config_version, so each start
turns discovery on in memory and tries the files again.
"""

from __future__ import annotations

import copy
import logging
import shutil
from pathlib import Path

from boneio.core.atomic_file import write_atomically
from boneio.core.config.migrations import register_migration
from boneio.core.config.migrations.v8_dead_entries import _change, _node_at, _section_roots

_LOGGER = logging.getLogger(__name__)


def discovery_switched_off(doc: dict) -> bool:
    """Whether the config says ``mqtt.ha_discovery.enabled: false`` in so many words."""
    mqtt = doc.get("mqtt")
    discovery = mqtt.get("ha_discovery") if isinstance(mqtt, dict) else None
    return isinstance(discovery, dict) and discovery.get("enabled") is False


@register_migration(
    version=12,
    name="MQTT discovery stays on where it was always published",
    migrate_file=lambda config_file: _persist(config_file),
)
def migrate_v12_ha_discovery_on(doc: dict) -> dict:
    """Make the in-memory config what the files will hold after _persist."""
    if discovery_switched_off(doc):
        doc["mqtt"]["ha_discovery"]["enabled"] = True
        _LOGGER.warning("Config migration v12: mqtt.ha_discovery.enabled set to true")
    return doc


def _persist(config_file: str) -> bool | None:
    """Write the change into the file holding ``mqtt``; False when the files are left as they were."""
    from boneio.core.config.yaml_util import load_yaml_file

    main = Path(config_file)
    doc = load_yaml_file(str(main))
    if not discovery_switched_off(doc):
        return None

    file, root = _section_roots(main).get("mqtt", (None, None))
    node, key = _node_at(root, ("ha_discovery", "enabled")) if root is not None else (None, None)
    text = file.read_text(encoding="utf-8") if file is not None else ""
    lines = text.splitlines(keepends=True)
    change = _change(lines, node, key, "true") if node is not None else None
    if change is None:
        _LOGGER.warning("Config migration v12: mqtt.ha_discovery.enabled needs setting to true by hand")
        return False
    start, end, replacement = change
    lines[start:end] = replacement

    backup = main.parent / "backups" / f"{file.name}.pre-v12"
    backup.parent.mkdir(exist_ok=True)
    shutil.copy2(file, backup)
    write_atomically(file, "".join(lines))
    expected = copy.deepcopy(doc)
    expected["mqtt"]["ha_discovery"]["enabled"] = True
    try:
        applied = load_yaml_file(str(main)) == expected
    except Exception:  # noqa: BLE001 - a file that does not load is as wrong as one that reads back otherwise
        applied = False
    if not applied:
        # The file does not read back as intended: put it back; the controller
        # still publishes discovery, from the in-memory migration.
        write_atomically(file, text)
        _LOGGER.error("Config migration v12 did not apply cleanly; %s is as it was", file.name)
        return False
    _LOGGER.warning("Config migration v12 changed %s (copy in backups/)", file.name)
    return None

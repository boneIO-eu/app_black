"""Configuration migration system for boneIO.

Migrations are versioned and executed once per config file.
The config_version field in the boneio section tracks which
migrations have already been applied.

Each migration module registers itself via the @register_migration decorator.
"""

from __future__ import annotations

import logging
import shutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from yaml import YAMLError

from boneio.core.atomic_file import write_atomically

_LOGGER = logging.getLogger(__name__)

# Current schema version — bump this when adding new migrations
CURRENT_SCHEMA_VERSION = 12

#: The field beside config_version that :func:`migrations_left` reads.
LEFT = "migrations_left"

#: The first app version that starts on a file with something of v8 or v9 still
#: to be written; an earlier one takes the config_version at its word.
LEFT_APP_VERSION = "1.7.0dev8"

#: What ``migrations_left`` calls the second step of v11, which waits by itself.
DURATIONS_LEFT = 1102

#: The migration a save of a section settles, though it is still to be written:
#: what it adds was shown to whoever saved, so what they saved is their decision.
SETTLED_BY_SAVE = {"output": 10, "mqtt": 12, "remote_inputs": DURATIONS_LEFT}

# Minimum app version that introduced each schema version.
# Used by the WebUI to warn before rolling back to an incompatible version.
SCHEMA_VERSION_APP_MAP: dict[int, str] = {
    0: "1.0.0",       # original schema
    1: "1.2.0dev1",   # proxy_port rename
    2: "1.3.0dev1",   # transition timeperiod
    3: "1.3.0dev7",   # irrigation section
    4: "1.5.0dev13",  # WLED effects/palettes → JSON cache
    5: "1.5.0dev35",  # OLED screen name: ina219 → ina
    6: "1.6.0dev15",  # gpio_mode, clear_message removed from inputs
    7: "1.6.0dev16",  # MQTT password moved to secrets.yaml
    8: "1.7.0dev1",   # dead actions, overridden pins, sub-second Modbus intervals removed
    9: "1.7.0dev1",   # modbus section → list of buses
    10: "1.7.0dev1",  # buzzer output on 1.1
    11: "1.7.0dev1",  # remote_output/remote_cover/*_over_mqtt → remote_outputs + output/cover action
    12: "1.7.0dev1",  # an explicit mqtt.ha_discovery.enabled: false → true
}


@dataclass
class Migration:
    """A single config migration step.

    Attributes:
        version: Target schema version after this migration.
        name: Human-readable description.
        migrate_dict: Transforms the raw config dict in memory.
        migrate_file: Optional — persists changes directly in the YAML file.
            Returning False, or raising, means that a file still has the old
            shape: the migration then goes into ``migrations_left`` and runs
            again, in memory and on the files, at the next start.
        left_as: Its number in ``migrations_left``, when another step has its version.
    """

    version: int
    name: str
    migrate_dict: Callable[[dict], dict]
    migrate_file: Callable[[str], bool | None] | None = None
    left_as: int | None = None


# Global ordered registry of migrations
_MIGRATIONS: list[Migration] = []


def register_migration(
    version: int,
    name: str,
    migrate_file: Callable[[str], bool | None] | None = None,
    left_as: int | None = None,
) -> Callable:
    """Decorator to register a dict migration function.

    Args:
        version: Target schema version after this migration.
        name: Human-readable description.
        migrate_file: Optional file-level persistence function.
        left_as: See :class:`Migration`.

    Returns:
        Decorator that registers the function and returns it unchanged.
    """

    def decorator(fn: Callable[[dict], dict]) -> Callable[[dict], dict]:
        _MIGRATIONS.append(
            Migration(
                version=version,
                name=name,
                migrate_dict=fn,
                migrate_file=migrate_file,
                left_as=left_as,
            )
        )
        # Keep sorted by version
        _MIGRATIONS.sort(key=lambda m: m.version)
        return fn

    return decorator


def get_config_version(doc: dict) -> int:
    """Read config_version from the boneio section (default 0).

    Args:
        doc: Raw config dict.

    Returns:
        Current config version number.
    """
    boneio = doc.get("boneio")
    if isinstance(boneio, dict):
        return boneio.get("config_version", 0)
    return 0


def migrations_left(doc: dict) -> set[int]:
    """Versions of the migrations whose change is not in the files yet, though config_version is past them.

    They are kept by themselves, since a config held at an older version for
    one of them would have the others done again: v12 would turn discovery
    back on at every start.
    """
    boneio = doc.get("boneio")
    left = boneio.get(LEFT) if isinstance(boneio, dict) else None
    return {version for version in left if isinstance(version, int)} if isinstance(left, list) else set()


def left_is_readable(doc: dict) -> bool:
    """Whether what the boneio section says of :func:`migrations_left` is a list of numbers, or nothing at all."""
    boneio = doc.get("boneio")
    left = boneio.get(LEFT, []) if isinstance(boneio, dict) else []
    return isinstance(left, list) and all(isinstance(version, int) for version in left)


def refused_shapes(doc: dict) -> set[int]:
    """8 and 9 where the config still has the shape they change, which no section model takes."""
    from boneio.core.config.migrations.v8_dead_entries import refused

    return ({8} if refused(doc) else set()) | ({9} if isinstance(doc.get("modbus"), dict) else set())


def settle(config_file: str, version: int) -> None:
    """Take a migration off what is still to be written; a file that cannot be changed keeps it, with a warning."""
    from boneio.core.config.yaml_patch import YamlPatchError, set_mapping_values
    from boneio.core.config.yaml_util import stored_boneio

    try:
        left = migrations_left({"boneio": stored_boneio(config_file)})
        if version in left:
            set_mapping_values(config_file, "boneio", {LEFT: sorted(left - {version})})
    except (YamlPatchError, YAMLError, OSError, ValueError) as err:
        _LOGGER.warning("Config migration v%d is still to be written, though a save settled it: %s", version, err)


def _has_legacy_fields(doc: dict) -> bool:
    """Check if the config contains deprecated fields that need migration.

    Used to distinguish between a truly old config (needs migrations)
    and a fresh config that simply lacks config_version.

    Args:
        doc: Raw config dict.

    Returns:
        True if deprecated fields are found, False otherwise.
    """
    # v1: nginx_proxy_port or modbus_sensors
    web = doc.get("web")
    if isinstance(web, dict) and "nginx_proxy_port" in web:
        return True
    if "modbus_sensors" in doc:
        return True

    # v2: float transition values in events/binary_sensors
    for section_key in ("event", "binary_sensor"):
        items = doc.get(section_key)
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                actions = item.get("actions")
                if isinstance(actions, dict):
                    for action_list in actions.values():
                        if isinstance(action_list, list):
                            for action in action_list:
                                if isinstance(action, dict):
                                    val = action.get("transition")
                                    if isinstance(val, (int, float)):
                                        return True

    # v4: inline WLED effects/palettes in remote_devices
    remote_devices = doc.get("remote_devices")
    if isinstance(remote_devices, list):
        for dev in remote_devices:
            if isinstance(dev, dict) and dev.get("protocol") == "wled":
                wled = dev.get("wled")
                if isinstance(wled, dict) and (
                    "effects" in wled or "palettes" in wled
                ):
                    return True

    # v5: deprecated 'ina219' screen name in oled.screens
    oled = doc.get("oled")
    if isinstance(oled, dict):
        screens = oled.get("screens")
        if isinstance(screens, list) and "ina219" in screens:
            return True

    # v6: dead gpio_mode / clear_message keys on inputs
    for section_key in ("event", "binary_sensor"):
        items = doc.get(section_key)
        if isinstance(items, list) and any(
            isinstance(item, dict) and ("gpio_mode" in item or "clear_message" in item)
            for item in items
        ):
            return True

    # v7: a broker password written in the config itself. A value that came
    # through !secret is a SecretStr, so only a plain one counts.
    from boneio.core.config.yaml_util import SecretStr

    mqtt = doc.get("mqtt")
    if isinstance(mqtt, dict):
        password = mqtt.get("password")
        if password not in (None, "") and not isinstance(password, SecretStr):
            return True

    # v9: the single modbus section, now a list of buses
    if isinstance(doc.get("modbus"), dict):
        return True

    # v10: a 1.1 config whose outputs lack the buzzer
    from boneio.core.config.migrations.v10_buzzer import needs_buzzer

    if needs_buzzer(doc):
        return True

    # v11: actions that reach another device's output or cover directly
    from boneio.core.config.migrations.v11_remote_actions import has_legacy_actions

    if has_legacy_actions(doc):
        return True

    # v11: a delay in seconds without a unit
    from boneio.core.config.migrations.v11_remote_input_seconds import has_bare_durations

    if has_bare_durations(doc):
        return True

    # v12: discovery switched off in so many words
    from boneio.core.config.migrations.v12_ha_discovery_on import discovery_switched_off

    if discovery_switched_off(doc):
        return True

    # v8: entries that never ran and the section models refuse
    from boneio.core.config.migrations.v8_dead_entries import _fixes, has_pins

    return has_pins(doc) or bool(_fixes(doc))


def run_migrations(
    doc: dict,
    from_version: int | None = None,
    config_file: str | None = None,
) -> tuple[dict, int]:
    """Run all pending migrations on a config dict.

    Args:
        doc: Raw config dict (will be mutated in place).
        from_version: Override starting version (default: read from doc).
        config_file: If provided, also persist file-level migrations
                     and update config_version in the file.

    Returns:
        Tuple of (migrated dict, new config_version).
    """
    if from_version is None:
        from_version = get_config_version(doc)

    left = migrations_left(doc)
    if from_version >= CURRENT_SCHEMA_VERSION and not left:
        return doc, from_version

    # Fresh config without config_version: check if it actually needs migration.
    # If no deprecated fields exist, this is a new install — skip all migrations
    # and stamp with CURRENT_SCHEMA_VERSION directly.
    if from_version == 0 and not _has_legacy_fields(doc):
        _LOGGER.debug(
            "Fresh config detected (no legacy fields), "
            "setting config_version to %d",
            CURRENT_SCHEMA_VERSION,
        )
        if "boneio" not in doc or not isinstance(doc.get("boneio"), dict):
            doc["boneio"] = {}
        doc["boneio"]["config_version"] = CURRENT_SCHEMA_VERSION
        if config_file:
            try:
                _persist_config_version(config_file, CURRENT_SCHEMA_VERSION)
            except Exception as e:
                _LOGGER.error("Failed to persist config_version: %s", e)
        return doc, CURRENT_SCHEMA_VERSION

    applied: list[str] = []
    before = (from_version, left)
    left = set(left)

    for migration in _MIGRATIONS:
        number = migration.left_as or migration.version
        if migration.version <= from_version and number not in left:
            continue
        if migration.version > CURRENT_SCHEMA_VERSION:
            break

        _LOGGER.info(
            "Running migration v%d: %s", migration.version, migration.name
        )
        doc = migration.migrate_dict(doc)
        applied.append(f"v{migration.version}: {migration.name}")

        # Persist file-level changes
        if config_file and migration.migrate_file:
            try:
                done = migration.migrate_file(config_file) is not False
            except Exception as e:
                done = False
                _LOGGER.error(
                    "Failed to persist migration v%d to file: %s",
                    migration.version,
                    e,
                )
            left = left - {number} if done else left | {number}

    new_version = max(CURRENT_SCHEMA_VERSION, from_version)

    if applied:
        _LOGGER.info("Migrations applied: %s", ", ".join(applied))

        # Persist config_version to file
        if config_file and (new_version, left) != before:
            try:
                _persist_config_version(config_file, new_version, left if left or before[1] else None)
            except Exception as e:
                _LOGGER.error("Failed to persist config_version: %s", e)

    # Update in-memory dict
    if "boneio" not in doc or not isinstance(doc.get("boneio"), dict):
        doc["boneio"] = {}
    doc["boneio"]["config_version"] = new_version
    if left or LEFT in doc["boneio"]:
        doc["boneio"][LEFT] = sorted(left)

    return doc, new_version


def _persist_config_version(config_file: str, version: int, left: set[int] | None = None) -> None:
    """Write config_version into the boneio section, wherever and however it is written.

    A form that cannot be edited safely stays as it is, with a warning: the
    migrations then run again, in memory, at every start.

    Args:
        config_file: Path to the YAML config file.
        version: New config_version value to write.
        left: What :func:`migrations_left` is to be, in the same write; None to say nothing of it.
    """
    from boneio.core.config.yaml_patch import YamlPatchError, set_mapping_values

    values: dict[str, Any] = {"config_version": version}
    if left is not None:
        values[LEFT] = sorted(left)
    try:
        set_mapping_values(config_file, "boneio", values)
    except YamlPatchError as err:
        _LOGGER.warning("config_version: %d could not be written (%s). The configuration works; until the line stands "
                        "in the boneio section every start checks and migrates it again", version, err)
        return
    _LOGGER.info("Persisted config_version: %d to %s", version, config_file)


def replace_files(main: Path, version: int, texts: dict[Path, str], expected: dict) -> bool:
    """Write the files a migration changed, if the configuration then reads as it should.

    They are read together before the first is written, and written in the
    order of ``texts``: a start after any of them, with the rest unwritten,
    has to load what is there. Each is copied to ``backups/`` first.

    Args:
        main: config.yaml.
        version: The migration's.
        texts: The new text of each file; config.yaml or one it includes.
        expected: The whole configuration as it should read.

    Returns:
        False when the files would not read so, and are as they were.

    Raises:
        OSError: A file could not be written; those before it are.
    """
    from boneio.core.config.yaml_patch import with_mark_of
    from boneio.core.config.yaml_util import load_yaml_texts

    try:
        right = load_yaml_texts(str(main), texts) == expected
    except Exception:  # noqa: BLE001 - a text that does not load is as wrong as one that reads otherwise
        right = False
    names = ", ".join(file.name for file in texts)
    if not right:
        _LOGGER.warning("Config migration v%d: %s would not read back as intended; left as it is", version, names)
        return False
    for file, text in texts.items():
        backup = main.parent / "backups" / f"{_backup_name(file, main.parent)}.pre-v{version}"
        try:
            backup.parent.mkdir(exist_ok=True)
            shutil.copy2(file, backup)
        except OSError as err:
            # The new text is read back and written whole: a copy is a comfort, not a condition.
            _LOGGER.warning("Config migration v%d: no copy of %s in backups/: %s", version, file.name, err)
        write_atomically(file, with_mark_of(file, text))
    _LOGGER.warning("Config migration v%d changed %s (copies in backups/)", version, names)
    return True


#: What migrations took out of the files in this process, by config.yaml: see :func:`note_taken_out`.
_TAKEN_OUT: dict[str, list[dict[str, str]]] = {}


def note_taken_out(main: Path, version: int, doc: dict, gone: Iterable[tuple[tuple, Path]]) -> None:
    """Remember the actions a migration took out of the files, for the panel to say where the originals are.

    Args:
        main: config.yaml.
        version: The migration's.
        doc: The configuration before it.
        gone: Where in ``doc`` each action was, and the file it was in.
    """
    from boneio.core.config.at_start import name_of, place_of, told_of

    for (section, i, *place), file in gone:
        copy = f"{_backup_name(file, main.parent)}.pre-v{version}"
        kept = (main.parent / "backups" / copy).is_file()
        _TAKEN_OUT.setdefault(str(main.resolve()), []).append(told_of(
            "taken_out" if kept else "taken_out_no_copy", section, name_of(doc[section][i], i), place_of(place),
            copy if kept else "",
        ))


def taken_out_of(config_file: str) -> list[dict[str, str]]:
    """What was taken out of these files since the process started, as the panel shows it; told once."""
    return _TAKEN_OUT.pop(str(Path(config_file).resolve()), [])


def _backup_name(file: Path, config_dir: Path) -> str:
    """The path under the config folder, so two includes of one name in different folders keep a copy each."""
    try:
        return "__".join(file.relative_to(config_dir).parts)
    except ValueError:
        return file.name


def rewrite(file: Path | str, text: str, migrate: Callable[[dict], dict], section: str | None = None) -> bool:
    """Write a migrated file, unless that changes more than the migration does.

    Args:
        file: config.yaml or the file one of its sections is kept in.
        text: The new text.
        migrate: The migration: the file as it is and the new text have to be
            the same configuration to it.
        section: The section, when ``file`` holds only that.

    Returns:
        False when the text does not load or says something else; the file is as it was.
    """
    from boneio.core.config.yaml_patch import YamlPatchError, replace_text

    def migrated(content: Any) -> Any:
        return migrate({section: content} if section else content)

    try:
        replace_text(file, text, lambda before, after: migrated(before) == migrated(after))
    except YamlPatchError as err:
        _LOGGER.warning("Config migration: %s", err)
        return False
    return True


def in_place_of(node: Any, new: str) -> tuple[int, int, str]:
    """An edit for :func:`edit_scalars`: ``new`` where ``node`` is written."""
    return node.start_mark.index, node.end_mark.index, new


def edit_scalars(
    config_file: str,
    sections: tuple[str, ...],
    change: Callable[[str, Any], list[tuple[int, int, str]]],
    migrate: Callable[[dict], dict],
) -> bool:
    """Replace keys or values of some sections in place, in whichever file and form they are written.

    Args:
        config_file: Path to config.yaml.
        sections: Top-level sections to look in.
        change: Gets a section's name and its YAML node; returns (start, end, new text) in its file.
        migrate: As in :func:`rewrite`.

    Returns:
        False when a file was left as it was though something in it needs changing.
    """
    from boneio.core.config.migrations.v8_dead_entries import _section_roots
    from boneio.core.config.yaml_patch import read_exactly

    done = True
    roots = _section_roots(Path(config_file))
    for file in dict.fromkeys(roots[name][0] for name in sections if name in roots):
        held = [name for name in sections if name in roots and roots[name][0] == file]
        edits = [edit for name in held for edit in change(name, roots[name][1])]
        if not edits:
            continue
        text = read_exactly(file)
        for start, end, new in sorted(edits, reverse=True):
            text = text[:start] + new + text[end:]
        done &= rewrite(file, text, migrate, None if file == Path(config_file) else held[0])
    return done


# Import migration modules to trigger registration
from boneio.core.config.migrations import (
    v1_proxy_port,  # noqa: E402, F401
    v2_transition,  # noqa: E402, F401
    v4_wled_cache,  # noqa: E402, F401
    v5_ina_screen,  # noqa: E402, F401
    v6_input_keys,  # noqa: E402, F401
    v7_mqtt_password_secret,  # noqa: E402, F401
    v8_dead_entries,  # noqa: E402, F401
    v9_modbus_buses,  # noqa: E402, F401
    v10_buzzer,  # noqa: E402, F401
    v11_remote_actions,  # noqa: E402, F401
    v11_remote_input_seconds,  # noqa: E402, F401
    v12_ha_discovery_on,  # noqa: E402, F401
)

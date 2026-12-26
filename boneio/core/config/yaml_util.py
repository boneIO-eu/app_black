import contextlib
import copy
import fnmatch
import functools
import io
import logging
import os
import re
import threading
import time
import traceback
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import yaml
from yaml import MarkedYAMLError, YAMLError, dump, load

from boneio.const import OUTPUT, VIRTUAL_SWITCH
from boneio.core.atomic_file import write_atomically
from boneio.core.config.sections import PROTECTED_FILENAMES
from boneio.core.config.write_lock import CONFIG_WRITE_LOCK
from boneio.core.config.yaml_compat import FastSafeDumper, FastSafeLoader
from boneio.core.utils import TimePeriod
from boneio.core.utils.naming import resolve_id
from boneio.exceptions import HIDDEN, ConfigurationException, Reason, joined
from boneio.version import __version__

if TYPE_CHECKING:
    from boneio.core.config.yaml_patch import SectionText

_LOGGER = logging.getLogger(__name__)

SECRET_YAML = "secrets.yaml"
_SECRET_VALUES = {}
#: Names of every secret a YAML load resolved, whatever its type — so the cache
#: can tell a secret it kept as a reference from one validation turned into a
#: number and it had to keep by value.
_SECRET_NAMES_LOADED: set[str] = set()


class SecretStr(str):
    """A string that came from ``!secret``, and knows which secret it was.

    The config cache holds the validated config. It used to hold it with every
    secret already substituted — the passwords sat in ``.cache.pkl``, and
    secrets.yaml was not part of the cache key, so changing a password there did
    nothing until some other edit invalidated the cache. The cache now stores a
    :class:`_SecretRef` in place of each ``SecretStr`` and resolves it against
    secrets.yaml as it is read back. Validation keeps the subclass (it checks
    type, it does not copy), which is what lets the cache find them.
    """

    secret_name: str

    def __new__(cls, value: str, name: str) -> "SecretStr":
        obj = super().__new__(cls, value)
        obj.secret_name = name
        return obj

    def __reduce__(self):
        # Anything else that pickles a config gets the plain value, never a
        # boneIO type that another build may not define.
        return (str, (str(self),))


class _SecretRef:
    """What the config cache stores instead of a secret's value."""

    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name

#: Anything that makes a cache unreadable by *this* build, as opposed to
#: corrupt. The payload is a pickle of boneIO objects, so a build that moved or
#: renamed a class fails on the import or the attribute lookup rather than on
#: the bytes; ``TypeError`` covers a class that still exists but no longer
#: reconstructs from the arguments it was pickled with. All of them mean the
#: same thing — throw the cache away and validate normally. ``pickle`` is
#: imported lazily, so ``pickle.PickleError`` is added at the ``except`` itself.
_CACHE_FOREIGN_BUILD_ERRORS = (
    ImportError,  # ModuleNotFoundError is a subclass
    AttributeError,
    TypeError,
    EOFError,
)

# ── YAML write serialization & background save tracking ──────────────────
# Shared with yaml_patch: both rewrite the same files.
_yaml_write_lock = CONFIG_WRITE_LOCK
# Cache for board configs to avoid loading them multiple times
_BOARD_CONFIG_CACHE = {}


def _get_modbus_device_models() -> list[str]:
    """Scan modbus/devices/ directory and return filenames as model keys.

    Only does os.walk (no JSON parsing) — <1ms even on BeagleBone.
    """
    devices_dir = os.path.normpath(os.path.join(os.path.dirname(__file__), "../../modbus/devices"))
    models = []
    if os.path.isdir(devices_dir):
        for root, dirs, files in os.walk(devices_dir):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for fname in files:
                if fname.endswith(".json"):
                    models.append(fname[:-5])
    return sorted(models)


def _get_board_config(board_file: str):
    """Get board config from cache or load it if not cached."""
    global _BOARD_CONFIG_CACHE
    if board_file not in _BOARD_CONFIG_CACHE:
        _LOGGER.debug(f"Loading board config from file: {board_file}")
        _BOARD_CONFIG_CACHE[board_file] = load_yaml_file(board_file)
    return _BOARD_CONFIG_CACHE[board_file]


def clear_config_cache(config_file: str | None = None, clear_static: bool = False):
    """Clear cached YAML configs.

    Removes the validated config disk cache (.cache.pkl) for the given config
    file. The board config cache holds read-only package files that never
    change while boneIO runs, so it is kept unless *clear_static* is set.

    Args:
        config_file: Path to config file whose disk cache should be removed.
                     If None, no disk cache is removed.
        clear_static: Also drop the in-memory board config cache.
    """
    if clear_static:
        _BOARD_CONFIG_CACHE.clear()
    if config_file:
        cache_path = config_file + ".cache.pkl"
        try:
            os.remove(cache_path)
            _LOGGER.info("Config disk cache removed: %s", cache_path)
        except FileNotFoundError:
            pass
        except OSError as e:
            _LOGGER.debug("Could not remove config cache: %s", e)
    _LOGGER.info("Config cache cleared")


class TimePeriodDumper(FastSafeDumper):
    """Custom dumper that cleanly serializes TimePeriod objects as strings."""

    pass


def represent_time_period(dumper, data):
    return dumper.represent_scalar("tag:yaml.org,2002:str", str(data))


TimePeriodDumper.add_representer(TimePeriod, represent_time_period)


class OnOneLine(list):
    """A list written as ``[1, 2]``, whatever is around it."""


TimePeriodDumper.add_representer(
    OnOneLine, lambda dumper, data: dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=True)
)


def _represent_secret_str(dumper, data):
    # Written as the plain string it always was: a SecretStr only exists so the
    # config cache can keep secrets out of .cache.pkl, and must not change what
    # a save puts in a YAML file.
    return dumper.represent_scalar("tag:yaml.org,2002:str", str(data))


for _dumper in {TimePeriodDumper, FastSafeDumper, yaml.SafeDumper, yaml.Dumper}:
    _dumper.add_representer(SecretStr, _represent_secret_str)

# A section save puts a field that referred to secrets.yaml back as the reference.
TimePeriodDumper.add_representer(_SecretRef, lambda dumper, ref: dumper.represent_scalar("!secret", ref.name))


def _refuse_protected(path: str, node: yaml.Node) -> None:
    """Raise if *path* names a file that holds keys or passwords, itself or through a link.

    Raises:
        MarkedYAMLError: At the tag that named it; the file is not opened.
    """
    if {os.path.basename(path), os.path.basename(os.path.realpath(path))} & PROTECTED_FILENAMES:
        raise MarkedYAMLError(
            context="while including a file",
            problem=f"{path} holds keys or passwords and cannot be included",
            problem_mark=node.start_mark,
        )


class BoneIOLoader(FastSafeLoader):
    """Loader which support for include in yaml files."""

    def __init__(self, stream):
        # Type: ignore[attr-defined] - stream may not have name attribute
        self._root = os.path.split(stream.name)[0] if hasattr(stream, "name") else "."  # type: ignore[attr-defined]
        super().__init__(stream)

    def include(self, node):
        filename = os.path.join(self._root, self.construct_scalar(node))
        _refuse_protected(filename, node)

        try:
            f = open(filename)
        except FileNotFoundError as err:
            raise MarkedYAMLError(
                problem=f"there is no {filename} to include", problem_mark=node.start_mark
            ) from err
        with f:
            return load(f, BoneIOLoader)

    def _rel_path(self, *args):
        return os.path.join(self._root, *args)

    def construct_secret(self, node):
        try:
            secrets = load_yaml_file(self._rel_path(SECRET_YAML))
        except FileNotFoundError:
            secrets = {}
        if node.value not in secrets:
            raise MarkedYAMLError(
                problem=f"secret '{node.value}' is not in {self._rel_path(SECRET_YAML)}", problem_mark=node.start_mark
            )
        val = secrets[node.value]
        _SECRET_VALUES[str(val)] = node.value
        _SECRET_NAMES_LOADED.add(node.value)
        return SecretStr(val, node.value) if isinstance(val, str) else val

    def represent_stringify(self, value):
        # Type: ignore[attr-defined] - represent_scalar is inherited from the loader base
        return self.represent_scalar(  # type: ignore[attr-defined]
            tag="tag:yaml.org,2002:str", value=str(value)
        )

    def _dir_files(self, node):
        files = filter_yaml_files(_find_files(self._rel_path(node.value), "*.yaml"))
        for fname in files:
            _refuse_protected(fname, node)
        return files

    def construct_include_dir_list(self, node):
        files = self._dir_files(node)
        return [load_yaml_file(f) for f in files]

    def construct_include_dir_merge_list(self, node):
        files = self._dir_files(node)
        merged_list = []
        for fname in files:
            loaded_yaml = load_yaml_file(fname)
            if isinstance(loaded_yaml, list):
                merged_list.extend(loaded_yaml)
        return merged_list

    def construct_include_dir_named(self, node):
        files = self._dir_files(node)
        mapping = OrderedDict()
        for fname in files:
            filename = os.path.splitext(os.path.basename(fname))[0]
            mapping[filename] = load_yaml_file(fname)
        return mapping

    def construct_include_dir_merge_named(self, node):
        files = self._dir_files(node)
        mapping = OrderedDict()
        for fname in files:
            loaded_yaml = load_yaml_file(fname)
            if isinstance(loaded_yaml, dict):
                mapping.update(loaded_yaml)
        return mapping

    def construct_include_files(self, node):
        files = os.path.join(self._root, self.construct_scalar(node)).split()
        merged_list = []
        for fname in files:
            _refuse_protected(fname.strip(), node)
            loaded_yaml = load_yaml_file(fname.strip())
            if isinstance(loaded_yaml, list):
                merged_list.extend(loaded_yaml)
        return merged_list


BoneIOLoader.add_constructor("!include", BoneIOLoader.include)
BoneIOLoader.add_constructor("!secret", BoneIOLoader.construct_secret)
BoneIOLoader.add_constructor("!include_dir_list", BoneIOLoader.construct_include_dir_list)
BoneIOLoader.add_constructor("!include_dir_merge_list", BoneIOLoader.construct_include_dir_merge_list)
BoneIOLoader.add_constructor("!include_dir_named", BoneIOLoader.construct_include_dir_named)
BoneIOLoader.add_constructor("!include_dir_merge_named", BoneIOLoader.construct_include_dir_merge_named)
BoneIOLoader.add_constructor("!include_files", BoneIOLoader.construct_include_files)


def _construct_unknown_tag(loader, tag_suffix, node):
    """Fallback constructor for unknown YAML tags.

    Treats unknown tags (e.g. ``!abc123`` used as a password value) as plain
    strings instead of raising ``could not determine a constructor``.
    Logs a warning so the user is aware they should quote the value.
    """
    value = loader.construct_scalar(node)
    full_value = f"!{tag_suffix}" if not value else f"!{tag_suffix} {value}"
    _LOGGER.warning(
        "Unknown YAML tag '!%s' at %s — treating as plain string '%s'. "
        "Consider quoting the value in your config (e.g. '!%s').",
        tag_suffix,
        node.start_mark,
        full_value,
        tag_suffix,
    )
    return full_value


BoneIOLoader.add_multi_constructor("!", _construct_unknown_tag)


def filter_yaml_files(files):
    return [
        f
        for f in files
        if (
            os.path.splitext(f)[1] in (".yaml", ".yml")
            and os.path.basename(f) not in ("secrets.yaml", "secrets.yml")
            and not os.path.basename(f).startswith(".")
        )
    ]


def _is_file_valid(name):
    """Decide if a file is valid."""
    return not name.startswith(".")


def _find_files(directory, pattern):
    """Recursively load files in a directory."""
    for root, dirs, files in os.walk(directory, topdown=True):
        dirs[:] = [d for d in dirs if _is_file_valid(d)]
        for basename in files:
            if _is_file_valid(basename) and fnmatch.fnmatch(basename, pattern):
                filename = os.path.join(root, basename)
                yield filename


def _unreadable(err: Exception, filename: str) -> ConfigurationException:
    """What to raise for YAML that does not load: its text names file and line, its ``reason`` what is wrong there."""
    mark = getattr(err, "problem_mark", None) or getattr(err, "context_mark", None)
    if mark is None:
        # A value its tag cannot take, as in ``!!int abc``, fails without a
        # mark, in a constructor that was given the node.
        for frame, _ in traceback.walk_tb(err.__traceback__):
            if isinstance(node := frame.f_locals.get("node"), yaml.Node):
                mark = node.start_mark
    place = f"{mark.name}, line {mark.line + 1}, column {mark.column + 1}" if mark else filename
    said = (getattr(err, "problem", None), getattr(err, "context", None))
    why = " ".join(part for part in said if part) or str(err)
    return ConfigurationException(f"Error loading yaml: {place}", reason=f"Error loading yaml: {place}: {why}")


def load_yaml_file(filename: str) -> Any:
    with open(filename) as stream:
        try:
            return load(stream, Loader=BoneIOLoader) or OrderedDict()
        except ConfigurationException:  # a file it includes
            raise
        except Exception as err:
            unreadable = _unreadable(err, filename)
            _LOGGER.warning("%s", unreadable.reason)
            raise unreadable from err


def load_yaml_texts(filename: str, texts: dict[Path, str]) -> Any:
    """:func:`load_yaml_file` with some files read as they are about to be written.

    Args:
        filename: The main file.
        texts: New text of it, or of a file it includes itself.
    """
    new = {os.path.realpath(path): text for path, text in texts.items()}

    class Loader(BoneIOLoader):
        def include(self, node):
            path = os.path.join(self._root, self.construct_scalar(node))
            text = new.get(os.path.realpath(path))
            return super().include(node) if text is None else read(path, text)

    def read(path: str, text: str) -> Any:
        stream = io.StringIO(text)
        stream.name = path  # what it includes is found beside it
        return load(stream, Loader=Loader)

    Loader.add_constructor("!include", Loader.include)
    text = new.get(os.path.realpath(filename))
    return read(filename, Path(filename).read_text(encoding="utf-8") if text is None else text) or OrderedDict()


def get_board_config_path(board_name: str, version: str) -> str:
    """Get the appropriate board configuration file path based on version."""
    base_dir = os.path.join(os.path.dirname(__file__), "../../boards")
    version_dir = os.path.join(base_dir, version)
    version_specific_file = os.path.join(version_dir, f"{board_name}.yaml")

    if not os.path.exists(version_dir):
        raise ConfigurationException(
            f"Board configurations for version {version} not found. Expected directory: {version_dir}"
        )

    if os.path.exists(version_specific_file):
        return version_specific_file

    raise ConfigurationException(
        f"Board configuration '{board_name}' for version {version} not found. Expected file: {version_specific_file}"
    )


def _i2c_address(value: Any) -> Any:
    """An I2C address as an int, whether written 35 or "0x23"; anything else as it is."""
    if isinstance(value, str):
        try:
            return int(value, 0)
        except ValueError:
            return value
    return value


def normalize_board_name(name: str) -> str:
    """Normalize board name to a standard format.

    Examples:
        32x10a, 32x10A, 32x10 -> 32_10
        32x5a, 32x5A, 32x5 -> 32_5
        cover -> cover
        cover mix, cm -> cover_mix
        24x16A, 24x16, 24 -> 24_16
    """
    if not name:
        return name

    name = name.lower().strip()

    # Handle cover mix variations
    if name in ("cm", "cover mix", "covermix", "cover_mix"):
        return "cover_mix"

    # Handle simple cover case
    if name == "cover":
        return "cover"

    # Handle 48x4A variations (DISCONTINUED)
    if name.startswith("48"):
        return "48_4"

    # Handle 32x5A variations (must check before 32x10 since both start with 32)
    if name in ("32x5a", "32x5"):
        return "32_5"

    # Handle 32x10A variations (default for 32 without suffix)
    if name.startswith("32"):
        return "32_10"

    # Handle 24x16A variations
    if name.startswith("24"):
        return "24_16"

    return name


def normalize_version(version: str | float | int) -> str:
    """Normalize version to major.minor format.

    Handles both string and numeric versions (YAML may parse
    ``version: 0.7`` as float 0.7 instead of string "0.7").

    Examples:
        0.7.1 -> 0.7
        0.8.2 -> 0.8
        0.9   -> 0.9
    """
    if not version and version != 0:
        return str(version) if version is not None else ""

    # YAML may parse e.g. 0.7 as float — convert to string first
    version_str = str(version)

    # Split by dot and take only the first two parts (major.minor)
    parts = version_str.split(".")
    if len(parts) >= 2:
        return f"{parts[0]}.{parts[1]}"
    return version_str


@functools.lru_cache(maxsize=8)
def board_output_order(device_type: str, version: str) -> tuple[str, ...]:
    """This controller's ``boneio_output`` names in its board file's order.

    The order is the hardware's, whatever the configuration lists: a CAN
    master addresses a slave's outputs by their place in it. Empty without a
    board (no device_type, or one with no board file). Kept: a slave asks on
    every output and cover change, and board files do not change at runtime.
    """
    if not device_type or not version:
        return ()
    try:
        board = _get_board_config(
            get_board_config_path(f"output_{normalize_board_name(device_type)}", normalize_version(version))
        )
    except (ConfigurationException, OSError):
        return ()
    return tuple(str(name).lower() for name in (board or {}).get("output_mapping", {}))


def merge_board_config(config: dict) -> dict:
    """Merge predefined board configuration with user config."""
    if not config.get("boneio", {}).get("device_type"):
        return config

    if config["boneio"].get("version") is None:
        # Optional in the schema, but the board's mapping is found by it.
        raise ConfigurationException(
            "boneio.version is needed with boneio.device_type to find the board's mapping"
        )
    board_name = normalize_board_name(config["boneio"]["device_type"])
    version = normalize_version(config["boneio"]["version"])
    config["boneio"]["version"] = version

    try:
        board_file = get_board_config_path(f"output_{board_name}", version)
        input_file = get_board_config_path("input", version)
        board_config = _get_board_config(board_file)  # Use cache
        input_config = _get_board_config(input_file)  # Use cache
        if not board_config:
            raise ConfigurationException(f"Bottom board configuration file {board_file} is empty")
    except FileNotFoundError:
        raise ConfigurationException(f"Board configuration for {board_name} version {version} not found") from None
    _LOGGER.debug(f"Loaded board configuration: {board_name}")

    # The board's expanders are always there; the section adds its own and
    # replaces a board one it names by id or puts at the same address.
    if "mcp23017" in board_config:
        own = config.get("mcp23017") or []
        if isinstance(own, list):
            own_ids = {e.get("id") for e in own if isinstance(e, dict)}
            own_addresses = {_i2c_address(e.get("address")) for e in own if isinstance(e, dict)}
            config["mcp23017"] = [
                e for e in board_config["mcp23017"]
                if e["id"] not in own_ids and e["address"] not in own_addresses
            ] + own

    # Remove deprecated ds2482 section (kernel modules handle 1-Wire now)
    if "ds2482" in config:
        _LOGGER.warning(
            "Deprecated 'ds2482' section found in config — "
            "1-Wire is now handled by kernel modules (ds2482/w1-therm). "
            "Removing from config."
        )
        del config["ds2482"]


    # Process outputs
    if board_name == "cover" and "output" not in config:
        output_mapping = board_config.get("output_mapping", {})
        config["output"] = []
        for boneio_output, mapped_output in output_mapping.items():
            output = {"id": boneio_output, **mapped_output}
            config["output"].append(output)
    if "output" in config:
        output_mapping = board_config.get("output_mapping", {})
        for output in config["output"]:
            # Nothing coerces it to a string before this point; anything else
            # is left for the schema to report as the wrong type.
            if isinstance(output.get("boneio_output"), str):
                boneio_output = output["boneio_output"].lower()
                mapped_output = output_mapping.get(boneio_output)
                if not mapped_output:
                    raise ConfigurationException(
                        f"Output mapping '{output['boneio_output']}' not found in board configuration"
                    )
                # Merge mapped output with user config, preserving user-specified values
                output.update({k: v for k, v in mapped_output.items() if k not in output})
    if "event" in config or "binary_sensor" in config:
        input_mapping = input_config.get("input_mapping", {})
        for input in config.get("event", []):
            if "boneio_input" in input:
                boneio_input = input["boneio_input"].lower()
                mapped_input = input_mapping.get(boneio_input)
                if not mapped_input:
                    raise ConfigurationException(
                        f"Input mapping '{input['boneio_input']}' not found in board configuration"
                    )
                # Merge mapped output with user config, preserving user-specified values
                input.update({k: v for k, v in mapped_input.items()})

        for input in config.get("binary_sensor", []):
            if "boneio_input" in input:
                boneio_input = input["boneio_input"].lower()
                mapped_input = input_mapping.get(boneio_input)
                if not mapped_input:
                    raise ConfigurationException(
                        f"Input mapping '{input['boneio_input']}' not found in board configuration"
                    )
                # Merge mapped output with user config, preserving user-specified values
                input.update({k: v for k, v in mapped_input.items()})
    return config


def _run_config_migrations(
    doc: dict, config_file: str | None = None, left_out: list | None = None
) -> tuple[dict, bool]:
    """Run versioned config migrations via the migrations module.

    Migrations are only applied if config_version < CURRENT_SCHEMA_VERSION.
    When config_file is provided, changes are persisted to the YAML file
    and config_version is updated so migrations won't run again.

    Legacy remote action types, an action's ``pin`` and a single modbus section are rewritten in
    memory whatever the version and ``migrations_left`` say: no section model
    takes them, and a file that already claims the current version but still
    holds them must load.

    Args:
        doc: Raw configuration dict (mutated in place).
        config_file: Optional path to config file for persistence.
        left_out: Given by a start: an action that lacks a field, and what else
            :func:`without_dead_entries` knows, is taken out and told of here.
            Without it such an entry stays as written, for the models to
            refuse where a person asked.

    Returns:
        Tuple of (migrated dict, whether the files may have changed).
    """
    from boneio.core.config.migrations import (
        CURRENT_SCHEMA_VERSION,
        LEFT,
        get_config_version,
        left_is_readable,
        migrations_left,
        run_migrations,
    )
    from boneio.core.config.migrations.v8_dead_entries import name_targets
    from boneio.core.config.migrations.v9_modbus_buses import migrate_v9_modbus_buses
    from boneio.core.config.migrations.v11_remote_actions import (
        has_legacy_actions,
        migrate_v11_remote_actions,
    )

    if not left_is_readable(doc):
        _LOGGER.warning("boneio.%s is not a list of numbers and is ignored; the application keeps it by itself", LEFT)
        doc["boneio"] = {**doc["boneio"], LEFT: sorted(migrations_left(doc))}
    current_version = get_config_version(doc)
    left = migrations_left(doc)
    changed = False
    if left or current_version < CURRENT_SCHEMA_VERSION:
        doc, new_version = run_migrations(doc, current_version, config_file)
        changed = new_version > current_version or migrations_left(doc) != left
    doc = migrate_v9_modbus_buses(name_targets(doc))
    if has_legacy_actions(doc):
        doc = migrate_v11_remote_actions(doc)
    if left_out is not None:
        from boneio.core.config.at_start import without_dead_entries

        left_out += without_dead_entries(doc)
    return doc, changed


def _strip_empty_strings_deep(obj: Any) -> Any:
    """Recursively remove dictionary keys whose value is an empty string.

    The frontend may occasionally persist ``''`` for optional fields
    (e.g. ``bounce_time: ''``), which no coercion can read, so we strip them
    before validation.  Only *empty* strings are removed – non-empty strings
    and other falsy values (``0``, ``False``, ``None``) are preserved.
    So is an empty ``melody``, for the model to refuse: an action without its
    melody would turn the buzzer on and leave it on.
    """
    if isinstance(obj, dict):
        return {
            k: _strip_empty_strings_deep(v)
            for k, v in obj.items()
            if v != "" or k == "melody"
        }
    if isinstance(obj, list):
        return [
            _strip_empty_strings_deep(item)
            for item in obj
            if item != ""
        ]
    return obj


def load_config_from_string(config_str: str) -> dict:
    """Load config from a string, as start-up loads config.yaml (without the cache)."""
    raw_doc = load(config_str, Loader=BoneIOLoader) or OrderedDict()
    migrated_doc, _ = _run_config_migrations(raw_doc, config_file=None)
    merged_doc = merge_board_config(_read_sections(_strip_empty_strings_deep(migrated_doc)))
    _refuse_untyped_outputs(merged_doc)
    return merged_doc


def _section_document(section: str, data: Any, boneio_section: dict | None) -> dict:
    """The section, with the boneio section that names its board, ready to check."""
    doc = {section: copy.deepcopy(data)}
    if section != "boneio" and isinstance(boneio_section, dict):
        doc["boneio"] = copy.deepcopy(boneio_section)
    return _strip_empty_strings_deep(doc)


def _without_unreadable(section: str, data: Any, told: list | None = None) -> Any:
    """:func:`models.without_unreadable`, telling the log, and a start's ``told``, what was left out."""
    from boneio.core.config import models
    from boneio.core.config.at_start import told_of

    data, left_out = models.without_unreadable(section, data)
    for name, place in left_out:
        item = told_of("value", section, name, place)
        if told is not None:
            told.append(item)
    return data


def normalize_section(
    section: str,
    data: Any,
    left_out: list[str] | None = None,
    running: Callable[[dict], bool] | None = None,
) -> Any:
    """One section with the coercions and defaults startup applies to it.

    The fast reload path skips validation, so a reloaded section is raw YAML
    ("50cm", "SDM120", 30000 for 30000 ms); this gives it the values the
    running objects were built from. What does not read is told, and stops
    neither the reload nor its entry: that is given as a start would build
    it, without the part that does not read (see ``at_start``).

    Args:
        section: One of ``models.SECTIONS``.
        data: The section as written. Not modified.
        left_out: Gets each entry that does not read, and why.
        running: Whether what an entry configures is there from before: then
            one that does not read is left out here, and goes on as it was.
    """
    from boneio.core.config import models
    from boneio.core.config.at_start import as_started, reasons_of, without_dead_entries

    told: list[dict] = []
    data = _without_unreadable(section, _strip_empty_strings_deep(copy.deepcopy(data)), told)
    reasons: list[str] = reasons_of(told)
    value, errors = models.read(section, data, at_start=True)
    if errors:
        _LOGGER.warning("Reloading %s: %s", section, "; ".join(errors))

        def refused(entry: Any, why: list[str], instead: list[dict] = []) -> Reason:  # noqa: B006 - not changed
            # The errors quote what was written, whatever it was.
            name = (entry.get("id") or entry.get("name") or "") if isinstance(entry, dict) else ""
            reason = joined(why, f"{section} '{name}'")
            reason.instead = tuple(reasons_of(instead))
            # A reader is told the same as after a start; of what no start goes on without, that there is something.
            mistyped = [item["message"] for item in without_dead_entries({section: [copy.deepcopy(entry)]})]
            reason.for_readers = "; ".join(reason.instead or [*mistyped, f"{section} '{name}': {HIDDEN}"])
            return reason

        if not isinstance(data, list):
            value, told = as_started(section, data)
            reasons += reasons_of(told) if value is not None else [joined(errors, section)]
        else:
            kept = []
            # Only these are read once more by themselves: on a controller that is what takes the time.
            wrong = {int(at.group(1)) for error in errors if (at := re.match(rf"{section}\[(\d+)\]", error))}
            for index, entry in enumerate(data):
                if running is not None and index in wrong and isinstance(entry, dict) and (
                    why := models.read(section, [entry], at_start=True)[1]
                ) and running(entry) and (
                    (started := as_started(section, [entry]))[0] is None or started[1]
                ):  # else it is a null, which a start reads as well
                    reasons.append(refused(entry, why, started[1]))
                else:
                    kept.append(entry)
            # Without those the rest mostly reads.
            value, told = models.read(section, kept, at_start=True)[0] if len(kept) < len(data) else None, []
            data = kept
            if value is None:
                value, told = as_started(section, data)
            if value is None:  # one of them, or what is between them, no start goes on without
                value, between = [], True
                for entry in data:
                    built, of_entry = as_started(section, [entry])
                    value += built or []
                    if built is None:
                        between = False
                        reasons.append(refused(entry, models.read(section, [entry], at_start=True)[1]))
                    told += of_entry
                if between:
                    reasons.append(joined(errors, section))
            reasons += reasons_of(told)
    if left_out is not None:
        left_out += reasons
    return _keep_secrets(data, value)


def ids_unread(written: list, read: list) -> set[str]:
    """The ids of entries that :func:`section_as_started` left out: what runs under them goes on as it was."""

    def ids(entries: list) -> set[str]:
        return {str(e["id"]).strip() for e in entries if isinstance(e, dict) and e.get("id")}

    return ids(written) - ids(read)


def section_as_started(
    config: dict, section: str, left_out: list[str] | None = None, running: Callable[[dict], bool] | None = None
) -> list:
    """A section that is a list, from a configuration the fast reload read, as start-up would have built it.

    :func:`normalize_section` and then the board mapping, which adds to an
    input or output what is no field of its model. Outputs, output groups,
    covers, cover groups, inputs, virtual switches, ADC and 1-Wire sensors,
    templates and irrigation give ``running``: an entry of theirs that does not
    read is not a deleted one, they compare with the section as written and it
    goes on as it was. The others are built anew by each reload, as a start
    would build them.
    """
    entries = normalize_section(section, config.get(section) or [], left_out, running) or []
    if section not in ("output", "event", "binary_sensor") or "boneio" not in config:
        return entries
    return merge_board_config({"boneio": dict(config["boneio"]), section: entries})[section]


def validate_section(section: str, data: Any, boneio_section: dict | None) -> list[str]:
    """Check one section the way startup checks the file.

    Only the section is validated, not the whole config. The ``boneio``
    section travels with it because the board it names decides what
    ``boneio_output``/``boneio_input`` expand to, and the expanded entries are
    what is checked, by the section's model.

    Args:
        section: Top-level section name.
        data: The section as it would be saved. Not modified.
        boneio_section: The stored ``boneio`` section, for the board mapping.

    Returns:
        One ``path: message`` line per error; empty when the section is valid.
    """
    from boneio.core.config import models

    if section not in models.SECTIONS:
        return [f"Unknown configuration section: '{section}'"]

    doc = _section_document(section, data, boneio_section)
    # The model checks the section as written; the board mapping only has to
    # know every input it names. In this order a malformed boneio_input is
    # reported by the model instead of breaking the mapping.
    errors = models.validate(section, doc[section])
    if errors:
        return errors
    try:
        merge_board_config(doc)
    except ConfigurationException as err:
        return [f"{section}: {err}"]
    return _untyped_outputs(doc) if section == "output" else []


def _get_config_cache_path(config_file: str) -> str:
    """Get path for validated config cache file.

    Cache is stored next to the config file with .cache.pkl suffix.
    Uses pickle instead of JSON to handle TimePeriod and OrderedDict objects.
    """
    return config_file + ".cache.pkl"


def _compute_file_hash(filepath: str) -> str:
    """Compute SHA256 hash of a file's contents."""
    import hashlib

    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def _validation_hash() -> str:
    """What a cached config was validated with: the section models, their
    coercions and the Modbus devices a ``model`` may name.

    The version in the cache header covers a release; this covers a model
    edited in place (an editable install on a test controller).
    """
    import hashlib

    from boneio.core.config import coerce, models

    h = hashlib.sha256()
    for path in sorted(Path(models.__file__).parent.glob("*.py")) + [Path(coerce.__file__)]:
        h.update(path.read_bytes())
    h.update("\0".join(_get_modbus_device_models()).encode())
    return h.hexdigest()


#: An ``!include`` or ``!include_*`` tag with the path after it: quoted, or
#: both as one word and with the rest of its line, as it may hold spaces.
_INCLUDE_TAG = re.compile(r"""!include(_\w+)?\s+(?:"([^"]+)"|'([^']+)'|(([^\s,\]}]+).*))""")


def _config_files(config_file: str) -> dict[Path, bytes]:
    """The main config and every file it includes, through included files too, with their content.

    Other files in the directory (e.g. ``state.json``) are left out.

    Raises:
        OSError: The main config cannot be read.
    """
    main = Path(config_file)
    found = {main: main.read_bytes()}
    seen = {main.resolve()}
    waiting = [main]
    while waiting:
        holder = waiting.pop()
        for match in _INCLUDE_TAG.finditer(found[holder].decode("utf-8", "replace")):
            tag, *paths = match.groups()
            names = {path.split(" #")[0].strip() for path in paths if path}
            targets = {holder.parent / name for name in names}
            if tag == "_files":
                # Several names; the loader looks for all but the first from
                # the working directory.
                each = {word for name in names for word in name.split()}
                targets |= {holder.parent / word for word in each} | {Path(word) for word in each}
            for target in targets:
                # !include_dir_* tags name a directory.
                for path in map(Path, _find_files(target, "*.y*ml")) if target.is_dir() else [target]:
                    if path.resolve() in seen or not path.is_file():
                        continue
                    with contextlib.suppress(OSError):
                        found[path] = path.read_bytes()
                        seen.add(path.resolve())
                        waiting.append(path)
    return found


def _files_hash(config_file: str, files: dict[Path, bytes]) -> str:
    """SHA256 of these files, by name and content."""
    import hashlib

    config_dir = Path(config_file).parent
    h = hashlib.sha256()
    for path in sorted(files, key=str):
        h.update(os.path.relpath(path, config_dir).encode("utf-8"))
        h.update(files[path])
    return h.hexdigest()


def _compute_config_dir_hash(config_file: str) -> str:
    """Combined SHA256 hash of the main config and the files it includes."""
    return _files_hash(config_file, _config_files(config_file))


def config_stamp(config_file: str) -> str | None:
    """What the configuration's files hold now, ``secrets.yaml`` included; None when the main one cannot be read.

    Two equal stamps are the same configuration. Taken before the files are
    read, it says what the result is at least as new as; taken after, it
    could be the stamp of a file written meanwhile.
    """
    try:
        files = _config_files(config_file)
    except OSError:
        return None
    for secrets in {path.parent / SECRET_YAML for path in files}:
        with contextlib.suppress(OSError):
            files[secrets] = secrets.read_bytes()
    return _files_hash(config_file, files)


def _secret_digest(value: Any) -> str:
    import hashlib

    return hashlib.sha256(repr(value).encode("utf-8")).hexdigest()


def _secrets_to_refs(node: Any, found: set[str]) -> Any:
    """A copy of *node* with every :class:`SecretStr` replaced by a reference."""
    if isinstance(node, SecretStr):
        found.add(node.secret_name)
        return _SecretRef(node.secret_name)
    if isinstance(node, dict):
        out = copy.copy(node)
        for key, value in node.items():
            out[key] = _secrets_to_refs(value, found)
        return out
    if isinstance(node, list):
        return [_secrets_to_refs(item, found) for item in node]
    if isinstance(node, tuple):
        return tuple(_secrets_to_refs(item, found) for item in node)
    return node


def _refs_to_secrets(node: Any, secrets: dict) -> Any:
    """Resolve the cache's secret references against secrets.yaml, in place.

    Raises:
        KeyError: A reference names a secret secrets.yaml no longer defines.
    """
    if isinstance(node, _SecretRef):
        value = secrets[node.name]
        _SECRET_VALUES[str(value)] = node.name
        return SecretStr(value, node.name) if isinstance(value, str) else value
    if isinstance(node, dict):
        for key in list(node):
            node[key] = _refs_to_secrets(node[key], secrets)
        return node
    if isinstance(node, list):
        for index, item in enumerate(node):
            node[index] = _refs_to_secrets(item, secrets)
        return node
    if isinstance(node, tuple):
        return tuple(_refs_to_secrets(item, secrets) for item in node)
    return node


def _load_secrets_for(config_file: str) -> dict:
    path = os.path.join(os.path.dirname(config_file), SECRET_YAML)
    if not os.path.isfile(path):
        return {}
    secrets = load_yaml_file(path)
    return secrets if isinstance(secrets, dict) else {}


def _try_load_cached_config(config_file: str, left_out: list | None = None) -> dict | None:
    """Try to load validated config from cache.

    Returns the cached config dict if the cache is valid: written by this
    boneIO version, with the config files and the section models unchanged
    since. Returns None — never raises — if the cache is missing, corrupt,
    stale or written by another build, so the caller falls back to full
    validation.

    The file holds two pickles back to back: a header of plain strings, then
    the payload. The version is checked against the header alone, so a cache
    from another build is rejected without ever unpickling boneIO objects that
    build may no longer define.

    What a start went on without is in the header: only another start, which
    is told of it in ``left_out``, takes such a config.
    """
    import pickle

    cache_path = _get_config_cache_path(config_file)
    try:
        with open(cache_path, "rb") as f:
            header = pickle.load(f)

            # Verify cache structure. A cache from before the header split is a
            # single dict carrying its payload under "data": it has no version,
            # so it is a miss like any other foreign build.
            if (
                not isinstance(header, dict)
                or "version" not in header
                or "config_hash" not in header
                or "schema_hash" not in header
            ):
                _LOGGER.warning(
                    "Config cache %s is not in a format this boneIO understands, "
                    "revalidating config",
                    cache_path,
                )
                return None

            # Verify the cache was written by this build. The pickled payload
            # holds boneIO objects (TimePeriod, OrderedDict and friends), so a
            # release that moves a class leaves a cache that cannot be read
            # back - and neither hash below would notice, because neither
            # config.yaml nor a section model has to change for that to happen.
            #
            # This check was here once before, as "app_version", and went in
            # 3b876d04 with no reason given. If it starts rejecting the caches
            # an image build warms, the thing to fix is the build - warm them
            # with the boneIO the image installs - not this gate.
            if header["version"] != __version__:
                _LOGGER.warning(
                    "Config cache was written by boneIO %s, this is %s - "
                    "revalidating config",
                    header["version"],
                    __version__,
                )
                return None

            # Verify config files hash (main + all !include YAML files)
            current_config_hash = _compute_config_dir_hash(config_file)
            if header["config_hash"] != current_config_hash:
                _LOGGER.debug("Config files changed, cache invalidated")
                return None

            if header.get("left_out") and left_out is None:
                return None

            # Verify what validated it has not changed
            if header["schema_hash"] != _validation_hash():
                _LOGGER.debug("Section models changed, cache invalidated")
                return None

            # A secret validation turned into something other than a string is
            # in the payload by value, so its current value has to match.
            baked = header.get("baked_secrets", {})
            secrets = _load_secrets_for(config_file) if baked or header.get("secret_refs") else {}
            for name, digest in baked.items():
                # A name the loader saw but secrets.yaml lacks was recorded as
                # the digest of None; lacking it still is not a change.
                if _secret_digest(secrets.get(name)) != digest:
                    _LOGGER.debug("Secret %r changed, cache invalidated", name)
                    return None

            data = pickle.load(f)

        if not isinstance(data, dict):
            _LOGGER.warning("Config cache %s holds no config, revalidating", cache_path)
            return None

        try:
            data = _refs_to_secrets(data, secrets)
        except KeyError as missing:
            _LOGGER.info(
                "secrets.yaml no longer defines %s, revalidating config", missing
            )
            return None

        if left_out is not None:
            left_out += header.get("left_out", [])
        _LOGGER.debug("Loading validated config from cache (skipping validation)")
        return data
    except FileNotFoundError:
        # No cache yet - first boot after flashing, or after clear_config_cache.
        _LOGGER.debug("No config cache at %s", cache_path)
        return None
    except (OSError, pickle.PickleError, *_CACHE_FOREIGN_BUILD_ERRORS) as e:
        # Loud on purpose: losing the cache costs seconds of validation on a
        # BeagleBone, so it should be visible in the log rather than only felt
        # at boot.
        _LOGGER.warning(
            "Config cache %s could not be read (%s: %s), revalidating config",
            cache_path,
            type(e).__name__,
            e,
        )
        return None


def _save_config_cache(
    config_file: str, validated_config: dict, config_hash: str | None = None, secrets: dict | None = None,
    left_out: list | None = None,
) -> None:
    """Save validated config to cache file.

    Stores the validated config along with the boneIO version and hashes of
    the config files and the section models, so we can detect when the cache is stale or
    was written by a build whose classes have since moved. Uses pickle to
    handle TimePeriod and OrderedDict objects.

    ``config_hash`` and ``secrets`` are of the files from before they were
    read: what was written during the validation is not in ``validated_config``.
    ``left_out`` is what a start took out of it.
    """
    import pickle

    cache_path = _get_config_cache_path(config_file)
    try:
        # No secret's value goes into the payload when it can be avoided:
        # strings from !secret become references, resolved from secrets.yaml
        # when the cache is read. A secret validation coerced (a port given as
        # !secret, say) stays by value, and its digest in the header makes a
        # change to it invalidate the cache instead of going unnoticed.
        as_refs: set[str] = set()
        payload = _secrets_to_refs(validated_config, as_refs)
        baked: dict[str, str] = {}
        leftover = _SECRET_NAMES_LOADED - as_refs
        if leftover:
            secrets = _load_secrets_for(config_file) if secrets is None else secrets
            baked = {name: _secret_digest(secrets.get(name)) for name in sorted(leftover)}
        header = {
            "version": __version__,
            "config_hash": config_hash or _compute_config_dir_hash(config_file),
            "schema_hash": _validation_hash(),
            "secret_refs": sorted(as_refs),
            "baked_secrets": baked,
            "left_out": left_out or [],
        }
        with open(cache_path, "wb") as f:
            # Header first, payload second, so the reader can reject a cache
            # from another build without unpickling boneIO objects at all.
            pickle.dump(header, f, protocol=pickle.HIGHEST_PROTOCOL)
            pickle.dump(payload, f, protocol=pickle.HIGHEST_PROTOCOL)
        _LOGGER.debug("Saved validated config cache to %s", cache_path)
    except (OSError, pickle.PicklingError) as e:
        _LOGGER.debug("Could not save config cache: %s", e)



#: Sections whose entries can carry actions, and where those actions live.
#: ``None`` means "a list of actions"; a string names the key holding a dict of
#: action lists.
_ACTION_BEARING_SECTIONS = {
    "virtual_switch": "actions",
    "schedule": None,
    "event": "actions",
    "binary_sensor": "actions",
    "local_inputs": "actions",
    "remote_inputs": "actions",
    "threshold": "actions",
}


def _iter_conditions(holder: dict):
    """Every condition on one action or one schedule, in both shapes."""
    single = holder.get("condition")
    if isinstance(single, dict):
        yield single
    grouped = holder.get("conditions")
    if isinstance(grouped, dict):
        for item in grouped.get("list") or []:
            if isinstance(item, dict):
                yield item


def _iter_actions(entry: dict, actions_key: str | None):
    """Every action on one config entry, whatever shape the section uses."""
    raw = entry.get("actions") if actions_key else entry.get("actions")
    if isinstance(raw, list):
        for action in raw:
            if isinstance(action, dict):
                yield action
    elif isinstance(raw, dict):
        for group in raw.values():
            for action in group or []:
                if isinstance(action, dict):
                    yield action


def _untyped_outputs(doc: dict) -> list[str]:
    """Outputs that still have no ``output_type`` once the board map is applied.

    The type may be written in the entry or come from the board's map for the
    ``boneio_output`` it names, so it can only be required after the merge.
    Maps from 0.8 on give it for every output; older ones leave it to the entry.

    Args:
        doc: The configuration after ``merge_board_config``.

    Returns:
        One ``path: message`` line per output without a type.
    """
    return [
        f"output[{index}].output_type: required field"
        for index, entry in enumerate(doc.get("output") or [])
        if isinstance(entry, dict) and not entry.get("output_type")
    ]


def _invalid(sections: list[str], errors: list[str]) -> ConfigurationException:
    """What to raise for sections that do not validate: its text names them, its ``reason`` every error."""
    return ConfigurationException(
        f"Configuration validation failed in: {', '.join(sections)}",
        reason="Configuration validation failed:\n" + "\n".join(f"- {error}" for error in errors),
    )


def _refuse_untyped_outputs(doc: dict) -> None:
    """Raise ConfigurationException if ``_untyped_outputs`` finds any."""
    errors = _untyped_outputs(doc)
    if errors:
        raise _invalid(["output"], errors)


def _check_virtual_switch_references(doc: dict) -> None:
    """Refuse a reference to a virtual switch the configuration never defines.

    Virtual switches come from exactly one place, so a reference to one that is
    not there is a typo or a leftover — never something resolved elsewhere at
    runtime. That matters more here than for other entity types because of
    which way the runtime fails: an unresolvable condition entity is logged and
    the action **runs anyway**. For "only while nobody is home" that is exactly
    backwards — one wrong letter and every step of a presence simulation fires
    while somebody is in the house, with no flag able to stop it and a single
    warning in the log to say why.

    Catching it here turns a silent runtime guess into a refusal to start with
    the offending name quoted.

    Args:
        doc: The merged, validated configuration.

    Raises:
        ConfigurationException: With every bad reference and where it is.
    """
    defined = {
        resolve_id(entry)
        for entry in (doc.get("virtual_switch") or [])
        if isinstance(entry, dict)
    }
    defined.discard("")

    problems: list[str] = []

    def note(where: str, name: str) -> None:
        known = ", ".join(sorted(defined)) or "none are defined"
        problems.append(
            f"{where} refers to virtual switch {name!r}, which does not exist "
            f"(defined: {known})."
        )

    for section, actions_key in _ACTION_BEARING_SECTIONS.items():
        for index, entry in enumerate(doc.get(section) or []):
            if not isinstance(entry, dict):
                continue
            # Inputs are named by their pin, not by an id — quoting "entry 3"
            # at somebody hunting a typo is barely better than silence.
            label = (
                resolve_id(entry)
                or str(entry.get("boneio_input") or entry.get("boneio_output") or "").strip()
                or f"entry {index + 1}"
            )
            where = f"{section} '{label}'"

            # A schedule's own gate sits on the entry, not on an action.
            for condition in _iter_conditions(entry):
                name = _referenced_switch(condition)
                if name and name not in defined:
                    note(where, name)

            for action in _iter_actions(entry, actions_key):
                for condition in _iter_conditions(action):
                    name = _referenced_switch(condition)
                    if name and name not in defined:
                        note(f"{where}, in a condition on one of its actions", name)
                if action.get("action") == "virtual_switch":
                    name = str(action.get("boneio_virtual_switch") or "").strip()
                    if name and name not in defined:
                        note(f"{where}, in an action", name)

    if problems:
        text = "Configuration refers to virtual switches that do not exist"
        raise ConfigurationException(text, reason=f"{text}:\n\n- " + "\n- ".join(problems))


def _referenced_switch(condition: dict) -> str:
    """The virtual switch a condition names, if it names one."""
    if condition.get("entity") != VIRTUAL_SWITCH:
        return ""
    return str(condition.get("entity_id") or "").strip()


def _keep_secrets(raw: Any, loaded: Any) -> Any:
    """``loaded`` with each string that came from ``!secret`` a SecretStr again.

    A model gives back plain strings; the config cache finds secrets by their
    type, to store a reference instead of the value.
    """
    if isinstance(raw, SecretStr):
        return raw if loaded == raw else loaded
    if isinstance(raw, dict) and isinstance(loaded, dict):
        return {k: _keep_secrets(raw[k], v) if k in raw else v for k, v in loaded.items()}
    if isinstance(raw, list) and isinstance(loaded, list) and len(raw) == len(loaded):
        return [_keep_secrets(r, v) for r, v in zip(raw, loaded)]
    return loaded


def _read_sections(doc: dict, downgraded: bool = False, left_out: list | None = None) -> dict:
    """Every section of config.yaml through its model, as the components read it.

    Args:
        doc: The migrated config, before the board mapping.
        downgraded: The config is newer than this boneIO. What reads is
            kept and the rest left out with a warning — an entry of a list,
            a whole dictionary section — instead of refusing to start.
        left_out: Given by a start: what 1.6 started with goes on without
            what does not read, told of here (see ``config.at_start``).

    Raises:
        ConfigurationException: One ``path: message`` line per error.
    """
    from boneio.core.config import models

    unknown = sorted(map(str, set(doc) - models.SECTIONS))
    if unknown:
        _LOGGER.warning("Unknown config section(s) ignored: %s", ", ".join(unknown))
    # The one section start-up fills in when it is missing or empty.
    if doc.get("oled") is None:
        doc = {**doc, "oled": {}}

    out: dict = {}
    errors: list[str] = []
    wrong: list[str] = []
    for section, raw in doc.items():
        if section not in models.SECTIONS:
            continue
        raw = _without_unreadable(section, raw, left_out)
        value, section_errors = models.read(section, raw, at_start=True, lenient=left_out is not None)
        if section_errors and left_out is not None:
            from boneio.core.config.at_start import without_refused

            mended, told = without_refused(section, raw)
            if mended is None:
                left_out += told
                continue
            if mended is not raw:
                raw = mended
                left_out += told
                value, section_errors = models.read(section, raw, at_start=True, lenient=True)
        if not section_errors:
            out[section] = _keep_secrets(raw, value)
        elif not downgraded:
            wrong.append(section)
            errors += section_errors
        elif isinstance(raw, list):
            out[section] = []
            for entry in raw:
                value, entry_errors = models.read(section, [entry], at_start=True)
                if entry_errors:
                    _LOGGER.warning("Left out after a downgrade: %s", "; ".join(entry_errors))
                else:
                    out[section] += _keep_secrets([entry], value)
        else:
            _LOGGER.warning("Left out after a downgrade: %s", "; ".join(section_errors))
    if errors:
        raise _invalid(wrong, errors)
    return out


def _full_config_validation(
    config_file: str,
    config_yaml: dict,
    progress_callback: "Callable[[str], None] | None" = None,
    config_hash: str | None = None,
    secrets: dict | None = None,
    left_out: list | None = None,
) -> dict:
    """Validate config.yaml section by section with the section models.

    The slow path of a start (a few seconds on a BeagleBone, most of it
    building the models). Results are cached to disk so subsequent startups
    can skip this step.

    Args:
        config_file: Path to config YAML file.
        config_yaml: Parsed YAML dict.
        progress_callback: Optional callable(msg: str) invoked at each
            major step so the caller can update OLED / logs.
        config_hash: Of the config files, from before ``config_yaml`` was read.
        secrets: What secrets.yaml held then.
        left_out: See :func:`load_config_from_file`.
    """
    import time as _time

    def _progress(msg: str) -> None:
        if progress_callback:
            progress_callback(msg)

    # Check if config was created by a newer app version (downgrade scenario)
    from boneio.core.config.migrations import (
        CURRENT_SCHEMA_VERSION as _CURRENT_SCHEMA,
    )
    from boneio.core.config.migrations import (
        get_config_version as _get_cv,
    )

    _cv = _get_cv(config_yaml)
    _is_downgraded = _cv > _CURRENT_SCHEMA
    if _is_downgraded:
        _LOGGER.warning(
            "Config version %d is newer than supported schema version %d. "
            "This config was created by a newer version of boneIO. "
            "Some features may not work correctly. "
            "Consider upgrading the application or restoring an older config backup.",
            _cv,
            _CURRENT_SCHEMA,
        )

    # Apply migrations on raw dict BEFORE normalization/coercion
    _progress("Applying migrations...")
    _t3 = _time.monotonic()
    config_yaml, migrations_applied = _run_config_migrations(config_yaml, config_file, left_out)
    _LOGGER.debug("[STARTUP TIMING] migrations: %.2fs", _time.monotonic() - _t3)

    # Strip empty string values that may have been saved by the frontend
    config_yaml = _strip_empty_strings_deep(config_yaml)

    # Each section through its model, in the shape the components read.
    _progress("Normalizing config...")
    _t4 = _time.monotonic()
    doc = _read_sections(config_yaml, downgraded=_is_downgraded, left_out=left_out)
    _LOGGER.debug("[STARTUP TIMING] models: %.2fs", _time.monotonic() - _t4)

    # Then merge board config
    _progress("Merging board config...")
    _t5 = _time.monotonic()
    merged_doc = merge_board_config(doc)
    _LOGGER.debug("[STARTUP TIMING] merge_board_config: %.2fs", _time.monotonic() - _t5)
    _progress("Validating config...")

    # Cross-section references a section's model cannot see: a condition in
    # `event:` points into `virtual_switch:`. Skipped on a downgrade, where the
    # whole validation is already advisory.
    if not _is_downgraded:
        _refuse_untyped_outputs(merged_doc)
        _check_virtual_switch_references(merged_doc)

    # Save to cache for next startup — unless a migration just rewrote the
    # files. The document in hand was read before that, so it no longer says
    # what they say (v7 moves a password behind !secret: cached from here, it
    # would sit in .cache.pkl by value and a later change in secrets.yaml would
    # not be seen). The next start reads the files as they are now.
    if migrations_applied:
        _LOGGER.info("Config migrated; the cache is written on the next start")
    else:
        _progress("Saving cache...")
        _save_config_cache(config_file, merged_doc, config_hash, secrets, left_out)

    return merged_doc


def load_config_from_file(
    config_file: str,
    progress_callback: "Callable[[str], None] | None" = None,
    left_out: list[dict] | None = None,
):
    """Load and validate config from YAML file.

    Uses a validated config cache to skip validation on subsequent startups
    when the config files and the section models haven't changed.

    Args:
        config_file: Path to config YAML file.
        progress_callback: Optional callable(msg: str) invoked during
            validation steps so the caller can update OLED / UI.
        left_out: Given by a start, which goes on without an action that lacks
            a field; gets each (see ``config.at_start``). Without it, as for
            a check of the file, such an action is an error.
    """
    import time as _time

    _t0 = _time.monotonic()

    # Try loading from cache first (fast path: ~0.5s vs ~20s)
    cached = _try_load_cached_config(config_file, left_out)
    if cached is not None:
        _LOGGER.debug("[STARTUP TIMING] load_config_from_file TOTAL (cached): %.2fs", _time.monotonic() - _t0)
        return cached

    # Cache miss — full validation (slow path)
    _LOGGER.info("Config cache miss, running full validation...")
    _SECRET_NAMES_LOADED.clear()
    if progress_callback:
        progress_callback("Parsing YAML...")
    secrets: dict = {}
    with contextlib.suppress(ConfigurationException):  # it only matters to a config that reads it
        secrets = _load_secrets_for(config_file)
    try:
        config_hash = _compute_config_dir_hash(config_file)
        config_yaml = load_yaml_file(config_file)
    except FileNotFoundError as err:
        raise ConfigurationException(err) from err
    _LOGGER.debug("[STARTUP TIMING] load_yaml_file: %.2fs", _time.monotonic() - _t0)
    if not config_yaml:
        _LOGGER.warning("Missing yaml file. %s", config_file)
        return None

    merged_doc = _full_config_validation(
        config_file,
        config_yaml,
        progress_callback=progress_callback,
        config_hash=config_hash,
        secrets=secrets,
        left_out=left_out,
    )
    _LOGGER.debug("[STARTUP TIMING] load_config_from_file TOTAL: %.2fs", _time.monotonic() - _t0)

    return merged_doc


def strip_default_values(data: Any, schema: dict | None = None, section: str | None = None) -> Any:
    """
    Remove empty values, and an action's defaults, from data to keep YAML clean.

    Args:
        data: The data to clean (dict, list, or primitive)
        schema: Unused; kept for the callers.
        section: Unused; kept for the callers.

    Returns:
        Cleaned data with default values removed
    """

    def clean_dict(obj: dict, defaults: dict) -> dict:
        """Remove keys with default values from dict."""
        cleaned = {}
        for key, value in obj.items():
            # Skip empty strings and None values — they are never valid config
            # - but a melody, which the model refuses so
            if (value is None or value == "") and key != "melody":
                continue
            # Special handling for nested structures
            if key == "actions" and isinstance(value, dict):
                # Clean actions recursively
                cleaned_actions = {}
                for action_type, action_list in value.items():
                    if isinstance(action_list, list):
                        cleaned_list = []
                        for action_item in action_list:
                            if isinstance(action_item, dict):
                                # Get defaults for action items
                                action_defaults = {
                                    "action_cover": "TOGGLE",
                                    "action_output": "TOGGLE",
                                    "data": {},
                                }
                                # Remove transition if 0 or '0s' — not meaningful
                                t_val = action_item.get("transition")
                                if t_val is not None and (
                                    t_val == 0 or t_val == 0.0 or str(t_val) in ("0s", "0ms", "0")
                                ):
                                    action_item = {k: v for k, v in action_item.items() if k != "transition"}
                                cleaned_action = clean_dict(action_item, action_defaults)
                                # Only add if action field exists (required)
                                if "action" in cleaned_action or cleaned_action:
                                    cleaned_list.append(cleaned_action)
                        if cleaned_list:
                            cleaned_actions[action_type] = cleaned_list
                if cleaned_actions:
                    cleaned[key] = cleaned_actions
            elif key == "data" and value == {}:
                # Skip empty data objects
                continue
            elif key in defaults and value == defaults[key]:
                # Skip if value equals default
                continue
            elif isinstance(value, dict):
                # Recursively clean nested dicts
                cleaned_value = clean_dict(value, {})
                if cleaned_value:  # Only add if not empty
                    cleaned[key] = cleaned_value
            elif isinstance(value, list):
                # Clean list items
                cleaned_list = []
                for item in value:
                    if isinstance(item, dict):
                        cleaned_item = clean_dict(item, defaults)
                        if cleaned_item:
                            cleaned_list.append(cleaned_item)
                    else:
                        cleaned_list.append(item)
                if cleaned_list:
                    cleaned[key] = cleaned_list
            else:
                # Keep non-default values
                cleaned[key] = value
        return cleaned

    defaults: dict = {}

    # Process data
    if isinstance(data, list):
        return [clean_dict(item, defaults) if isinstance(item, dict) else item for item in data]
    elif isinstance(data, dict):
        return clean_dict(data, defaults)
    else:
        return data


def _section_secret_refs(config_file: str, section: str, data: Any) -> dict[str, str]:
    """Which of a dict section's fields defer to secrets.yaml, before a save.

    A save dumps the section from the values the panel sent back, and the
    dumper writes a secret as the plain string it is. Recorded here, each
    reference is put back afterwards by :func:`_keep_secret_refs`. A list
    section keeps its references as it is dumped, see :func:`_list_secret_refs`.
    """
    if not isinstance(data, dict):
        return {}
    from boneio.core.config.yaml_patch import secret_reference

    refs: dict[str, str] = {}
    for key in data:
        try:
            ref = secret_reference(config_file, (section, str(key)))
        except OSError:
            continue
        if ref is not None:
            refs[str(key)] = ref
    return refs


def _keep_secret_refs(config_file: str, section: str, data: Any, refs: dict[str, str]) -> None:
    """Move secret values a save wrote out back into secrets.yaml.

    Every field that was ``!secret name`` gets its (possibly new) value stored
    under that name and the reference back. The broker password goes to
    secrets.yaml even when it was plain, as migration v7 does on upgrade.
    """
    if not isinstance(data, dict):
        return
    from boneio.core.config.yaml_patch import YamlPatchError, move_to_secret

    fields = dict(refs)
    if section == "mqtt" and "password" not in fields:
        fields["password"] = "mqtt_password"
    for key, name in fields.items():
        value = data.get(key)
        if not isinstance(value, str) or not value:
            continue
        try:
            move_to_secret(config_file, (section, key), name, overwrite=key in refs)
        except (OSError, YamlPatchError) as err:
            _LOGGER.error("%s.%s saved in the config instead of secrets.yaml: %s", section, key, err)


class _NumericSecret:
    """A number that came from ``!secret``, and which secret it was; a string has :class:`SecretStr`."""

    __slots__ = ("secret_name", "value")

    def __init__(self, value: Any, name: str) -> None:
        self.value, self.secret_name = value, name


class _AsReferences(FastSafeLoader):
    """Reads a file with each ``!secret name`` as a :class:`_SecretRef`, and anything else tagged as None."""


_AsReferences.add_multi_constructor("!", lambda loader, tag, node: _SecretRef(node.value) if tag == "secret" else None)


def _with_numeric_secrets(loaded: Any, written: Any) -> Any:
    """``loaded`` with the numbers marked that ``written``, the same file, has as references."""
    if isinstance(written, _SecretRef):
        return loaded if isinstance(loaded, str) else _NumericSecret(loaded, written.name)
    if isinstance(loaded, dict) and isinstance(written, dict):
        return {key: _with_numeric_secrets(value, written.get(key)) for key, value in loaded.items()}
    if isinstance(loaded, list) and isinstance(written, list) and len(loaded) == len(written):
        return [_with_numeric_secrets(*pair) for pair in zip(loaded, written, strict=True)]
    return loaded


def _list_secret_refs(holder: Path, section: str | None, data: list, store: bool = True) -> list:
    """A copy of a list section to dump, with each field that was ``!secret name`` a reference again.

    ``holder`` is the file the section is in (``section`` None when the file
    is the section itself); the entries it holds now are paired with ``data``'s
    by :func:`pair_entries`, at any depth. A field whose value did not change
    is dumped as its reference. A changed value is stored in the secrets.yaml
    beside ``holder`` under the same name before anything is dumped, so the
    file never holds it in the clear; that only when every list on the way
    paired by ``id`` and ``holder`` names the secret nowhere else. Otherwise
    the changed value is written as it came, and secrets.yaml is not touched.
    Without ``store`` it only finds out whether it could be.

    Raises:
        ConfigurationException: ``holder`` cannot be read with its secrets.
        YamlPatchError: secrets.yaml cannot take a changed value.
    """
    text = holder.read_text(encoding="utf-8") if holder.is_file() else ""
    if "!secret" not in text:
        return data
    from boneio.core.config.secret_masking import pair_entries
    from boneio.core.config.yaml_patch import secrets_text, set_secrets

    loaded = _with_numeric_secrets(load_yaml_file(str(holder)), load(text, Loader=_AsReferences))
    changed: dict[str, Any] = {}

    def walk(new: Any, old: Any, by_id: bool) -> Any:
        if isinstance(old, SecretStr | _NumericSecret) and new not in (None, "") and not isinstance(new, dict | list):
            name = old.secret_name
            was = old.value if isinstance(old, _NumericSecret) else str(old)
            if new == was and isinstance(new, bool) == isinstance(was, bool):
                return _SecretRef(name)
            if by_id and len(re.findall(rf"!secret\s+{re.escape(name)}(?![^\s,\]}}])", text)) == 1:
                changed[name] = new
                return _SecretRef(name)
            return new
        if isinstance(new, dict) and isinstance(old, dict):
            return {key: walk(value, old.get(key), by_id) for key, value in new.items()}
        if isinstance(new, list):
            return [walk(item, partner, by_id and paired) for item, partner, paired in pair_entries(new, old)]
        return new

    kept = walk(data, loaded if section is None else (loaded or {}).get(section), True)
    if changed:
        # At once, and read back before: it takes all of them or stays as it is.
        (set_secrets if store else secrets_text)(holder.parent / SECRET_YAML, changed)
    return kept


def update_config_section(config_file: str, section: str, data: dict | list, *, shown: bool = True) -> dict:
    """Write one section, and the remote entries it names that are only in memory.

    A config whose v11 file step could not be written runs with entries the
    in-memory migration made, and the panel shows them. A section saved
    naming one of them gets that entry (and its device) written too, or the
    next start would find the action pointing at nothing. Configs at the
    current version skip this after reading one line.

    How far an upgrade got is not a person's to say: a ``boneio`` section keeps
    the stored ``config_version`` and ``migrations_left``, in ``data`` too.

    Args:
        shown: ``data`` was made from the running configuration, so it decides
            about what an upgrade added there (see ``SETTLED_BY_SAVE``). False
            for a change of what the file holds.

    See _write_config_section for the other arguments and the result.
    """
    from boneio.core.config.migrations import SETTLED_BY_SAVE, settle

    with _yaml_write_lock:
        if section == "boneio" and isinstance(data, dict):
            with contextlib.suppress(OSError, YAMLError):  # the write below tells what is wrong with the file
                _keep_upgrade_state(stored_boneio(config_file), data)
        named = _in_memory_v11_entries(config_file, data)
        status = _write_config_section(config_file, section, data)
        if status["status"] == "success" and shown and section in SETTLED_BY_SAVE:
            settle(config_file, SETTLED_BY_SAVE[section])
        if status["status"] == "success" and section not in named:
            _write_missing_entries(config_file, named)
        return status


def stored_boneio(config_file: str) -> dict:
    """The boneio section as its file holds it, read without the other files; empty when there is none."""
    return _section_alone(config_file, Path(config_file).read_text(encoding="utf-8"), "boneio")


def _keep_upgrade_state(stored: dict, data: dict) -> None:
    """Put what the stored boneio section says of the upgrade into ``data``, in place of what it says."""
    from boneio.core.config.migrations import LEFT, left_is_readable

    for name in ("config_version", LEFT):
        data.pop(name, None)
        if name in stored and (name != LEFT or left_is_readable({"boneio": stored})):
            data[name] = stored[name]


def _write_missing_entries(config_file: str, named: dict[str, list[dict]]) -> None:
    """Add to each section the entries whose id it does not have."""
    for extra, items in named.items():
        def add(config: dict, extra: str = extra, items: list = items) -> tuple[str | None, None]:
            current = config.get(extra) or []
            ids = {str(e.get("id")) for e in current if isinstance(e, dict)}
            missing = [e for e in items if e["id"] not in ids]
            if not missing:
                return None, None
            config[extra] = [*current, *missing]
            return extra, None

        edit_config_section(config_file, add)


def _in_memory_v11_entries(config_file: str, data: Any) -> dict[str, list[dict]]:
    """remote_outputs / remote_devices entries the in-memory v11 migration makes that ``data`` names."""
    try:
        head = Path(config_file).read_text(encoding="utf-8")
        if re.search(r"^boneio:\s*(?:#.*)?$", head, re.MULTILINE) is None:  # on one line, or in a file of its own
            head = yaml.safe_dump(_section_alone(config_file, head, "boneio"))
    except (OSError, YAMLError):
        return {}
    version = re.search(r"^\s*config_version:\s*(\d+)", head, re.MULTILINE)
    if version is None or (int(version.group(1)) >= 11 and "migrations_left" not in head):
        return {}
    from boneio.core.config.migrations.v11_remote_actions import _plan, has_legacy_actions

    raw = load_yaml_file(config_file)
    if not raw or not has_legacy_actions(raw):
        return {}
    plan = _plan(raw)
    named = set(_named_targets(data))
    entries = [e for e in plan.entries if e["id"] in named]
    device_ids = {e["device_id"] for e in entries}
    devices = [d for d in plan.devices if d["id"] in device_ids]
    return {k: v for k, v in (("remote_devices", devices), ("remote_outputs", entries)) if v}


def _section_alone(config_file: str, text: str, section: str) -> Any:
    """A section as config.yaml, whose text is given, or the file it is kept in says it; no other file is read."""
    from boneio.core.config.yaml_patch import read_plain

    held = (read_plain(text) or {}).get(section)
    if isinstance(held, tuple) and held[0] == "!include":
        held = read_plain((Path(config_file).parent / held[1]).read_text(encoding="utf-8"))
    return held if isinstance(held, dict) else {}


def _named_targets(data: Any):
    """Every output and cover an action in ``data`` names."""
    if isinstance(data, dict):
        for key, value in data.items():
            if key in ("boneio_output", "boneio_cover") and isinstance(value, str):
                yield value
            else:
                yield from _named_targets(value)
    elif isinstance(data, list):
        for item in data:
            yield from _named_targets(item)


def _write_config_section(config_file: str, section: str, data: dict | list) -> dict:
    """
    Update content of a configuration section with intelligent !include handling.

    A field that was ``!secret name`` stays a reference: in a dict section's
    top-level fields (see :func:`_keep_secret_refs`), and at any depth in a
    list section's entries (see :func:`_list_secret_refs`).

    Args:
        config_file: Path to the main config.yaml file
        section: Name of the section to update
        data: New data for the section (dict for single-value sections, list for array sections)

    Returns:
        dict: Status response with success/error message
    """
    with _yaml_write_lock:
        t_start = time.perf_counter()
        config_dir = Path(config_file).parent

        data_size = len(str(data)) if data else 0
        _LOGGER.info(
            "[SAVE] START section='%s' data_size=%d bytes",
            section, data_size,
        )

        secret_refs = _section_secret_refs(config_file, section, data)

        # Special handling for mcp23017 - convert hex strings to integers
        # This ensures YAML writes them as integers which are then read back as hex
        if section == "mcp23017" and isinstance(data, list):
            for entry in data:
                if isinstance(entry, dict) and "address" in entry:
                    addr = entry["address"]
                    if isinstance(addr, str):
                        if addr.startswith("0x") or addr.startswith("0X"):
                            entry["address"] = int(addr, 16)
                        else:
                            with contextlib.suppress(ValueError):
                                entry["address"] = int(addr, 10)

        # Strip WLED device metadata (effects/palettes/segments) from remote_devices.
        # These are auto-discovered from WLED API and cached in .wled_cache.json,
        # NOT stored in config.yaml (defense in depth).
        if section == "remote_devices" and isinstance(data, list):
            _wled_cache_fields = ("effects", "palettes", "segments")
            for entry in data:
                if isinstance(entry, dict):
                    wled = entry.get("wled")
                    if isinstance(wled, dict):
                        for field in _wled_cache_fields:
                            wled.pop(field, None)

        # Strip default values to keep YAML clean
        t_strip = time.perf_counter()
        cleaned_data = strip_default_values(data, {}, section)
        _LOGGER.info(
            "[SAVE] strip_default_values took %.3fs",
            time.perf_counter() - t_strip,
        )

        # Custom YAML loader that preserves !include tags
        class IncludeLoader(FastSafeLoader):
            pass

        def include_constructor(loader, node):
            """Constructor for !include tag that preserves the tag info."""
            filename = loader.construct_scalar(node)
            # A save writes into the included file.
            _refuse_protected(os.path.join(config_dir, filename), node)
            # Return a special object that preserves the include info
            return SimpleNamespace(filename=filename, tag="!include")

        IncludeLoader.add_constructor("!include", include_constructor)
        # Only read to find the sections; config.yaml is rewritten as text, so
        # a !secret (migration v7 leaves one in an inline mqtt section) stays
        # as it was. Without this every save failed on such a file.
        IncludeLoader.add_constructor("!secret", lambda loader, node: f"!secret {loader.construct_scalar(node)}")

        try:
            # Read current config.yaml with custom loader
            t_load = time.perf_counter()
            with open(config_file, encoding="utf-8") as f:
                try:
                    config_content = load(f, Loader=IncludeLoader)
                except Exception as err:
                    raise _unreadable(err, config_file) from err
            _LOGGER.info(
                "[SAVE] yaml.load(config.yaml) took %.3fs",
                time.perf_counter() - t_load,
            )

            if config_content is None:
                config_content = {}

            if isinstance(cleaned_data, list) and section in config_content:
                held = config_content[section]
                if getattr(held, "tag", None) == "!include":
                    cleaned_data = _list_secret_refs(config_dir / held.filename, None, cleaned_data)
                elif "!secret " in repr(held):
                    # Read above with each reference as the text "!secret name":
                    # config.yaml is loaded with its secrets only when this
                    # section holds one.
                    cleaned_data = _list_secret_refs(Path(config_file), section, cleaned_data)

            # Check if section exists in config
            if section in config_content:
                section_value = config_content[section]

                # Check if it's an !include directive
                if hasattr(section_value, "tag") and section_value.tag == "!include":
                    # It's an !include - update the included file
                    include_filename = section_value.filename
                    include_file_path = os.path.join(config_dir, include_filename)

                    _LOGGER.info(f"Section '{section}' uses !include '{include_filename}', updating {include_file_path}")

                    # Save cleaned data to the included file
                    t_dump = time.perf_counter()
                    content = dump(
                        cleaned_data, Dumper=TimePeriodDumper, default_flow_style=False, allow_unicode=True, sort_keys=False
                    )
                    _LOGGER.info(
                        "[SAVE] yaml.dump(!include data) took %.3fs (%d bytes)",
                        time.perf_counter() - t_dump, len(content),
                    )
                    t_write = time.perf_counter()
                    write_atomically(include_file_path, content)
                    _LOGGER.info(
                        "[SAVE] file write (!include) took %.3fs",
                        time.perf_counter() - t_write,
                    )

                else:
                    # It's a regular section - replace in config.yaml
                    _LOGGER.info(f"Section '{section}' is inline, updating in config.yaml")
                    # Save updated config.yaml (need to handle !include when saving)
                    # Read original file as text to preserve !include syntax
                    t_reread = time.perf_counter()
                    with open(config_file, encoding="utf-8") as f:
                        original_lines = f.readlines()
                    _LOGGER.info(
                        "[SAVE] re-read config as text took %.3fs (%d lines)",
                        time.perf_counter() - t_reread, len(original_lines),
                    )

                    # Find and replace the section in the original text
                    t_dump = time.perf_counter()
                    section_yaml = dump(
                        {section: cleaned_data},
                        Dumper=TimePeriodDumper,
                        default_flow_style=False,
                        allow_unicode=True,
                        sort_keys=False,
                    )
                    updated_lines = _with_section_replaced(original_lines, section, section_yaml + "\n")
                    _LOGGER.info(
                        "[SAVE] yaml.dump(section) + line replace took %.3fs",
                        time.perf_counter() - t_dump,
                    )

                    # Write updated config
                    t_write = time.perf_counter()
                    updated = "".join(updated_lines)
                    _refuse_a_broken_file(updated, {**config_content, section: cleaned_data}, section, IncludeLoader)
                    write_atomically(config_file, updated)
                    _LOGGER.info(
                        "[SAVE] file write (config.yaml) took %.3fs",
                        time.perf_counter() - t_write,
                    )

                    _LOGGER.info("[SAVE] section '%s' inline update done", section)
            else:
                # Section doesn't exist - add it to config.yaml
                _LOGGER.info(f"Section '{section}' doesn't exist, adding to config.yaml")

                # Append new section to the end of the file
                section_yaml = dump(
                    {section: cleaned_data},
                    Dumper=TimePeriodDumper,
                    default_flow_style=False,
                    allow_unicode=True,
                    sort_keys=False,
                )
                # The panel reads the file whenever it changed: never half of it.
                original = Path(config_file).read_text(encoding="utf-8")
                _in_lines(original, section)
                updated = original + "\n" + section_yaml
                _refuse_a_broken_file(updated, {**config_content, section: cleaned_data}, section, IncludeLoader)
                write_atomically(config_file, updated)

                _LOGGER.info(f"Successfully added new section '{section}' to config.yaml")

            _keep_secret_refs(config_file, section, data, secret_refs)

            t_total = time.perf_counter() - t_start
            _LOGGER.info(
                "[SAVE] DONE section='%s' total=%.3fs",
                section, t_total,
            )
            if t_total > 1.0:
                _LOGGER.warning(
                    "[SAVE] SLOW save detected: section='%s' took %.3fs",
                    section, t_total,
                )
            return {"status": "success", "message": f"Section '{section}' saved successfully"}

        except Exception as e:
            reason = getattr(e, "reason", str(e))
            _LOGGER.error("Error saving section '%s': %s", section, reason)
            return {"status": "error", "message": str(e), "reason": reason}


def _in_lines(text: str, section: str) -> yaml.Node | None:
    """The root of config.yaml, whose sections have to be on lines of their own for ``section`` to be written.

    Raises:
        ConfigurationException: The whole file is one pair of braces.
    """
    root = yaml.compose(text, Loader=FastSafeLoader)
    if root is not None and root.flow_style:
        raise ConfigurationException(
            f"config.yaml is written on one line, so the section '{section}' cannot be changed from here and nothing was "
            "saved. Give each section lines of its own in config.yaml, then save again"
        )
    return root


def _with_section_replaced(lines: list[str], section: str, new: str) -> list[str]:
    """The lines of config.yaml with a top-level section written anew.

    A comment at the left margin between the section's own lines is no part of
    any entry the new text could keep it beside, so it goes above the section.

    Raises:
        ConfigurationException: As :func:`_in_lines`.
    """
    root = _in_lines("".join(lines), section)
    keys = [(key.start_mark.line, key, value) for key, value in root.value]
    start, key, value = next(k for k in reversed(keys) if k[1].value == section)
    after = min((line for line, *_ in keys if line > start), default=len(lines))
    # An alias has its value, and so its end, somewhere else.
    end = value.end_mark.line + bool(lines[value.end_mark.line:] and lines[value.end_mark.line][: value.end_mark.column].strip())
    end = min(max(end, start + 1), after)
    while end > start + 1 and (not lines[end - 1].strip() or lines[end - 1].lstrip().startswith("#")):
        end -= 1
    comments = [line for line in lines[start + 1 : end] if line.startswith("#")]
    # Blank and indented lines behind it went with the section; what starts at the margin belongs to what follows.
    while end < after and (not lines[end].strip() or lines[end][0] in " \t"):
        end += 1
    return [*lines[:start], *comments, new, *lines[end:]]


def _refuse_a_broken_file(text: str, config: dict, section: str, loader: type) -> None:
    """Read config.yaml's new text back before it is written.

    Args:
        text: The new text.
        config: What it should say.
        section: The section that was replaced.
        loader: A loader that keeps an ``!include`` as it is.

    Raises:
        ConfigurationException: The text does not load, or says something
            else; it names what stands in the way.
    """
    written = dump({section: config[section]}, Dumper=TimePeriodDumper, allow_unicode=True, sort_keys=False)
    try:
        found, wanted = load(text, Loader=loader), {**config, **load(written, Loader=loader)}
        right = found == wanted or repr(found) == repr(wanted)  # .nan is not equal to itself
    except Exception as err:  # noqa: BLE001 - whatever stops it stops the next start
        mark = getattr(err, "problem_mark", None)
        if mark is not None and "undefined alias" in str(err):
            alias = re.search(r"\*([^\s,\]}]+)", text.splitlines()[mark.line][mark.column - 1 :])
            named = alias.group(1) if alias else "?"
            raise ConfigurationException(
                f"The section '{section}' in config.yaml holds the anchor &{named}, which line {mark.line + 1} uses as "
                f"*{named}, so nothing was saved. Write the value out in place of *{named}, then save again"
            ) from err
        right = False
    if not right:
        raise ConfigurationException(
            f"config.yaml would not read the same with the section '{section}' changed, so nothing was saved. Write the "
            "section as indented lines below its name in config.yaml, then save again"
        )


def edit_config_section(
    config_file: str, mutate: Callable[[dict], tuple[str | None, Any]]
) -> tuple[str | None, Any, Any]:
    """Change one section starting from what the user's file holds.

    Edits begin from the file, not from the running config: that one has the
    board's pins and the schema's defaults filled in, and writing it back put
    them into the user's file. The read, the change and the write happen under
    the write lock, so a save in between cannot be lost.

    Args:
        config_file: Path to the main config.yaml file.
        mutate: Gets the whole config as the files hold it (includes followed,
            secrets resolved), changes one section in place and returns that
            section's name and whatever its caller wants back. A name of None
            means there was nothing to change and nothing is written. Anything
            it raises aborts the edit before anything is written.

    Returns:
        The section's name, the section as written, and what ``mutate``
        returned; None and None in front of that when nothing was written.

    Raises:
        ConfigurationException: When the section could not be written.
    """
    with _yaml_write_lock:
        config = load_yaml_file(config_file) or {}
        section, result = mutate(config)
        if section is None:
            return None, None, result
        status = update_config_section(config_file, section, config[section], shown=False)
        if status["status"] == "error":
            raise ConfigurationException(status["message"], reason=status.get("reason"))
        return section, strip_default_values(config[section], {}, section), result


def read_section(config_file: str, section: str) -> "tuple[Any, SectionText]":
    """One section as the files hold it, includes followed and secrets resolved, and where it is written.

    For :func:`edit_section_entries`. The rest of the configuration is not
    built, which on a controller is most of the cost of reading it.

    Raises:
        ConfigurationException: It does not load.
    """
    from boneio.core.config.yaml_patch import read_section_text

    where = config_file
    try:
        held = read_section_text(config_file, section)
        where = str(held.path)
        node = held.nodes[1]
        if node is None:
            return None, held
        loader = BoneIOLoader("")
        loader._root = str(held.path.parent)
        return loader.construct_document(node), held
    except ConfigurationException:  # a file it includes
        raise
    except Exception as err:
        raise _unreadable(err, where) from err


def as_upgraded(config_file: str, text: str, section: str, stored: Any) -> Any:
    """The section as the application runs it when an upgrade could not write its change of it into the files yet.

    Args:
        text: The text of config.yaml.
        stored: The section as the files hold it; given back when nothing of it is still to be written.
    """
    from boneio.core.config.migrations import CURRENT_SCHEMA_VERSION
    from boneio.core.config.migrations.v8_dead_entries import has_pins
    from boneio.core.config.migrations.v11_remote_actions import has_legacy_actions

    if section == "boneio":
        return stored  # what an upgrade writes there is how far it got
    version = re.search(r"^[^#\n]*\bconfig_version['\"]?\s*:\s*(\d+)", text, re.MULTILINE)
    if (
        version is not None and int(version.group(1)) >= CURRENT_SCHEMA_VERSION
        and re.search(r"\bmigrations_left['\"]?\s*:(?!\s*\[\s*\])", text) is None
        # What is read so whatever the version says (see _run_config_migrations).
        and not (section == "modbus" and isinstance(stored, dict))
        and not has_pins({section: stored}) and not has_legacy_actions({section: stored})
    ):
        return stored  # as nearly always, and without reading the rest
    doc, _ = _run_config_migrations(load_yaml_file(config_file))
    return doc.get(section)


def with_secret_refs(
    seen: Any, held: "SectionText", fields: dict[int | None, dict], store: bool = True
) -> dict[int | None, dict]:
    """``fields`` of :func:`edit_section_entries` with each value that was ``!secret name`` a reference again.

    See :func:`_list_secret_refs`, also for ``store``.
    """
    if not fields or "!secret" not in held.text:
        return fields
    changed = {
        index: {**((seen or {}) if index is None else seen[index]), **values} for index, values in fields.items()
    }
    whole = changed[None] if None in changed else [changed.get(i, entry) for i, entry in enumerate(seen)]
    whole = _list_secret_refs(held.path, held.name, whole, store)
    return {
        index: {key: (whole if index is None else whole[index])[key] for key in values}
        for index, values in fields.items()
    }


def edit_section_entries(
    config_file: str,
    section: str,
    seen: Any,
    held: "SectionText",
    fields: dict[int | None, dict],
    removed: set[int],
    added: list[dict],
    new: str | None = None,
) -> bool:
    """Make changes decided on ``seen`` in the file, entry by entry, as long as the file still holds it.

    See :func:`boneio.core.config.yaml_patch.edit_entries` for ``fields``,
    ``removed`` and ``added``, and for what stays as it is. A field that was
    ``!secret name`` stays a reference, as :func:`_list_secret_refs` says. It
    was decided on what the application runs: see ``SETTLED_BY_SAVE``.

    Args:
        config_file: Path to the main config.yaml file.
        section: The section.
        seen: The section, and ``held`` where it is written, as
            :func:`read_section` gave them.
        new: What :func:`~boneio.core.config.yaml_patch.edited_text` made of
            ``held`` with these changes, if it was asked.

    Returns:
        False when the section is not ``seen`` any more; nothing is written.

    Raises:
        YamlPatchError: The section cannot be changed entry by entry.
        ConfigurationException: The files do not load.
    """
    from boneio.core.config.migrations import SETTLED_BY_SAVE, settle
    from boneio.core.config.yaml_patch import edit_entries, edited_text

    with _yaml_write_lock:
        if not held.is_current():
            now, held = read_section(config_file, section)
            if now != seen:
                return False
            new = None
        if fields and "!secret" in held.text:
            # Refused, if it has to be, before a changed secret is stored.
            if new is None:
                edited_text(held, fields, removed, added)
            new = None
            fields = with_secret_refs(seen, held, fields)
        named = _in_memory_v11_entries(config_file, [*fields.values(), *added])
        edit_entries(config_file, section, fields, removed, added, held, new)
        if section in SETTLED_BY_SAVE:
            settle(config_file, SETTLED_BY_SAVE[section])
        _write_missing_entries(config_file, named)
        return True


def update_yaml_field(config_file: str, section: str, field: str, value: str) -> dict:
    """Update a single field within a YAML section without overwriting other fields.

    Takes the same lock as update_config_section: both read the whole file,
    edit it in memory and write it back, so running side by side the later
    write silently undid the earlier one.

    See _update_yaml_field for the arguments.
    """
    with _yaml_write_lock:
        return _update_yaml_field(config_file, section, field, value)


def _update_yaml_field(config_file: str, section: str, field: str, value: str) -> dict:
    """Update a single field within a YAML section without overwriting other fields.

    Supports nested sections via dot notation (e.g. 'web.cloud' to target
    the 'cloud' subsection inside 'web').

    Args:
        config_file: Path to the main config.yaml file.
        section: Section path, dot-separated for nesting (e.g. 'web' or 'web.cloud').
        field: Field name to add or update.
        value: New value for the field.

    Returns:
        dict: Status response with success/error message.
    """
    try:
        with open(config_file, encoding="utf-8") as f:
            lines = f.readlines()

        section_parts = section.split(".")
        field_pattern = re.compile(rf"^(\s+){re.escape(field)}:\s*.*$")

        # Track which level of nesting we've matched
        matched_depth = 0
        target_indent = -1
        field_found = False
        insert_index = -1
        updated_lines = []

        for line in lines:
            stripped = line.strip()
            line_indent = len(line) - len(line.lstrip())

            # Check if we left the current matched section
            if matched_depth > 0 and stripped and line_indent <= target_indent:
                # Dropped out of the deepest matched section
                if matched_depth == len(section_parts):
                    matched_depth = 0
                    target_indent = -1
                else:
                    matched_depth = 0
                    target_indent = -1

            # Try to match next section part
            if matched_depth < len(section_parts):
                expected = section_parts[matched_depth]
                expected_pattern = re.compile(rf"^{re.escape(expected)}:\s*(.*)?$")
                if expected_pattern.match(stripped):
                    expected_indent = matched_depth * 2
                    if matched_depth == 0 or line_indent > 0:
                        matched_depth += 1
                        target_indent = line_indent
                        if matched_depth == len(section_parts):
                            insert_index = len(updated_lines) + 1
                        updated_lines.append(line)
                        continue

            # Inside target section — look for the field
            if matched_depth == len(section_parts):
                expected_field_indent = target_indent + 2
                if stripped and line_indent <= target_indent:
                    # Left the section
                    matched_depth = 0
                    target_indent = -1
                elif field_pattern.match(line) and line_indent == expected_field_indent:
                    # Replace existing field value
                    indent = " " * expected_field_indent
                    updated_lines.append(f"{indent}{field}: {value}\n")
                    field_found = True
                    continue
                else:
                    if stripped:
                        insert_index = len(updated_lines) + 1

            updated_lines.append(line)

        if not field_found and insert_index >= 0:
            indent = " " * ((len(section_parts)) * 2)
            updated_lines.insert(insert_index, f"{indent}{field}: {value}\n")

        full_path = f"{section}.{field}"
        write_atomically(config_file, "".join(updated_lines))

        _LOGGER.info("Updated field '%s' = '%s'", full_path, value)
        return {"status": "success", "message": f"Field '{full_path}' updated"}

    except Exception as e:
        _LOGGER.error("Error updating field '%s.%s': %s", section, field, e)
        return {"status": "error", "message": str(e)}

"""Narrow, comment-preserving edits to config.yaml.

The panel writes single settings into a file people also edit by hand, full of
comments and ``!secret`` references. Round-tripping it through a YAML parser
would lose both, so edits are made on lines — the same reason
:func:`boneio.core.config.yaml_util.update_yaml_field` works that way.

That function can only change a field in a section that already exists. This
adds the missing half: creating the section first, and quoting the value so it
survives the trip back through the parser.
"""

from __future__ import annotations

import codecs
import functools
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ParamSpec, TypeVar

import yaml

from boneio.core.atomic_file import write_atomically
from boneio.core.config.write_lock import CONFIG_WRITE_LOCK
from boneio.core.config.yaml_compat import FastSafeLoader

_LOGGER = logging.getLogger(__name__)

#: Two spaces per level, matching the rest of the file and update_yaml_field.
INDENT = "  "


class YamlPatchError(Exception):
    """Raised when the file cannot be edited safely."""


class SecretsPatchError(YamlPatchError):
    """Raised when secrets.yaml cannot take a value safely."""


_P = ParamSpec("_P")
_R = TypeVar("_R")


def _locked(func: Callable[_P, _R]) -> Callable[_P, _R]:
    """Run a read-modify-write under the lock every config save takes."""

    @functools.wraps(func)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        with CONFIG_WRITE_LOCK:
            return func(*args, **kwargs)

    return wrapper


def read_plain(text: str, secrets: dict[str, str] | None = None) -> Any:
    """What one YAML file says by itself: a tag it has, such as ``!include``, reads as ``(tag, value)``.

    Args:
        text: The file's text.
        secrets: Values to read in place of a ``!secret`` of that name.
    """

    class Loader(FastSafeLoader):
        pass

    def tagged(loader: Any, suffix: str, node: yaml.Node) -> Any:
        if isinstance(node, yaml.MappingNode):
            value: Any = loader.construct_mapping(node, deep=True)
        elif isinstance(node, yaml.SequenceNode):
            value = loader.construct_sequence(node, deep=True)
        else:
            value = loader.construct_scalar(node)
            if suffix == "secret" and secrets and value in secrets:
                return secrets[value]
        return f"!{suffix}", value

    Loader.add_multi_constructor("!", tagged)
    return yaml.load(text, Loader=Loader)  # noqa: S506 - a safe loader


def with_mark_of(path: str | Path, text: str) -> str:
    """``text`` behind the byte order mark that ``path`` starts with, if it does.

    A text is edited without it: the places the YAML loader gives do not count it.
    """
    with open(path, "rb") as file:
        marked = file.read(len(codecs.BOM_UTF8)) == codecs.BOM_UTF8
    return "\ufeff" + text if marked and not text.startswith("\ufeff") else text


def checked_text(path: str | Path, text: str, same: Callable[[Any, Any], bool]) -> str:
    """The new text of a YAML file as it is to be written, once it was read back.

    Args:
        path: The file.
        text: Its new text.
        same: Whether the new content is what it should be; gets the file's
            content (see :func:`read_plain`) as it is and as it would be.

    Raises:
        YamlPatchError: The new text does not load, or says something else.
            The file is as it was.
    """
    path = Path(path)
    try:
        right = same(read_plain(path.read_bytes().decode("utf-8")), read_plain(text))
    except (yaml.YAMLError, ValueError) as err:
        raise YamlPatchError(f"{path.name} would not load after the change; it is as it was") from err
    if not right:
        raise YamlPatchError(f"{path.name} would not say the same after the change; it is as it was")
    return with_mark_of(path, text)


def replace_text(path: str | Path, text: str, same: Callable[[Any, Any], bool]) -> None:
    """Write a YAML file anew, after reading the new text back; see :func:`checked_text`."""
    write_atomically(path, checked_text(path, text, same))


def set_mapping_values(config_file: str | Path, section: str, values: dict[str, int | list[int]]) -> None:
    """Set numbers in a top-level section that is a mapping, whatever form it is written in, in one write.

    A section kept in a file of its own is changed in that file; one that is
    empty or not there is made. Every other byte stays as it is.

    Raises:
        YamlPatchError: The section cannot be changed in place, as when it is
            an alias. The files are as they were.
    """
    path = Path(config_file)
    text = path.read_bytes().decode("utf-8-sig")
    root = node = yaml.compose(text, Loader=FastSafeLoader)
    inner = False  # whether the file is the section itself
    if isinstance(root, yaml.MappingNode):
        node = _node_at(root, section)
        if node is not None and node.tag == "!include":
            path = path.parent / node.value
            text = path.read_bytes().decode("utf-8-sig")
            root = node = yaml.compose(text, Loader=FastSafeLoader)
            inner = True
    newline = "\r\n" if "\r\n" in text else "\n"
    entries = [f"{key}: {value}" for key, value in values.items()]
    edits: list[tuple[int, int, str]] = []

    if root is None or (node is None and not root.flow_style):
        # Nothing there: at the end of the file, before the mark of its end.
        end = root.end_mark.index if root is not None else len(text)
        end = max(end, len(text)) if not re.search(r"^\.\.\.", text[end:], re.MULTILINE) else end
        lead = newline if text[:end] and not text[:end].endswith("\n") else ""
        lines = entries if inner else [f"{section}:", *(f"  {entry}" for entry in entries)]
        edits.append((end, end, lead + newline.join(lines) + newline))
    elif node is None:
        first = root.value[0][0].start_mark.index if root.value else root.start_mark.index + 1
        edits.append((first, first, f"{section}: {{{', '.join(entries)}}}" + (", " if root.value else "")))
    elif isinstance(node, yaml.MappingNode) and node.value:
        first = node.value[0][0].start_mark
        if first.index < node.start_mark.index or (not inner and node.start_mark.index < _key_end(root, section)):
            raise YamlPatchError(f"'{section}' in {path.name} stands for something written elsewhere")
        added = ""
        for (key, value), entry in zip(values.items(), entries):
            old = _node_at(node, key)
            if isinstance(old, yaml.SequenceNode) and not old.flow_style:
                # Items on lines of their own, as a save writes them: they go, and the new value is beside the key.
                name = next(name for name, _ in node.value if name.value == key)
                colon = text.index(":", name.end_mark.index) + 1
                start = text.rfind("\n", 0, old.start_mark.index) + 1
                end = re.compile(r"[ \t]*(\r?\n)?").match(text, old.value[-1].end_mark.index).end()
                edits += [(colon, colon, f" {value}"), (start, end, "")]
            elif old is not None:
                start, end = old.start_mark.index, old.end_mark.index
                edits.append((start, end, str(value) if start < end else f" {value}"))
            elif node.flow_style:
                added += f"{entry}, "
            else:
                added += f"{entry}{newline}{' ' * first.column}"
        edits.append((first.index, first.index, added))
    elif node.start_mark.index == node.end_mark.index and not root.flow_style:
        # Nothing after the colon: lines of its own below it, past a comment.
        column = next(name.start_mark.column for name, _ in root.value if name.value == section)
        end = re.compile(r"\r?\n|\Z").search(text, node.start_mark.index).start()
        edits.append((end, end, "".join(f"{newline}{' ' * column}  {entry}" for entry in entries)))
    else:
        flow = f" {{{', '.join(entries)}}}"
        edits.append((node.start_mark.index, node.end_mark.index, flow[text[node.start_mark.index - 1].isspace():]))

    def same(before: Any, after: Any) -> bool:
        held = before if inner else (before or {}).get(section)
        wanted = {**(held or {}), **values}
        return after == (wanted if inner else {**(before or {}), section: wanted})

    # From the end, and at one place an insertion after what it stands before.
    for start, end, new in sorted(edits, key=lambda e: e[:2], reverse=True):
        text = text[:start] + new + text[end:]
    replace_text(path, text, same)


def _key_end(root: yaml.MappingNode, key: str) -> int:
    """Where the last ``key`` of a mapping ends."""
    return max((name.end_mark.index for name, _ in root.value if name.value == key), default=0)


def quote_scalar(value: str) -> str:
    """Render a string so YAML reads it back unchanged.

    Always double-quoted, which matters more than it looks: CSP keywords carry
    their own single quotes, and ``frame_ancestors: 'self'`` parses as the bare
    word ``self`` — a host name, not the keyword. The directive would then
    silently mean something else.

    Args:
        value: The string to write.

    Returns:
        A double-quoted YAML scalar.
    """
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


#: Tokens matching this are written bare, so the file reads the way someone
#: would type it. Deliberately narrow: it starts with a letter, so `*` — which
#: YAML reads as an alias reference and rejects outright — never qualifies, and
#: it admits no whitespace, so the `": "` that would turn an entry into a
#: mapping cannot occur.
_PLAIN_ITEM = re.compile(r"^[A-Za-z][A-Za-z0-9._:/@%+~=&?-]*$")

#: Words YAML reads as something other than a string, so an entry spelling one
#: of them must be quoted or it stops being text. `none` is deliberately absent
#: — YAML's null is `null` or `~`, and `none` is the CSP keyword, which would
#: look wrong quoted beside a bare `self`.
_YAML_WORDS = frozenset({"true", "false", "yes", "no", "on", "off", "null"})


def item_scalar(value: str) -> str:
    """Render a list entry, quoting only when YAML would read it wrongly.

    The list form exists so config.yaml reads as someone would write it, which
    quoting every entry undoes. Anything that is not plainly a word or an
    address is still quoted.

    Args:
        value: The entry to write.

    Returns:
        A bare or double-quoted YAML scalar.
    """
    if _PLAIN_ITEM.match(value) and value.lower() not in _YAML_WORDS:
        return value
    return quote_scalar(value)


def _line_key(line: str) -> tuple[str, int, str] | None:
    """Split a line into (key, indent, remainder), or None if it is not a key.

    Args:
        line: One line of the file.

    Returns:
        Tuple of key, indent width and whatever followed the colon.
    """
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or ":" not in stripped:
        return None
    key, _, rest = stripped.partition(":")
    if not key or key.startswith("-"):
        return None
    return key.strip(), len(line) - len(line.lstrip()), rest.strip()


@_locked
def set_block_list(
    config_file: str | Path, path: tuple[str, ...], field: str, items: list[str]
) -> None:
    """Replace a field with a block list, creating the section if needed.

    ``update_yaml_field`` writes ``key: value`` on one line, which cannot
    express the shape config.yaml should hold for something people edit::

        security:
          frame_ancestors:
            - self
            - https://homeassistant.local:8123

    Anything already stored under the field — a scalar, or an older list — is
    replaced whole. Everything around it, comments included, is untouched.

    Args:
        config_file: Path to config.yaml.
        path: Section path, outermost first, e.g. ``("web", "security")``.
        field: Field name to write.
        items: List entries, written as double-quoted scalars.

    Raises:
        YamlPatchError: If the section cannot be created — see
            :func:`ensure_section`.
    """
    ensure_section(config_file, path)

    file_path = Path(config_file)
    lines = file_path.read_text(encoding="utf-8").splitlines(keepends=True)

    field_indent = len(path) * len(INDENT)
    block = f"{INDENT * len(path)}{field}:\n" + "".join(
        f"{INDENT * (len(path) + 1)}- {item_scalar(item)}\n" for item in items
    )

    depth = 0
    parent_indent = -1
    start = None
    end = None

    for index, line in enumerate(lines):
        parsed = _line_key(line)

        if start is not None:
            # Inside the old value: its own entries are indented past the
            # field, and anything at or left of it belongs to someone else.
            stripped = line.strip()
            indent = len(line) - len(line.lstrip())
            if stripped and indent <= field_indent:
                end = index
                break
            continue

        if parsed is None:
            continue
        key, indent, rest = parsed

        if depth == len(path) and key == field and indent == field_indent:
            start = index
            continue

        if depth and indent <= parent_indent:
            break

        if depth < len(path) and key == path[depth] and indent == depth * len(INDENT):
            depth += 1
            parent_indent = indent
            del rest

    if start is None:
        # ensure_section guarantees the section exists, so the field is simply
        # new: it goes at the top of the section, where a reader looks first.
        insert_at = _section_body_start(lines, path)
        lines.insert(insert_at, block)
    else:
        lines[start : (end if end is not None else len(lines))] = [block]

    write_atomically(file_path, "".join(lines))
    _LOGGER.info("Wrote %s.%s (%d entries)", ".".join(path), field, len(items))


def _section_body_start(lines: list[str], path: tuple[str, ...]) -> int:
    """The index just after a section's own header line.

    Args:
        lines: File lines.
        path: Section path, outermost first.

    Returns:
        Index at which the section's contents begin.
    """
    depth = 0
    for index, line in enumerate(lines):
        parsed = _line_key(line)
        if parsed is None:
            continue
        key, indent, _ = parsed
        if key == path[depth] and indent == depth * len(INDENT):
            depth += 1
            if depth == len(path):
                return index + 1
    return len(lines)


@_locked
def ensure_section(config_file: str | Path, path: tuple[str, ...]) -> bool:
    """Make sure a nested mapping exists, creating the missing levels.

    Args:
        config_file: Path to config.yaml.
        path: Section path, outermost first, e.g. ``("web", "security")``.

    Returns:
        True if the file was changed, False if the section was already there.

    Raises:
        YamlPatchError: If a level exists but is not an editable mapping —
            most importantly ``web: !include web.yaml``, where writing here
            would put the setting in a file nothing reads.
    """
    if not path:
        raise YamlPatchError("No section path given.")

    file_path = Path(config_file)
    lines = file_path.read_text(encoding="utf-8").splitlines(keepends=True)

    depth = 0
    parent_indent = -1
    insert_at = len(lines)

    for index, line in enumerate(lines):
        parsed = _line_key(line)
        if parsed is None:
            continue
        key, indent, rest = parsed

        if depth and indent <= parent_indent:
            # Left the section we were inside without finding the next level.
            # Back up over the blank lines that separated it from what follows,
            # so the new block joins the section rather than being stranded
            # past its own whitespace.
            insert_at = index
            while insert_at > 0 and not lines[insert_at - 1].strip():
                insert_at -= 1
            break

        if depth < len(path) and key == path[depth] and indent == depth * len(INDENT):
            if rest and not rest.startswith("#"):
                raise YamlPatchError(
                    f"'{'.'.join(path[: depth + 1])}' is not a plain section in "
                    f"config.yaml (it reads '{rest}'). Edit that file directly."
                )
            depth += 1
            parent_indent = indent
            insert_at = index + 1
            if depth == len(path):
                return False

    missing = path[depth:]
    block = "".join(
        f"{INDENT * (depth + offset)}{key}:\n" for offset, key in enumerate(missing)
    )
    lines.insert(insert_at, block)
    write_atomically(file_path, "".join(lines))
    _LOGGER.info("Created section '%s' in %s", ".".join(path), file_path)
    return True


def _find_section_line(lines: list[str], path: tuple[str, ...]) -> int | None:
    """Index of the line declaring a nested key, or None if it is not there.

    Args:
        lines: File lines.
        path: Section path, outermost first.

    Returns:
        The index of the key's own line, or None.
    """
    depth = 0
    for index, line in enumerate(lines):
        parsed = _line_key(line)
        if parsed is None:
            continue
        key, indent, _ = parsed
        if depth and indent <= (depth - 1) * len(INDENT):
            return None
        if key == path[depth] and indent == depth * len(INDENT):
            depth += 1
            if depth == len(path):
                return index
    return None


def has_section(config_file: str | Path, path: tuple[str, ...]) -> bool:
    """Whether a nested key is present in the file.

    Separate from :func:`remove_section` so a caller can find out before doing
    anything irreversible — such as writing a backup copy over the one it made
    the last time it was asked.

    Args:
        config_file: Path to config.yaml.
        path: Section path, outermost first.

    Returns:
        True when the key is there.

    Raises:
        YamlPatchError: If the path is empty.
    """
    if not path:
        raise YamlPatchError("No section path given.")
    lines = Path(config_file).read_text(encoding="utf-8").splitlines(keepends=True)
    return _find_section_line(lines, path) is not None


@_locked
def remove_section(config_file: str | Path, path: tuple[str, ...]) -> bool:
    """Delete a nested mapping key and everything under it.

    Written for one job: taking the pre-1.6 ``web.auth`` block out of a
    configuration after its account has been migrated into the hashed store.
    Nothing reads it any more, and it still holds the owner's password in
    plain text — in the file, and in every backup and diagnostic bundle made
    since.

    Line-based rather than a parse-and-dump, for the usual reason: the file
    belongs to the owner, and round-tripping it through a YAML library would
    return their comments, ordering and ``!include`` directives as something
    they did not write.

    Comment lines immediately above the key are removed with it. They describe
    the block, and leaving them behind stranded over an unrelated setting is
    worse than taking one comment too many.

    Args:
        config_file: Path to config.yaml.
        path: Section path, outermost first, e.g. ``("web", "auth")``.

    Returns:
        True if something was removed, False if the key was not there.

    Raises:
        YamlPatchError: If the path is empty.
    """
    if not path:
        raise YamlPatchError("No section path given.")

    file_path = Path(config_file)
    lines = file_path.read_text(encoding="utf-8").splitlines(keepends=True)

    start = _find_section_line(lines, path)
    if start is None:
        return False
    key_indent = len(lines[start]) - len(lines[start].lstrip())

    # Everything indented under the key belongs to it, blank lines included
    # while more indented content follows.
    end = start + 1
    while end < len(lines):
        line = lines[end]
        if not line.strip():
            following = next(
                (i for i in range(end + 1, len(lines)) if lines[i].strip()), None
            )
            if following is None:
                break
            next_indent = len(lines[following]) - len(lines[following].lstrip())
            if next_indent <= key_indent:
                break
            end += 1
            continue
        indent = len(line) - len(line.lstrip())
        if indent <= key_indent:
            break
        end += 1

    # Take the comment block sitting directly on top of it.
    while start > 0:
        above = lines[start - 1].strip()
        if above.startswith("#"):
            start -= 1
            continue
        break

    del lines[start:end]
    write_atomically(file_path, "".join(lines))
    return True


#: A field that defers to secrets.yaml, with the name it defers under. The
#: trailing part is deliberately greedy about nothing: a reference is one word,
#: and anything else is a value that happens to start with the tag.
_SECRET_REFERENCE = re.compile(r"^!secret\s+(\S+)$")

#: A section kept in a file of its own.
_INCLUDE_REFERENCE = re.compile(r"^!include\s+(\S+)$")


def resolve_field(config_file: str | Path, path: tuple[str, ...]) -> tuple[Path, tuple[str, ...]]:
    """Follow a top-level ``!include`` to the file that really holds a field.

    Every shipped controller has ``mqtt: !include mqtt.yaml`` — that file is
    the per-device one, and the broker password is the thing it exists for. A
    line edit against config.yaml would find no ``mqtt:`` block to edit there
    and create one, which YAML then reads instead of the include: the password
    would be written twice, in two places, and the device would use neither the
    old one nor reliably the new.

    Only the outermost level is followed, because that is the only level the
    loader can put in another file.

    Args:
        config_file: Path to config.yaml.
        path: Field path, outermost first, e.g. ``("mqtt", "password")``.

    Returns:
        The file to edit, and the path within it. Inside an included file the
        contents *are* the section, so the first element is dropped.
    """
    file_path = Path(config_file)
    if len(path) < 2:
        return file_path, path

    lines = file_path.read_text(encoding="utf-8").splitlines(keepends=True)
    index = _find_section_line(lines, path[:1])
    if index is None:
        return file_path, path
    parsed = _line_key(lines[index])
    if parsed is None:
        return file_path, path
    match = _INCLUDE_REFERENCE.match(_strip_comment(parsed[2]))
    if match is None:
        return file_path, path
    # Same rule as BoneIOLoader.include: relative to the file that names it.
    return file_path.parent / match.group(1).strip("'\""), path[1:]


@_locked
def append_list_entries(config_file: str | Path, section: str, entries: list[dict]) -> None:
    """Add entries at the end of a top-level list section; every line already there stays as it is.

    Only the new entries are written, after the section's last line, at the
    indent its items have. Entries already there keep their keys, their
    order, their comments and their ``!secret`` references, which writing the
    whole section back from parsed values would not. A section kept in a file
    of its own (``remote_inputs: !include remote_inputs.yaml``) grows in that
    file; a missing one is added at the end of config.yaml.

    Args:
        config_file: Path to config.yaml.
        section: The top-level list section.
        entries: Plain entries to add, cleaned as a section save cleans them.

    Raises:
        YamlPatchError: When the section is not a block list (or empty) to add to.
    """
    from boneio.core.config.yaml_util import TimePeriodDumper, strip_default_values

    block = yaml.dump(strip_default_values(entries), Dumper=TimePeriodDumper,
                      default_flow_style=False, allow_unicode=True, sort_keys=False)
    file_path = Path(config_file)
    lines = file_path.read_text(encoding="utf-8").splitlines(keepends=True)
    start = _find_section_line(lines, (section,))
    if start is None:
        lines.append(("" if not lines or lines[-1].endswith("\n") else "\n") + f"{section}:\n" + block)
        write_atomically(file_path, "".join(lines))
        return
    rest = _strip_comment(_line_key(lines[start])[2])
    include = _INCLUDE_REFERENCE.match(rest)
    if include:
        # The included file is the list itself.
        file_path = file_path.parent / include.group(1)
        lines = file_path.read_text(encoding="utf-8").splitlines(keepends=True) if file_path.exists() else []
        if all(line.strip() in ("", "[]") for line in lines):
            lines = []
        start, rest = -1, ""
    elif rest == "[]":
        lines[start] = f"{section}:\n"
        rest = ""
    if rest:
        raise YamlPatchError(f"'{section}' is not a block list (it reads '{rest}'); edit the file directly.")
    end, indent = start + 1, None
    for index in range(start + 1, len(lines)):
        line = lines[index]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if line[0] not in " -" and include is None:
            break  # the next top-level key
        if indent is None and stripped.startswith("-"):
            indent = line[: len(line) - len(line.lstrip())]
        end = index + 1
    if end and not lines[end - 1].endswith("\n"):
        lines[end - 1] += "\n"
    lines.insert(end, "".join((indent or "") + line for line in block.splitlines(keepends=True)))
    write_atomically(file_path, "".join(lines))


def _node_at(node: yaml.Node | None, key: str) -> yaml.Node | None:
    """The value under ``key`` of a mapping node."""
    pairs = node.value if isinstance(node, yaml.MappingNode) else ()
    return next((value for name, value in pairs if name.value == key), None)


@_locked
def set_entry_scalars(
    config_file: str | Path, section: str, index: int, block: str, values: dict[str, str | int]
) -> None:
    """Change scalars in a mapping of one entry of a list section; every other byte stays as it is.

    A scalar that is not there is added after the mapping's last one. A
    section kept in a file of its own is changed in that file.

    Args:
        config_file: Path to config.yaml.
        section: The top-level list section.
        index: Which of its entries.
        block: The entry's field that holds the mapping.
        values: The mapping's fields to set.

    Raises:
        YamlPatchError: When the file has no such mapping of scalars to change.
    """
    file_path = Path(config_file)
    # Bytes, as reading text would turn \r\n into \n.
    text = file_path.read_bytes().decode("utf-8")
    entries = _node_at(yaml.compose(text, Loader=FastSafeLoader), section)
    if entries is not None and entries.tag == "!include":
        file_path = file_path.parent / entries.value
        text = file_path.read_bytes().decode("utf-8")
        entries = yaml.compose(text, Loader=FastSafeLoader)
    listed = entries.value if isinstance(entries, yaml.SequenceNode) else []
    mapping = _node_at(listed[index], block) if index < len(listed) else None
    # What an alias stands for is somewhere else in the file.
    if not isinstance(mapping, yaml.MappingNode) or not mapping.value or not all(
        isinstance(value, yaml.ScalarNode) and value.start_mark.index >= mapping.start_mark.index
        for _, value in mapping.value
    ):
        raise YamlPatchError(f"Cannot change '{block}' of entry {index} of '{section}'; edit the file directly.")
    edits: list[tuple[int, int, str]] = []
    first, last = mapping.value[0][0], mapping.value[-1][1].end_mark.index
    line_end = re.compile(r"\r?\n|\Z").search(text, last)
    newline, added = line_end.group() or "\n", ""
    for key, value in values.items():
        scalar = yaml.safe_dump(value, allow_unicode=True).splitlines()[0]
        old = _node_at(mapping, key)
        if old is not None:
            start, end = old.start_mark.index, old.end_mark.index
            edits.append((start, end, scalar if start < end else f" {scalar}"))
        elif mapping.flow_style:
            added += f", {key}: {scalar}"
        else:
            added += f"{newline}{' ' * first.start_mark.column}{key}: {scalar}"
    where = last if mapping.flow_style else line_end.start()
    for start, end, new in [(where, where, added), *sorted(edits, reverse=True)]:
        text = text[:start] + new + text[end:]
    try:
        yaml.compose(text, Loader=FastSafeLoader)
    except yaml.YAMLError as err:  # an alias of a value that had an anchor
        raise YamlPatchError(f"Cannot change '{block}' of entry {index} of '{section}'; edit the file directly.") from err
    write_atomically(file_path, text)


class _AsWritten(FastSafeLoader):
    """Reads a file without following ``!include`` or ``!secret``: a tagged value is its tag and its text."""


_AsWritten.add_multi_constructor(
    "!", lambda loader, tag, node: (tag, node.value if isinstance(node.value, str) else None)
)

_LINE_END = re.compile(r"\r?\n|\Z")


@dataclass(frozen=True, slots=True)
class SectionText:
    """A section as it is written: the file that holds it, its text, and where in it the section is."""

    path: Path
    #: The section's name; None when the file is the section itself.
    name: str | None
    text: str
    root: yaml.Node | None
    #: config.yaml, when the section is in a file of its own.
    named_in: tuple[Path, str] | None = None
    #: What the file begins with and ``text`` leaves out: a byte order mark, or nothing.
    mark: str = ""

    @property
    def called(self) -> str:
        """What a refusal calls it."""
        return f"'{self.name}'" if self.name else f"{self.path.name}"

    @property
    def nodes(self) -> tuple[yaml.Node | None, yaml.Node | None]:
        """The section's key and its value; None for what is not there."""
        if self.name is None:
            return None, self.root
        pairs = self.root.value if isinstance(self.root, yaml.MappingNode) else []
        # Of a section that is there twice the last one counts.
        return next((pair for pair in reversed(pairs) if pair[0].value == self.name), (None, None))

    def is_current(self) -> bool:
        """Whether the files still hold what was read."""
        both = [(self.path, self.text)] + ([self.named_in] if self.named_in else [])
        return all(_read_exactly(path)[1] == text for path, text in both)


def _read_exactly(path: Path) -> tuple[str, str]:
    """A file's byte order mark, if it has one, and its text with the line breaks it has."""
    # Bytes, as reading text would turn \r\n into \n.
    text = path.read_bytes().decode("utf-8")
    return ("\ufeff", text[1:]) if text.startswith("\ufeff") else ("", text)


def read_section_text(config_file: str | Path, section: str) -> SectionText:
    """Where a section is written, a top-level ``!include`` followed.

    Raises:
        OSError: A file cannot be read.
        yaml.YAMLError: It does not read as YAML.
    """
    path = Path(config_file)
    mark, text = _read_exactly(path)
    found = SectionText(path, section, text, yaml.compose(text, Loader=FastSafeLoader), mark=mark)
    held = found.nodes[1]
    if held is None or held.tag != "!include":
        return found
    from boneio.core.config.yaml_util import _refuse_protected

    named_in, path = (path, text), path.parent / held.value
    _refuse_protected(str(path), held)
    mark, text = _read_exactly(path)
    return SectionText(path, None, text, yaml.compose(text, Loader=FastSafeLoader), named_in, mark)


def _line_start(text: str, index: int) -> int:
    return text.rfind("\n", 0, index) + 1


def _after_line(text: str, index: int) -> int:
    """The start of the line after the one ``index`` is in."""
    return _LINE_END.search(text, index).end()


def _own_end(text: str, node: yaml.Node) -> int:
    """Where the node's own text ends; its end mark is past the comments and blank lines that follow it."""
    while isinstance(node, yaml.CollectionNode) and not node.flow_style and node.value:
        last = node.value[-1]
        key, value = last if isinstance(last, tuple) else (node, last)
        if value.start_mark.index < key.start_mark.index:
            # An alias: what it stands for is elsewhere in the file.
            if key is node:
                raise YamlPatchError("an entry ends in a YAML alias")
            return key.end_mark.index
        node = value
    end = node.end_mark.index
    if _is_text_block(node):
        kept = _KEEPS_BREAKS.match(text, node.start_mark.index) and text[end - 1] == "\n"
        # The empty lines after it are part of a |+ block and of no other.
        end = end - 1 if kept else len(text[:end].rstrip())
    return end


def _is_text_block(node: yaml.Node) -> bool:
    return isinstance(node, yaml.ScalarNode) and node.style in ("|", ">")


_KEEPS_BREAKS = re.compile(r"[^\n#]*?[|>]\d?\+")


def _last_leaf(node: yaml.Node) -> yaml.Node:
    """The last value written in the node: what a line break put after it could change."""
    while isinstance(node, yaml.CollectionNode) and node.value:
        last = node.value[-1]
        node = last[1] if isinstance(last, tuple) else last
    return node


def _dumped(value: object, flow: bool = False) -> str:
    """``value`` as a save writes it, without the last line break; ``flow`` for inside ``{}``."""
    from boneio.core.config.yaml_util import TimePeriodDumper

    if flow:
        value = [value]
    text = yaml.dump(value, Dumper=TimePeriodDumper, default_flow_style=flow, allow_unicode=True,
                     sort_keys=False, width=10_000).rstrip("\n")
    return text[1:-1] if flow else text


def _indented(block: str, column: int, newline: str) -> str:
    """Whole lines of ``block`` at ``column``."""
    return "".join(f"{' ' * column if line else ''}{line}{newline}" for line in block.split("\n"))


def _edited_mapping(text: str, node: yaml.MappingNode, fields: dict, newline: str) -> tuple[int, int, str]:
    """The part of ``text`` to replace, and by what, to give the mapping these fields; None takes a field out."""
    fields = dict(fields)
    first = node.value[0][0].start_mark
    if text[node.start_mark.index] == "&":
        raise YamlPatchError("the entry has a YAML anchor, and what its aliases stand for would change")
    if node.flow_style:
        return _edited_braces(text, node, fields, newline)

    column, begin = first.column, _line_start(text, first.index)
    lines, at = [], first.index
    for key, value in node.value:
        if not isinstance(key, yaml.ScalarNode):
            raise YamlPatchError("the entry is written in an unusual way")
        start = key.start_mark.index
        if start < at or key.start_mark.column != column:
            raise YamlPatchError("the entry is written in an unusual way")
        between = text[at : _line_start(text, start)] if start > at else ""
        if lines:
            lines.append(between)
        elif between.strip():
            lines.append(" " * column + between.lstrip())
        end = _own_end(text, value) if value.start_mark.index >= start else key.end_mark.index
        at = _after_line(text, end)
        if key.value not in fields:
            lines.append(" " * column + text[start:at])
        elif (new := fields.pop(key.value)) is not None:
            block = _dumped({key.value: new})
            if "\n" not in block and "\n" not in text[start:end] and isinstance(value, yaml.ScalarNode):
                lines.append(" " * column + block + text[end:at])  # with the comment beside it
            else:
                first_line, rest = block.partition("\n")[::2]
                beside = _comment_beside(text, key, value, end)
                if first_line.endswith(":") or not rest:
                    block = f"{first_line}{beside}" + (f"\n{rest}" if rest else "")
                else:
                    block += beside
                lines.append(_indented(block, column, newline))
    lines += [_indented(_dumped({key: new}), column, newline) for key, new in fields.items() if new is not None]
    # Before the first key stands what the entry starts with: spaces, or spaces and a dash.
    return begin, at, text[begin : first.index] + "".join(lines)[column:]


def _comment_beside(text: str, key: yaml.Node, value: yaml.Node, end: int) -> str:
    """The comment on the line of a field, or beside the end of a value that ends in the line; "" without one."""
    if _is_text_block(value):
        start = value.start_mark.index
    elif isinstance(value, yaml.CollectionNode) and not value.flow_style:
        start = key.end_mark.index
    else:
        start = end
    found = re.compile(r"[^\r\n#]*?([ \t]+#[^\r\n]*)").match(text, start)
    return found.group(1) if found else ""


def _edited_braces(text: str, node: yaml.MappingNode, fields: dict, newline: str) -> tuple[int, int, str]:
    """:func:`_edited_mapping` for an entry in ``{}``; the comments and line breaks between its fields stay."""
    start = text.index("{", node.start_mark.index)
    out = [text[start : node.value[0][0].start_mark.index]]
    for number, (key, value) in enumerate(node.value, 1):
        if value.start_mark.index < key.start_mark.index or not isinstance(key, yaml.ScalarNode):
            raise YamlPatchError("the entry is written in an unusual way")
        is_last = number == len(node.value)
        after = node.end_mark.index if is_last else node.value[number][0].start_mark.index
        between = text[value.end_mark.index : after]
        written = []
        if key.value not in fields:
            written.append(text[key.start_mark.index : value.end_mark.index])
        elif (new := fields.pop(key.value)) is not None:
            written.append(_dumped({key.value: new}, flow=True)[1:-1])
        if is_last:
            written += [_dumped({name: new}, flow=True)[1:-1] for name, new in fields.items() if new is not None]
        if written:
            out += [", ".join(written).replace("\r\n", "\n").replace("\n", newline), between]
            continue
        # Its comma goes with it, unless that is in a comment.
        comma = next((found.start() for found in re.finditer(r"#[^\n]*|,", between) if found.group() == ","), None)
        if comma is not None:
            between = between[:comma] + between[comma + 1 :]
        elif is_last and out[-1].strip() == ",":
            out.pop()
        rest = between.lstrip(" ")
        # A comment needs a space before it.
        out.append(between if rest.startswith("#") and out[-1][-1:] not in (" ", "\n") else rest)
    return start, node.end_mark.index, "".join(out)


def _item_start(text: str, item: yaml.Node, column: int, after: int) -> int:
    """The start of the line with the dash of a list item, ``column`` of it; not before ``after``."""
    line = _line_start(text, item.start_mark.index)
    while text[line : line + column].strip() or text[line + column : line + column + 1] != "-":
        if line <= after:
            raise YamlPatchError("the list is written in an unusual way")
        line = _line_start(text, line - 1)
    return line


def _edited(held: SectionText, fields: dict, removed: set[int], added: list[dict]) -> str:
    """The text of the file with the section changed."""
    text, section, called = held.text, held.name, held.called
    newline = "\r\n" if "\r\n" in text else "\n"
    key, value = held.nodes
    if value is not None and value.tag.startswith("!"):
        raise YamlPatchError(f"{called} is put together from several files")
    if key is not None and value.start_mark.index < key.start_mark.index:
        raise YamlPatchError(f"{called} is a YAML alias")
    if value is not None and value.value and text[value.start_mark.index] == "&":
        raise YamlPatchError(f"{called} has a YAML anchor, and what its aliases stand for would change")

    # A last line without a line break gets one while lines are moved about.
    unended = bool(text) and not text.endswith("\n")
    if unended:
        text += newline
    edits: list[tuple[int, int, str]] = []
    block = _dumped(added) if added else ""
    if value is None or not value.value or value.tag == "tag:yaml.org,2002:null":
        # Nothing is there: the whole section is written.
        block = _dumped({k: v for k, v in fields[None].items() if v is not None}) if None in fields else block
        column = 2 if None in fields and section is not None else 0
        lines = _indented(block, column, newline)
        if section is not None and key is None:
            ended = re.compile(r"^\.\.\.\s*$", re.MULTILINE).search(text)
            at = ended.start() if ended else len(text)
            return text[:at] + f"{section}:{newline}" + lines + text[at:]
        if value is not None and value.start_mark.index < value.end_mark.index:  # [] or {}
            start = key.end_mark.index + 1 if key is not None else value.start_mark.index
            edits.append((start, value.end_mark.index, ""))
        at = _after_line(text, value.end_mark.index) if value is not None else len(text)
        edits.append((at, at, lines))
    elif None in fields:
        if not isinstance(value, yaml.MappingNode):
            raise YamlPatchError(f"{called} is not a single block")
        start, end, new = _edited_mapping(text, value, fields[None], newline)
        if new.strip():
            edits.append((start, end, new))
        else:
            edits += _emptied(key, start, end, "{}", newline)
    else:
        if not isinstance(value, yaml.SequenceNode) or value.flow_style:
            raise YamlPatchError(f"{called} is not a list with each entry on its own lines")
        column = value.start_mark.column
        end = key.end_mark.index if key is not None else 0
        for index, item in enumerate(value.value):
            if item.start_mark.index < end:
                raise YamlPatchError("an entry is a YAML alias")
            start = _item_start(text, item, column, _line_start(text, end))
            end = _own_end(text, item)
            if index in removed:
                # Comments around it stay: one may be the heading of a group, or an entry somebody put aside.
                edits.append((start, _after_line(text, end), ""))
            elif index in fields:
                if not isinstance(item, yaml.MappingNode) or not item.value:
                    raise YamlPatchError("the entry is in a file of its own")
                edits.append(_edited_mapping(text, item, fields[index], newline))
        at = _after_line(text, end)
        if added:
            edits.append((at, at, _indented(block, column, newline)))
        elif len(removed) == len(value.value):
            edits += _emptied(key, at, at, "[]", newline)
    # From the end; at one place what is put in before what is taken out in front of it.
    for start, end, new in sorted(edits, key=lambda edit: edit[:2], reverse=True):
        text = text[:start] + new + text[end:]
    return text[: -len(newline)] if unended and text.endswith(newline) else text


def _emptied(key: yaml.Node | None, start: int, end: int, empty: str, newline: str) -> list[tuple[int, int, str]]:
    """The edits that leave a section empty: said beside its key, or as the only thing in its own file."""
    if key is None:
        return [(start, end, empty + newline)]
    after = key.end_mark.index + 1
    return [(start, end, ""), (after, after, f" {empty}")]


def _with_fields(entry: dict, fields: dict) -> dict:
    """``entry``, read by :class:`_AsWritten`, with these fields; None takes one out."""
    kept = {name: value for name, value in entry.items() if name not in fields}
    return kept | {name: _as_read(value) for name, value in fields.items() if value is not None}


def _as_read(value: object) -> object:
    return yaml.load(_dumped(value), Loader=_AsWritten)


def _check(held: SectionText, new: str, fields: dict, removed: set[int], added: list[dict]) -> None:
    """Raise unless ``new`` is the old file with exactly these changes.

    What is named holds what was asked, and the text of the rest is the same.
    """
    after = SectionText(held.path, held.name, new, yaml.compose(new, Loader=FastSafeLoader))
    plain = _AsWritten("")

    def others(of: SectionText) -> list:
        pairs = of.root.value if of.name is not None and isinstance(of.root, yaml.MappingNode) else []
        return [(key.value, of.text[value.start_mark.index : value.end_mark.index].rstrip(), _last_leaf(value).value)
                for key, value in pairs if key.value != of.name]

    def entry(of: SectionText, node: yaml.Node) -> tuple:
        return of.text[node.start_mark.index : _own_end(of.text, node)], _last_leaf(node).value

    old_value, new_value = held.nodes[1], after.nodes[1]
    good = others(held) == others(after)
    if None in fields:
        before = plain.construct_document(old_value) if old_value is not None else None
        good = good and plain.construct_document(new_value) == _with_fields(before or {}, fields[None])
    elif good := good and isinstance(new_value, yaml.SequenceNode):
        items = old_value.value if isinstance(old_value, yaml.SequenceNode) else []
        kept = [(index, item) for index, item in enumerate(items) if index not in removed]
        good = len(new_value.value) == len(kept) + len(added)
        for (index, item), now in zip(kept, new_value.value, strict=False):
            if index in fields:
                wanted = _with_fields(plain.construct_document(item), fields[index])
                good = good and plain.construct_document(now) == wanted
            else:
                good = good and entry(held, item) == entry(after, now)
        fresh = new_value.value[len(kept):]
        good = good and [plain.construct_document(node) for node in fresh] == [_as_read(value) for value in added]
    if not good:
        raise YamlPatchError(f"{held.called} would not hold exactly what was asked (a YAML anchor or alias, or a text "
                             "block that would gain or lose an empty line)")


#: What may read otherwise once the text around it changed: an anchor, an
#: alias, a merge, a text block whose empty lines count.
_NEEDS_READING = re.compile(r"(?:^|[\s,\[{:-])(?:[&*][^\s,\]}]|<<|[|>]\d?\+)")


def check_editable(held: SectionText, fields: dict, removed: set[int], added: list[dict]) -> None:
    """Raise as :func:`edited_text` would, without reading the new text again where that could find nothing.

    For showing what a change would do; what is written is always read again.

    Raises:
        YamlPatchError: The section cannot be changed so.
    """
    if _NEEDS_READING.search(held.text) or (held.root is not None and _is_text_block(_last_leaf(held.root))):
        edited_text(held, fields, removed, added)
    else:
        _edited(held, fields, removed, added)


def edited_text(held: SectionText, fields: dict, removed: set[int], added: list[dict]) -> str:
    """The new text of the file for :func:`edit_entries`, read again and checked; nothing is written.

    Raises:
        YamlPatchError: As :func:`edit_entries`.
    """
    try:
        new = _edited(held, fields, removed, added)
        _check(held, new, fields, removed, added)
    except yaml.YAMLError as err:
        raise YamlPatchError(f"{held.called} would not read after it (a YAML anchor or alias)") from err
    return new


@_locked
def edit_entries(
    config_file: str | Path,
    section: str,
    fields: dict[int | None, dict],
    removed: set[int],
    added: list[dict],
    held: SectionText | None = None,
    new: str | None = None,
) -> None:
    """Change, remove and add entries of a list section; every byte not named stays as it is.

    Comments, order, quoting, ``!include`` and ``!secret`` of the rest are
    kept, also inside a changed entry. The new text is read again before it is
    written: it has to hold exactly the old configuration with these changes.
    A section kept in a file of its own is changed in that file.

    Args:
        config_file: Path to config.yaml.
        section: The top-level section.
        fields: By the entry's index, the fields to set; None takes a field
            out. The only key of a single-block section is None.
        removed: Indexes of the entries to remove. Of comments only those on
            an entry's own lines go with it.
        added: New entries, put after the last one.
        held: The section as :func:`read_section_text` read it, if it is
            what the files hold now.
        new: What :func:`edited_text` made of ``held`` with these changes.

    Raises:
        YamlPatchError: When the section is written in a way that this could
            damage; nothing is written then.
    """
    held = held or read_section_text(config_file, section)
    if new is None:
        new = edited_text(held, fields, removed, added)
    if new != held.text:
        write_atomically(held.path, held.mark + new)


def _strip_comment(rest: str) -> str:
    """Drop a trailing comment from a line's value.

    Only used on lines being *read* to find a ``!secret`` reference, where the
    value is one word, so the ``#`` cannot be part of it.

    Args:
        rest: Whatever followed the colon.

    Returns:
        The value, without a trailing comment.
    """
    return rest.split("#", 1)[0].strip()


def secret_reference(config_file: str | Path, path: tuple[str, ...]) -> str | None:
    """The name a field defers to in secrets.yaml, if it defers at all.

    ``mqtt.password: !secret mqtt_pass`` means the password lives in
    secrets.yaml — quite possibly because config.yaml is in somebody's git
    repository. Writing the new password over the reference would put it there
    too, so a caller changing such a field has to know.

    Args:
        config_file: Path to config.yaml.
        path: Field path, outermost first, e.g. ``("mqtt", "password")``.

    A section kept in a file of its own is followed first, so the answer is
    about the line the device actually reads.

    Returns:
        The secret's name, or None when the field holds a plain value or is
        not in the file.
    """
    file_path, path = resolve_field(config_file, path)
    if not file_path.is_file():
        return None
    lines = file_path.read_text(encoding="utf-8").splitlines(keepends=True)
    index = _find_section_line(lines, path)
    if index is None:
        return None
    parsed = _line_key(lines[index])
    if parsed is None:
        return None
    match = _SECRET_REFERENCE.match(_strip_comment(parsed[2]))
    return match.group(1) if match else None


@_locked
def set_scalar(config_file: str | Path, path: tuple[str, ...], value: str) -> None:
    """Write a single value, creating the field if it is not there.

    ``update_yaml_field`` does nearly this, but writes the value unquoted and
    logs it — neither of which a password survives. Here the value is always a
    double-quoted scalar and never reaches the log.

    A section kept in a file of its own is followed first — every shipped
    controller keeps its mqtt section that way — so the value is written to
    the line the device actually reads.

    Args:
        config_file: Path to config.yaml.
        path: Field path, outermost first, e.g. ``("mqtt", "password")``.
        value: The value to store.

    Raises:
        YamlPatchError: If the section cannot be created — see
            :func:`ensure_section` — or if a section kept in its own file
            points at a file that is not there.
    """
    file_path, path = resolve_field(config_file, path)
    section, field = path[:-1], path[-1]
    if section:
        ensure_section(file_path, section)
    elif not file_path.is_file():
        # An include naming a file nothing created. Writing one here would
        # invent a section out of a typo.
        raise YamlPatchError(f"{file_path} does not exist.")

    lines = file_path.read_text(encoding="utf-8").splitlines(keepends=True)
    indent = INDENT * len(section)
    line = f"{indent}{field}: {quote_scalar(value)}\n"

    index = _find_section_line(lines, path)
    if index is not None:
        lines[index] = line
    elif section:
        lines.insert(_section_body_start(lines, section), line)
    else:
        # A file whose whole contents are the section: it has no header to
        # insert under, so the field goes at the end.
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(line)

    write_atomically(file_path, "".join(lines))
    # The value is the point of this function and stays out of the log.
    _LOGGER.info("Wrote %s in %s", ".".join(path), file_path.name)


@_locked
def set_secret(secrets_file: str | Path, name: str, value: str | int | float) -> None:
    """Store a value in secrets.yaml, leaving every other secret alone; see :func:`set_secrets`."""
    set_secrets(secrets_file, {name: value})


@_locked
def set_secrets(secrets_file: str | Path, values: dict[str, str | int | float]) -> None:
    """Store values in secrets.yaml, leaving every other secret alone.

    A number or a boolean is written as one, a text as a text, also one of
    digits: a reference gives its field what stands here, and the models take
    no one for the other. The new file is read before it replaces the old one.

    Args:
        secrets_file: Path to secrets.yaml.
        values: The values to store, by the secret's name.

    Raises:
        YamlPatchError: If the file is missing - a reference pointing at a file
            that is not there is not something to paper over by creating one -
            or would not read as what it held with these values; it is left
            as it was then.
    """
    file_path = Path(secrets_file)
    write_atomically(file_path, secrets_text(file_path, values))
    _LOGGER.info("Wrote the secrets %s", ", ".join(values))


def secrets_text(file_path: Path, values: dict[str, str | int | float]) -> str:
    """The text of secrets.yaml for :func:`set_secrets`, read again and checked; nothing is written."""
    if not file_path.is_file():
        raise SecretsPatchError(f"{file_path} does not exist.")

    lines = file_path.read_text(encoding="utf-8-sig").splitlines(keepends=True)
    for name, value in values.items():
        line = f"{name}: {quote_scalar(value) if isinstance(value, str) else _dumped(value).splitlines()[0]}\n"
        for index, existing in enumerate(lines):
            parsed = _line_key(existing)
            if parsed is not None and parsed[0] == name and parsed[1] == 0:
                lines[index] = line
                break
        else:
            if lines and not lines[-1].endswith("\n"):
                lines[-1] += "\n"
            lines.append(line)

    def same(before: Any, after: Any) -> bool:
        if not isinstance(before or {}, dict) or not isinstance(after, dict):
            return False
        # By their text: true is 1 to a comparison.
        return repr(sorted(after.items(), key=repr)) == repr(sorted({**(before or {}), **values}.items(), key=repr))

    try:
        return checked_text(file_path, "".join(lines), same)
    except YamlPatchError as err:
        raise SecretsPatchError(
            f"{file_path.name} would not read with {', '.join(values)} changed; change it there"
        ) from err


@_locked
def move_to_secret(
    config_file: str | Path, path: tuple[str, ...], name: str, *, overwrite: bool = False
) -> str | None:
    """Move a plain value into secrets.yaml and leave a ``!secret`` in its place.

    The secrets file is the one beside the file holding the field — that is
    where BoneIOLoader looks for it — and is created, 0600, when missing. A
    name already taken by a different value is not overwritten; the value goes
    under ``<name>_2``, ``<name>_3``… instead.

    Args:
        config_file: Path to config.yaml.
        path: Field path, outermost first, e.g. ``("mqtt", "password")``.
        name: The secret's preferred name.
        overwrite: Store the value under ``name`` whatever it held — for a
            field that referred to that secret before a save wrote it out.

    Returns:
        The name the value went under, or None when there was nothing to move:
        the field is missing, empty, or already a reference.

    Raises:
        YamlPatchError: If secrets.yaml is there but is not a mapping — adding
            a line to a file the loader cannot read would hide the value — or
            the field is written in a way that a line edit would break.
    """
    import os

    import yaml

    file_path, inner = resolve_field(config_file, path)
    if not file_path.is_file():
        return None
    lines = file_path.read_text(encoding="utf-8").splitlines(keepends=True)
    index = _find_section_line(lines, inner)
    if index is None:
        return None
    parsed = _line_key(lines[index])
    if parsed is None or _SECRET_REFERENCE.match(_strip_comment(parsed[2])):
        return None
    try:
        value = yaml.safe_load(parsed[2]) if parsed[2] else None
    except yaml.YAMLError as err:
        raise YamlPatchError(f"{file_path.name}: cannot read {'.'.join(inner)}") from err
    if value is None or value == "" or isinstance(value, (dict, list)):
        return None
    value = str(value)

    secrets_file = file_path.parent / "secrets.yaml"
    existing: dict = {}
    if secrets_file.is_file():
        try:
            loaded = yaml.safe_load(secrets_file.read_text(encoding="utf-8"))
        except yaml.YAMLError as err:
            raise YamlPatchError(f"{secrets_file} is not valid YAML") from err
        if loaded is not None and not isinstance(loaded, dict):
            raise YamlPatchError(f"{secrets_file} is not a mapping")
        existing = loaded or {}

    chosen, suffix = name, 1
    while not overwrite and chosen in existing and str(existing[chosen]) != value:
        suffix += 1
        chosen = f"{name}_{suffix}"
    lines[index] = f"{' ' * parsed[1]}{inner[-1]}: !secret {chosen}\n"
    text = "".join(lines)

    # Before anything is written: the reference has to stand for what the field held.
    def held(content: Any) -> str:
        for part in inner:
            content = content[part]
        return str(content)

    try:
        before = read_plain(file_path.read_text(encoding="utf-8"))
        after = read_plain(text, {chosen: value})
        right = held(before) == held(after) == value and _without(before, inner) == _without(after, inner)
    except (yaml.YAMLError, KeyError, TypeError) as err:
        raise YamlPatchError(f"{file_path.name}: cannot replace {'.'.join(inner)} in place") from err
    if not right:
        raise YamlPatchError(f"{file_path.name}: cannot replace {'.'.join(inner)} in place")

    if not secrets_file.is_file():
        write_atomically(secrets_file, "", mode=0o600)
    if chosen not in existing or str(existing[chosen]) != value:
        set_secret(secrets_file, chosen, value)
    # It holds a password now, whatever it held before.
    os.chmod(secrets_file, 0o600)

    write_atomically(file_path, text)
    _LOGGER.info("Moved %s in %s to secrets.yaml as %s", ".".join(inner), file_path.name, chosen)
    return chosen


def _without(content: Any, path: tuple[str, ...]) -> Any:
    """A copy of nested mappings without the field at ``path``."""
    if len(path) == 1:
        return {key: value for key, value in content.items() if key != path[0]}
    return {**content, path[0]: _without(content[path[0]], path[1:])}

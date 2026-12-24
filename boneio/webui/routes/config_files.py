"""File browsing and raw editor routes for BoneIO Web UI."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import yaml
from fastapi import Body, HTTPException, Request

from boneio.core.atomic_file import write_atomically
from boneio.core.config.sections import ACCESS_SECTIONS, PROTECTED_FILENAMES
from boneio.core.config.yaml_compat import FastSafeLoader
from boneio.webui.middleware.auth import require_fresh_password
from boneio.webui.routes.config_core import _get_app_state, router, tell_stored

_LOGGER = logging.getLogger(__name__)

def _resolve_safe_path(config_dir: Path, file_path: str) -> Path:
    """Resolve a user-supplied path and ensure it stays within config_dir.

    Prevents path traversal attacks (e.g. ``../../etc/passwd``).

    Args:
        config_dir: Root configuration directory.
        file_path: Relative path supplied by the client.

    Returns:
        Resolved absolute path guaranteed to be inside config_dir.

    Raises:
        HTTPException: If the path escapes config_dir or targets a protected file.
    """
    resolved_dir = config_dir.resolve()
    resolved_path = (config_dir / file_path).resolve()

    if not resolved_path.is_relative_to(resolved_dir):
        _LOGGER.warning(
            "Path traversal attempt blocked: %s (resolved to %s)",
            file_path,
            resolved_path,
        )
        raise HTTPException(status_code=403, detail="Access denied")

    if resolved_path.name in PROTECTED_FILENAMES:
        _LOGGER.warning("Access to protected file blocked: %s", resolved_path.name)
        raise HTTPException(status_code=403, detail="Protected file")

    return resolved_path


@router.get("/files")
async def list_files(path: str | None = None):
    """List files in the config directory."""
    config_dir = Path(_get_app_state().yaml_config_file).parent
    base_dir = _resolve_safe_path(config_dir, path) if path else config_dir.resolve()

    if not base_dir.exists():
        raise HTTPException(status_code=404, detail="Path not found")

    if not base_dir.is_dir():
        raise HTTPException(status_code=400, detail="Path is not a directory")

    resolved_config_dir = config_dir.resolve()

    def scan_directory(directory: Path):
        """Recursively scan directory for yaml/yml files."""
        items = []
        for entry in os.scandir(directory):
            if entry.name == ".git" or entry.name.startswith("venv"):
                continue
            if entry.name in PROTECTED_FILENAMES:
                continue
            relative_path = os.path.relpath(entry.path, resolved_config_dir)
            if entry.is_dir():
                children = scan_directory(Path(entry.path))
                if children:
                    items.append({"name": entry.name, "path": relative_path, "type": "directory", "children": children})
            elif entry.is_file():
                if entry.name.endswith((".yaml", ".yml")):
                    items.append({"name": entry.name, "path": relative_path, "type": "file"})
        return items

    try:
        items = [{"name": "config", "path": "", "type": "directory", "children": scan_directory(base_dir)}]
        return {"items": items}
    except HTTPException:
        raise
    except Exception as e:
        _LOGGER.error("Error listing files: %s", e)
        raise HTTPException(status_code=500, detail="Failed to list files") from e


@router.get("/files/{file_path:path}")
async def get_file_content(file_path: str):
    """Get content of a file."""
    config_dir = Path(_get_app_state().yaml_config_file).parent
    full_path = _resolve_safe_path(config_dir, file_path)

    if not full_path.exists():
        raise HTTPException(status_code=404, detail="File not found")

    if not full_path.is_file():
        raise HTTPException(status_code=400, detail="Path is not a file")

    if not full_path.name.endswith((".yaml", ".yml", ".json")):
        raise HTTPException(status_code=400, detail="Invalid file type")

    try:
        with open(full_path) as f:
            content = f.read()
        return {"content": content}
    except HTTPException:
        raise
    except Exception as e:
        _LOGGER.error("Error reading file %s: %s", file_path, e)
        raise HTTPException(status_code=500, detail="Failed to read file") from e


class _Tagged(FastSafeLoader):
    """Reads a file only to compare it: a tagged value (``!include``, ``!secret``) stays as written."""


_Tagged.add_multi_constructor("!", lambda loader, tag, node: (tag, loader.construct_scalar(node)))


def _load_tagged(text: str) -> object:
    """A file's YAML with tags kept as written, or None when it is no YAML."""
    try:
        return yaml.load(text, Loader=_Tagged)  # noqa: S506 - a safe loader with tags kept as text
    except yaml.YAMLError:
        return None


def _access_in(text: str) -> dict[str, object]:
    """The access sections a file's text holds as written, by name; empty when it holds none or is no YAML."""
    document = _load_tagged(text)
    if not isinstance(document, dict):
        return {}
    return {name: document[name] for name in ACCESS_SECTIONS if name in document}


def _include_targets(value: object, base: Path) -> list[Path]:
    """Every ``!include`` target anywhere in a tagged tree, resolved against the directory ``base``."""
    if isinstance(value, tuple):
        return [(base / value[1]).resolve()] if value[0].startswith("include") else []
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [t for item in value for t in _include_targets(item, base)]
    return []


def _reaches(value: object, base: Path, edited: Path, seen: frozenset[Path] = frozenset()) -> bool:
    """Whether a tagged tree includes ``edited`` (or a file above it) anywhere, through chained includes too."""
    for target in _include_targets(value, base):
        if edited == target or edited.is_relative_to(target):
            return True
        if target.is_file() and target not in seen:
            try:
                nested = _load_tagged(target.read_text(encoding="utf-8"))
            except OSError:
                continue
            if _reaches(nested, target.parent, edited, seen | {target}):
                return True
    return False


def _feeds_access(config_file: Path, edited: Path) -> bool:
    """Whether the main file builds an access section from ``edited``, by an include anywhere under it."""
    try:
        value = list(_access_in(config_file.read_text(encoding="utf-8")).values())
    except OSError:
        return False
    return _reaches(value, config_file.parent, edited.resolve())


def _changes_access(config_file: Path, edited: Path, old: str, new: str) -> bool:
    """Whether writing ``new`` over ``old`` in ``edited`` changes who may reach or change the controller.

    True when the file holds different access sections than before, or is a
    file the main one includes one of them from and changes at all.
    """
    if _access_in(old) != _access_in(new):
        return True
    return old != new and _feeds_access(config_file, edited)


@router.put("/files/{file_path:path}")
async def update_file_content(file_path: str, content: dict = Body(...), request: Request = None):  # type: ignore[assignment]
    """Update content of a file; a change of an access section wants the password again."""
    config_dir = Path(_get_app_state().yaml_config_file).parent
    full_path = _resolve_safe_path(config_dir, file_path)

    if not full_path.exists():
        raise HTTPException(status_code=404, detail="File not found")

    if not full_path.is_file():
        raise HTTPException(status_code=400, detail="Path is not a file")

    if not full_path.name.endswith((".yaml", ".yml", ".json")):
        raise HTTPException(status_code=400, detail="Invalid file type")

    new_text = content.get("content")
    if not isinstance(new_text, str):
        raise HTTPException(status_code=400, detail="'content' must be the file's text")
    old_text = await asyncio.to_thread(full_path.read_text, "utf-8")
    if _changes_access(Path(_get_app_state().yaml_config_file), full_path, old_text, new_text):
        require_fresh_password(request)

    try:
        await asyncio.to_thread(write_atomically, full_path, new_text)
        if new_text != old_text and full_path.suffix != ".json":
            # Which sections a file feeds depends on the includes: all of them.
            await tell_stored(["all"])
        return {"status": "success"}
    except HTTPException:
        raise
    except Exception as e:
        _LOGGER.error("Error writing file %s: %s", file_path, e)
        raise HTTPException(status_code=500, detail="Failed to write file") from e

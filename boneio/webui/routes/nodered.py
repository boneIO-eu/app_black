"""Node-RED management routes for BoneIO Web UI."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import tarfile
import time
from datetime import datetime
from pathlib import Path
from typing import Literal, TypedDict

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from boneio.core import containers
from boneio.webui.nodered_paths import BACKUP_DIR, COMPOSE_FILE_PATH, DATA_DIR

_LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix="/api/nodered", tags=["nodered"])

MAX_BACKUPS = 3

# Cache Docker Hub releases
_DOCKER_HUB_CACHE: dict[str, float | list[dict] | None] = {
    "data": None,
    "fetched_at": 0.0,
}
_DOCKER_HUB_TTL = 900.0  # 15 minutes

# Progress tracking for updates
class UpdateProgress(TypedDict):
    status: str
    progress: int
    step: str
    log: list[str]
    error: str | None

_update_status: UpdateProgress = {
    "status": "idle",
    "progress": 0,
    "step": "",
    "log": [],
    "error": None,
}


def _reset_update_status() -> None:
    """Reset update status to idle state."""
    global _update_status
    _update_status = {
        "status": "idle",
        "progress": 0,
        "step": "",
        "log": [],
        "error": None,
    }


def _update_progress(progress: int, step: str, log_msg: str | None = None) -> None:
    """Update progress status."""
    global _update_status
    _update_status["progress"] = progress
    _update_status["step"] = step
    if log_msg:
        _update_status["log"].append(log_msg)
        _LOGGER.info("Node-RED Update: %s", log_msg)


class NodeRedProblem(BaseModel):
    """Why Node-RED could not be started, or its container not be read."""
    #: What the panel has words of its own for; ``other`` has only ``message``.
    code: Literal["daemon", "compose", "other"]
    message: str


class NodeRedStatusResponse(BaseModel):
    """Status details for Node-RED container."""
    running: bool
    #: ``starting`` until the container's own health check passes, ``restarting``
    #: between two attempts of one that keeps ending, ``unknown`` with a ``problem``.
    state: Literal["running", "starting", "restarting", "stopped", "unknown"] = "stopped"
    problem: NodeRedProblem | None = None
    version: str
    data_dir_exists: bool
    compose_exists: bool


class BackupInfo(BaseModel):
    """Metadata about a single backup."""
    path: str
    filename: str
    timestamp: str
    size: int
    version: str
    sha256: str | None = None


class BackupListResponse(BaseModel):
    """List of all available backups."""
    backups: list[BackupInfo]


class UpdateCheckResponse(BaseModel):
    """Results of checking for Node-RED updates."""
    current_version: str
    latest_version: str
    update_available: bool


def _get_current_image_version() -> str:
    """
    Get current Node-RED version from docker-compose.yaml.
    
    Returns:
        String containing version tag (e.g., '4.1.2-22-minimal').
    """
    if not os.path.exists(COMPOSE_FILE_PATH):
        return "unknown"
    try:
        with open(COMPOSE_FILE_PATH, encoding="utf-8") as f:
            content = f.read()
        # Find image: nodered/node-red:TAG
        match = re.search(r"image:\s*nodered/node-red:([^\s]+)", content)
        if match:
            return match.group(1)
    except Exception as e:
        _LOGGER.error("Failed to parse docker-compose.yaml: %s", e)
    return "unknown"


#: An image reference's Node-RED tag, with or without a registry in front.
_IMAGE_TAG_RE = re.compile(r"(?:^|/)node-red:(?P<tag>[^\s@]+)")


def _get_installed_version() -> str:
    """The Node-RED version actually running, else the one the compose file names.

    The two differ when an update rewrote the compose file and then could not
    pull or start the new image: the old container keeps running, and the
    compose tag describes something that is not there. What the user sees in
    the editor is the running one, so that is the one to report and to
    compare against when looking for updates.

    Returns:
        A tag such as ``'4.1.2-22-minimal'``, or ``'unknown'``.
    """
    if _check_container_running():
        match = _IMAGE_TAG_RE.search(_STATUS_CACHE["image"])
        if match:
            return match.group("tag")
    return _get_current_image_version()


class _StatusCache(TypedDict):
    state: str
    problem: NodeRedProblem | None
    image: str
    checked_at: float


# Cache for container status (subprocess is expensive)
_STATUS_CACHE: _StatusCache = {"state": "stopped", "problem": None, "image": "", "checked_at": 0.0}
_STATUS_CACHE_TTL = 30.0
#: While Node-RED is on its way up or down, so the panel can follow it.
_UNSETTLED_CACHE_TTL = 3.0


def _problem(result: containers.Result) -> NodeRedProblem:
    """What a failed container operation says, with the causes the panel explains picked out."""
    message = containers.reason(result) or f"exit code {result.returncode}"
    if "docker daemon" in message.lower():
        return NodeRedProblem(code="daemon", message=message)
    if "not owned by root" in message:
        return NodeRedProblem(code="compose", message=message)
    return NodeRedProblem(code="other", message=message)


def _state_of(entry: dict | None) -> str:
    """The state in compose's entry for Node-RED; one with no entry is stopped."""
    state = entry.get("State") if entry else None
    if state == "running":
        return "starting" if entry.get("Health") == "starting" else "running"
    return "restarting" if state == "restarting" else "stopped"


def _check_container_running() -> bool:
    """Check whether the Node-RED container is up, keeping its state in the cache.

    Returns:
        True if it is up, also while Node-RED in it is still starting.
    """
    ttl = _STATUS_CACHE_TTL if _STATUS_CACHE["state"] == "running" else _UNSETTLED_CACHE_TTL
    if time.monotonic() - _STATUS_CACHE["checked_at"] >= ttl:
        # Seconds on an idle BeagleBone, and longer on a busy one.
        result = containers.status(timeout=25)
        entry = containers.service_entry(result, containers.NODERED_SERVICE)
        _STATUS_CACHE["state"] = _state_of(entry) if result.ok else "unknown"
        _STATUS_CACHE["problem"] = None if result.ok else _problem(result)
        _STATUS_CACHE["image"] = str((entry or {}).get("Image") or "")
        _STATUS_CACHE["checked_at"] = time.monotonic()
    return _STATUS_CACHE["state"] in ("running", "starting")


class NodeRedAvailableResponse(BaseModel):
    """Fast availability check response — no subprocess calls."""
    available: bool
    version: str


@router.get("/available", response_model=NodeRedAvailableResponse)
async def get_nodered_available() -> NodeRedAvailableResponse:
    """
    Fast availability check.
    
    Only checks if docker-compose.yaml exists and reads the version tag.
    No subprocess calls — instant response for menu visibility checks.
    """
    compose_exists = os.path.exists(COMPOSE_FILE_PATH)
    version = _get_current_image_version() if compose_exists else "unknown"
    return NodeRedAvailableResponse(available=compose_exists, version=version)


@router.get("/status", response_model=NodeRedStatusResponse)
async def get_nodered_status() -> NodeRedStatusResponse:
    """Get overall Node-RED status (uses cached container check).

    The container check is a privileged helper call of several seconds on a
    BeagleBone, so it runs off the event loop.
    """
    running = await asyncio.to_thread(_check_container_running)
    return NodeRedStatusResponse(
        running=running,
        state=_STATUS_CACHE["state"],
        problem=_STATUS_CACHE["problem"],
        version=await asyncio.to_thread(_get_installed_version),
        data_dir_exists=os.path.exists(DATA_DIR),
        compose_exists=os.path.exists(COMPOSE_FILE_PATH),
    )


@router.post("/start", status_code=204)
async def start_nodered() -> None:
    """Start Node-RED's container.

    Done once the container is up. Node-RED in it needs a minute or two more,
    and one that cannot run ends in that time: ``/status`` tells which.
    """
    if _update_status["status"] == "running":
        raise HTTPException(status_code=409, detail={"code": "updating", "message": "Node-RED is being updated."})
    # Longer than the helper gives Docker, so its own message is the one shown.
    result = await asyncio.to_thread(containers.start_nodered, 150)
    _STATUS_CACHE["checked_at"] = 0.0
    if not result.ok:
        problem = _problem(result)
        _LOGGER.error("Could not start Node-RED: %s", problem.message)
        raise HTTPException(status_code=502, detail=problem.model_dump())


#: What compose puts before each line of a container's log.
_LOG_PREFIX = re.compile(r"^(?:\x1b\[[0-9;]*[A-Za-z])*[\w.-]+-\d+ +\| ?", re.MULTILINE)


@router.get("/log")
async def get_nodered_log() -> dict[str, str]:
    """The end of Node-RED's log, where one that does not start says why."""
    result = await asyncio.to_thread(containers.logs, containers.NODERED_SERVICE, 80, 25)
    if not result.ok:
        raise HTTPException(status_code=502, detail=_problem(result).model_dump())
    return {"log": _LOG_PREFIX.sub("", result.stdout).strip()}


@router.get("/backup/list", response_model=BackupListResponse)
async def list_backups() -> BackupListResponse:
    """List available backups from disk."""
    if not os.path.exists(BACKUP_DIR):
        return BackupListResponse(backups=[])

    backups: list[BackupInfo] = []
    backup_path_obj = Path(BACKUP_DIR)
    
    for backup_file in sorted(backup_path_obj.glob("nodered_backup_*.tar.gz"), reverse=True):
        try:
            filename = backup_file.name
            # Parse timestamp and version from filename if possible
            # e.g., nodered_backup_v4.1.2-22-minimal_20260722_073000.tar.gz
            version = "unknown"
            timestamp = "unknown"
            
            # Use non-greedy match for version, then explicit date_time pattern
            match = re.match(r"nodered_backup_v(.+?)_(\d{8}_\d{6})\.tar\.gz", filename)
            if match:
                version = match.group(1)
                timestamp_str = match.group(2)
                # timestamp_str is always "YYYYMMDD_HHMMSS" (15 chars)
                date_part = timestamp_str[:8]
                time_part = timestamp_str[9:]
                timestamp = f"{date_part[:4]}-{date_part[4:6]}-{date_part[6:8]} {time_part[:2]}:{time_part[2:4]}:{time_part[4:6]}"
            else:
                timestamp = timestamp_str

            sha256 = _read_sha256_sidecar(backup_file)

            backups.append(
                BackupInfo(
                    path=str(backup_file),
                    filename=filename,
                    timestamp=timestamp,
                    size=backup_file.stat().st_size,
                    version=version,
                    sha256=sha256,
                )
            )
        except Exception as e:
            _LOGGER.warning("Error processing Node-RED backup %s: %s", backup_file, e)
            continue

    return BackupListResponse(backups=backups)


def _compute_file_sha256(file_path: str | Path) -> str:
    """
    Compute SHA256 hash of a file.

    Args:
        file_path: Path to the file.

    Returns:
        Hex-encoded SHA256 hash string.
    """
    sha256 = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            sha256.update(chunk)
    return sha256.hexdigest()


def _write_sha256_sidecar(archive_path: Path) -> str:
    """
    Compute SHA256 of an archive and write a .sha256 sidecar file.

    The sidecar uses the standard format: ``<hash>  <filename>``
    compatible with ``sha256sum -c``.

    Args:
        archive_path: Path to the tar.gz archive.

    Returns:
        The computed SHA256 hex string.
    """
    file_hash = _compute_file_sha256(archive_path)
    sidecar_path = archive_path.with_suffix(archive_path.suffix + ".sha256")
    sidecar_path.write_text(f"{file_hash}  {archive_path.name}\n", encoding="utf-8")
    _LOGGER.info("Wrote SHA256 sidecar: %s", sidecar_path.name)
    return file_hash


def _read_sha256_sidecar(archive_path: Path) -> str | None:
    """
    Read SHA256 hash from a sidecar file if it exists.

    Args:
        archive_path: Path to the tar.gz archive.

    Returns:
        The SHA256 hex string, or None if the sidecar doesn't exist.
    """
    sidecar_path = archive_path.with_suffix(archive_path.suffix + ".sha256")
    if not sidecar_path.exists():
        return None
    try:
        content = sidecar_path.read_text(encoding="utf-8").strip()
        # Format: "<hash>  <filename>" or just "<hash>"
        return content.split()[0] if content else None
    except Exception as e:
        _LOGGER.warning("Failed to read SHA256 sidecar %s: %s", sidecar_path, e)
        return None


def _write_backup() -> tuple[str, str]:
    """Archive the Node-RED data directory, keeping at most MAX_BACKUPS archives.

    Every backup goes through here, so the limit the panel shows holds whichever
    flow made the archive. node_modules is left out; a metadata file and a
    SHA256 sidecar go with it.

    Returns:
        The archive's file name and its SHA256.
    """
    os.makedirs(BACKUP_DIR, exist_ok=True)

    # Enforce max backup limit (remove oldest including sidecar)
    backup_path_obj = Path(BACKUP_DIR)
    # Newest first by file time: the name starts with the version, and
    # "v4.1.2" sorts above "v4.1.15".
    existing_backups = sorted(
        backup_path_obj.glob("nodered_backup_*.tar.gz"), key=lambda p: p.stat().st_mtime, reverse=True
    )
    if len(existing_backups) >= MAX_BACKUPS:
        to_remove = existing_backups[MAX_BACKUPS - 1:]
        for old_backup in to_remove:
            try:
                old_backup.unlink()
                # Also remove sidecar
                sidecar = old_backup.with_suffix(old_backup.suffix + ".sha256")
                if sidecar.exists():
                    sidecar.unlink()
                _LOGGER.info("Removed old Node-RED backup: %s", old_backup.name)
            except Exception as e:
                _LOGGER.warning("Failed to remove old backup %s: %s", old_backup, e)

    version = _get_current_image_version()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_filename = f"nodered_backup_v{version}_{timestamp}.tar.gz"
    backup_file_path = Path(BACKUP_DIR) / backup_filename

    with tarfile.open(str(backup_file_path), mode="w:gz") as tar:
        data_path_obj = Path(DATA_DIR)
        for file_path in data_path_obj.rglob("*"):
            # Exclude node_modules directory
            if "node_modules" in file_path.parts:
                continue
            if file_path.is_file():
                arcname = file_path.relative_to(data_path_obj)
                tar.add(str(file_path), arcname=str(arcname))

        # Add metadata file inside the same archive
        meta = {
            "version": version,
            "created_at": datetime.now().isoformat(),
        }
        meta_bytes = json.dumps(meta, indent=2).encode("utf-8")
        tarinfo = tarfile.TarInfo(name="_nodered_backup_meta.json")
        tarinfo.size = len(meta_bytes)
        tarinfo.mtime = int(datetime.now().timestamp())
        tar.addfile(tarinfo, io.BytesIO(meta_bytes))

    return backup_filename, _write_sha256_sidecar(backup_file_path)


@router.post("/backup/create")
async def create_backup() -> dict[str, str | int]:
    """Create a new backup of Node-RED data directory with SHA256 checksum."""
    if not os.path.exists(DATA_DIR):
        raise HTTPException(status_code=400, detail="Node-RED data directory does not exist")

    try:
        backup_filename, file_hash = _write_backup()
        _LOGGER.info("Created Node-RED backup: %s (sha256: %s)", backup_filename, file_hash)
        return {
            "status": "success",
            "message": "Backup created successfully",
            "filename": backup_filename,
            "sha256": file_hash,
        }
    except Exception as e:
        _LOGGER.error("Failed to create Node-RED backup: %s", e)
        raise HTTPException(status_code=500, detail=f"Failed to create backup: {e}") from e




@router.post("/backup/restore")
async def restore_backup(backup_path: str) -> dict[str, str]:
    """Restore a backup of Node-RED data directory."""
    backup_file = Path(backup_path)
    backup_dir_obj = Path(BACKUP_DIR)
    
    try:
        backup_file = backup_file.resolve()
        backup_dir_obj = backup_dir_obj.resolve()
        if not str(backup_file).startswith(str(backup_dir_obj)):
            raise HTTPException(status_code=400, detail="Invalid backup path")
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid backup path") from None

    if not backup_file.exists():
        raise HTTPException(status_code=404, detail="Backup file not found")

    try:
        import asyncio

        loop = asyncio.get_event_loop()

        def _container_verb(verb: str, timeout: int = 30) -> None:
            """Perform one container operation, raising on failure.

            Goes through boneio-containers when it is installed, so no argument
            from this process reaches Docker.
            """
            result = containers.run(verb, timeout=timeout)
            if not result.ok:
                stderr_text = result.stderr.strip()
                _LOGGER.error(
                    "container operation %s failed (rc=%d): %s",
                    verb, result.returncode, stderr_text,
                )
                raise RuntimeError(
                    f"container operation failed: {stderr_text or 'unknown error'}"
                )

        def _do_restore() -> None:
            """Perform the blocking restore steps in a thread."""
            # Step 1: Stop Node-RED container
            _LOGGER.info("Stopping Node-RED for restore...")
            _container_verb("stop-nodered", timeout=60)

            # Step 2: Clear current files in data directory except node_modules
            _LOGGER.info("Cleaning up current Node-RED files...")
            if os.path.exists(DATA_DIR):
                for item in os.listdir(DATA_DIR):
                    if item == "node_modules":
                        continue
                    item_path = os.path.join(DATA_DIR, item)
                    if os.path.isdir(item_path):
                        shutil.rmtree(item_path)
                    else:
                        os.remove(item_path)
            else:
                os.makedirs(DATA_DIR, exist_ok=True)

            # Step 3: Extract backup with safe filter
            _LOGGER.info("Extracting backup files from %s ...", backup_file.name)
            with tarfile.open(backup_file, mode="r:gz") as tar:
                # Filter out metadata and unsafe members
                safe_members = [
                    m for m in tar.getmembers()
                    if m.name != "_nodered_backup_meta.json"
                    and ".." not in m.name
                    and not m.name.startswith("/")
                ]
                tar.extractall(path=DATA_DIR, members=safe_members, filter="data")

            # Step 4: Start Node-RED container
            _LOGGER.info("Starting Node-RED container back up...")
            _container_verb("start-nodered", timeout=120)

            _LOGGER.info("Node-RED restore complete.")

        await loop.run_in_executor(None, _do_restore)

        return {"status": "success", "message": "Backup restored successfully"}
    except Exception as e:
        _LOGGER.error("Failed to restore Node-RED backup: %s", e, exc_info=True)
        # Try to restart container just in case it got stuck stopped
        try:
            containers.start_nodered(timeout=10)
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=f"Failed to restore: {e}") from e


@router.get("/backup/download")
async def download_backup(backup_path: str) -> StreamingResponse:
    """Download a backup file with SHA256 header."""
    backup_file = Path(backup_path)
    backup_dir_obj = Path(BACKUP_DIR)
    
    try:
        backup_file = backup_file.resolve()
        backup_dir_obj = backup_dir_obj.resolve()
        if not str(backup_file).startswith(str(backup_dir_obj)):
            raise HTTPException(status_code=400, detail="Invalid backup path")
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid backup path") from None

    if not backup_file.exists():
        raise HTTPException(status_code=404, detail="Backup file not found")

    sha256 = _read_sha256_sidecar(backup_file)

    def iterfile():
        with open(backup_file, mode="rb") as f:
            yield from f

    headers: dict[str, str] = {
        "Content-Disposition": f"attachment; filename={backup_file.name}",
    }
    if sha256:
        headers["X-SHA256"] = sha256
        # Expose custom header to browser JS
        headers["Access-Control-Expose-Headers"] = "X-SHA256"

    return StreamingResponse(
        iterfile(),
        media_type="application/gzip",
        headers=headers,
    )


@router.delete("/backup/delete")
async def delete_backup(backup_path: str) -> dict[str, str]:
    """Delete a backup file and its SHA256 sidecar."""
    backup_file = Path(backup_path)
    backup_dir_obj = Path(BACKUP_DIR)
    
    try:
        backup_file = backup_file.resolve()
        backup_dir_obj = backup_dir_obj.resolve()
        if not str(backup_file).startswith(str(backup_dir_obj)):
            raise HTTPException(status_code=400, detail="Invalid backup path")
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid backup path") from None

    if not backup_file.exists():
        raise HTTPException(status_code=404, detail="Backup file not found")

    try:
        backup_file.unlink()
        # Also remove sidecar
        sidecar = backup_file.with_suffix(backup_file.suffix + ".sha256")
        if sidecar.exists():
            sidecar.unlink()
        _LOGGER.info("Deleted Node-RED backup: %s", backup_file.name)
        return {"status": "success", "message": "Backup deleted successfully"}
    except Exception as e:
        _LOGGER.error("Failed to delete Node-RED backup: %s", e)
        raise HTTPException(status_code=500, detail=f"Failed to delete backup: {e}") from e


@router.post("/backup/upload_restore")
async def upload_restore(
    file: UploadFile = File(...),
    sha256: str = Form(""),
) -> dict[str, str]:
    """
    Restore Node-RED from an uploaded backup archive.

    Accepts a tar.gz upload with optional SHA256 verification.
    Creates a safety backup of the current state before restoring.

    Args:
        file: The tar.gz backup archive to restore from.
        sha256: Optional SHA256 hex digest to verify the upload integrity.

    Returns:
        Status dict with result message.
    """
    if not file.filename or not file.filename.endswith((".tar.gz", ".tgz")):
        raise HTTPException(
            status_code=400,
            detail="Invalid file type. Please upload a .tar.gz or .tgz file.",
        )

    contents = await file.read()

    # SHA256 verification (if provided)
    if sha256:
        computed = hashlib.sha256(contents).hexdigest()
        if computed.lower() != sha256.lower().strip():
            raise HTTPException(
                status_code=400,
                detail=f"SHA256 mismatch. Expected: {sha256.lower().strip()}, Got: {computed}",
            )
        _LOGGER.info("SHA256 verification passed for uploaded backup")

    # Validate the archive
    try:
        buffer = io.BytesIO(contents)
        with tarfile.open(fileobj=buffer, mode="r:gz") as tar:
            members = tar.getmembers()
            for member in members:
                if ".." in member.name or member.name.startswith("/"):
                    raise HTTPException(
                        status_code=400,
                        detail=f"Unsafe path in archive: {member.name}",
                    )
    except tarfile.TarError as e:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid tar.gz archive: {e}",
        ) from e

    loop = asyncio.get_event_loop()

    def _container_verb(verb: str, timeout: int = 30) -> None:
        """Perform one container operation, raising on failure."""
        result = containers.run(verb, timeout=timeout)
        if not result.ok:
            stderr_text = result.stderr.strip()
            _LOGGER.error(
                "container operation %s failed (rc=%d): %s",
                verb, result.returncode, stderr_text,
            )
            raise RuntimeError(
                f"container operation failed: {stderr_text or 'unknown error'}"
            )

    def _do_upload_restore() -> None:
        """Perform the blocking restore steps from uploaded file."""
        # Step 1: Create safety backup of current state
        if os.path.exists(DATA_DIR):
            _LOGGER.info("Creating safety backup before upload restore...")
            safety_filename, _ = _write_backup()
            _LOGGER.info("Safety backup created: %s", safety_filename)

        # Step 2: Stop Node-RED container
        _LOGGER.info("Stopping Node-RED for upload restore...")
        _container_verb("stop-nodered", timeout=60)

        # Step 3: Clear current files (keep node_modules)
        _LOGGER.info("Cleaning up current Node-RED files...")
        if os.path.exists(DATA_DIR):
            for item in os.listdir(DATA_DIR):
                if item == "node_modules":
                    continue
                item_path = os.path.join(DATA_DIR, item)
                if os.path.isdir(item_path):
                    shutil.rmtree(item_path)
                else:
                    os.remove(item_path)
        else:
            os.makedirs(DATA_DIR, exist_ok=True)

        # Step 4: Extract uploaded backup
        _LOGGER.info("Extracting uploaded backup...")
        upload_buffer = io.BytesIO(contents)
        with tarfile.open(fileobj=upload_buffer, mode="r:gz") as tar:
            safe_members = [
                m for m in tar.getmembers()
                if m.name != "_nodered_backup_meta.json"
                and ".." not in m.name
                and not m.name.startswith("/")
            ]
            tar.extractall(path=DATA_DIR, members=safe_members, filter="data")

        # Step 5: Start Node-RED container
        _LOGGER.info("Starting Node-RED container back up...")
        _container_verb("start-nodered", timeout=120)

        _LOGGER.info("Node-RED upload restore complete.")

    try:
        await loop.run_in_executor(None, _do_upload_restore)
        return {"status": "success", "message": "Backup restored successfully from uploaded file"}
    except Exception as e:
        _LOGGER.error("Failed to restore Node-RED from upload: %s", e, exc_info=True)
        # Try to restart container
        try:
            containers.start_nodered(timeout=10)
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=f"Failed to restore: {e}") from e


def _fetch_docker_hub_tags() -> list[dict]:
    """
    Fetch image tags for nodered/node-red from Docker Hub API.

    BLOCKING. Do not call from a coroutine — use
    :func:`_fetch_docker_hub_tags_async` instead.

    Returns:
        One dict per tag: ``name``, and ``platforms`` as
        ``[architecture, variant]`` pairs the tag has an image for.
    """
    cached = _DOCKER_HUB_CACHE["data"]
    fetched_at = _DOCKER_HUB_CACHE["fetched_at"]
    
    if cached is not None and isinstance(fetched_at, float) and (time.monotonic() - fetched_at) < _DOCKER_HUB_TTL:
        assert isinstance(cached, list)
        return cached

    try:
        import requests
        # We need tags from nodered/node-red
        url = "https://hub.docker.com/v2/repositories/nodered/node-red/tags/?page_size=100&ordering=last_updated"
        response = requests.get(url, timeout=10)
        if response.status_code == 200:
            data = response.json()
            results = data.get("results", [])
            tags = [
                {
                    "name": t["name"],
                    "platforms": [
                        [image.get("architecture"), image.get("variant")]
                        for image in t.get("images") or []
                    ],
                    "size_here": _size_here(t.get("images") or []),
                }
                for t in results
            ]
            
            _DOCKER_HUB_CACHE["data"] = tags
            _DOCKER_HUB_CACHE["fetched_at"] = time.monotonic()
            return tags
    except Exception as e:
        _LOGGER.error("Failed to fetch tags from Docker Hub: %s", e)
        
    # Return previous cached if request fails, or empty list
    if _DOCKER_HUB_CACHE["data"] is not None:
        assert isinstance(_DOCKER_HUB_CACHE["data"], list)
        return _DOCKER_HUB_CACHE["data"]
    return []


async def _fetch_docker_hub_tags_async() -> list[dict]:
    """Fetch Docker Hub tags without stalling the event loop.

    Same defect as the GitHub releases fetch: a blocking ``requests.get()``
    reached from a coroutine freezes MQTT, GPIO handling and the web server for
    the length of the round trip. Here it fires whenever someone opens the
    Node-RED page in the WebUI, and Docker Hub is slower and more rate-limited
    than the GitHub API.

    A fresh cache entry is returned inline; only a real request is offloaded.

    Returns:
        List of dicts representing tags.
    """
    cached = _DOCKER_HUB_CACHE["data"]
    fetched_at = _DOCKER_HUB_CACHE["fetched_at"]
    if cached is not None and isinstance(fetched_at, float) and (time.monotonic() - fetched_at) < _DOCKER_HUB_TTL:
        assert isinstance(cached, list)
        return cached

    return await asyncio.to_thread(_fetch_docker_hub_tags)


#: Docker's name for this machine's platform, as (architecture, variant).
#: A variant of None matches any variant.
_DOCKER_PLATFORMS: dict[str, tuple[str, str | None]] = {
    "armv7l": ("arm", "v7"),
    "aarch64": ("arm64", None),
    "arm64": ("arm64", None),
    "x86_64": ("amd64", None),
    "amd64": ("amd64", None),
}

#: A versioned Node-RED tag: ``4.1.2``, ``4.1.2-22``, ``4.1.2-22-minimal``.
#: The number after the version is the Node.js major, not a build.
_VERSION_TAG_RE = re.compile(
    r"^(?P<version>\d+\.\d+\.\d+)(?:-(?P<node>\d+))?(?P<minimal>-minimal)?$"
)


def _runs_here(tag: dict) -> bool:
    """Whether Docker Hub has an image of *tag* for this machine.

    Node-RED 5 stopped publishing arm/v7 images, which is what a BeagleBone
    is. Offering such a tag sends the update into a pull that cannot succeed.
    """
    wanted = _DOCKER_PLATFORMS.get(platform.machine().lower())
    if wanted is None:
        return True
    architecture, variant = wanted
    return any(
        image_arch == architecture and (variant is None or image_variant == variant)
        for image_arch, image_variant in tag.get("platforms") or []
    )


def _size_here(images: list[dict]) -> int | None:
    """Compressed size in bytes of the image Docker would pull on this machine."""
    wanted = _DOCKER_PLATFORMS.get(platform.machine().lower())
    if wanted is None:
        return None
    architecture, variant = wanted
    for image in images:
        if image.get("architecture") == architecture and (
            variant is None or image.get("variant") == variant
        ):
            return image.get("size")
    return None


#: Docker keeps its images on ``/``. Unpacked they take roughly three times the
#: compressed size, and the old image stays until the new one is in place.
_PULL_MIN_FREE_MB = 500
_PULL_MARGIN_MB = 100


def _space_needed_mb(compressed_bytes: int | None) -> int:
    """Free space on ``/`` a pull of an image this size must find first."""
    if not compressed_bytes:
        return _PULL_MIN_FREE_MB
    return max(_PULL_MIN_FREE_MB, 4 * compressed_bytes // (1024 * 1024) + _PULL_MARGIN_MB)


@router.get("/update/check", response_model=UpdateCheckResponse)
async def check_update() -> UpdateCheckResponse:
    """Check if Node-RED update is available.

    Only a tag of the same flavour qualifies: the same Node.js major and the
    same minimal-or-not, so an update never swaps the runtime under the flows,
    and only one with an image for this machine.
    """
    current_version = await asyncio.to_thread(_get_installed_version)
    no_update = UpdateCheckResponse(
        current_version=current_version,
        latest_version=current_version,
        update_available=False,
    )
    current = _VERSION_TAG_RE.match(current_version)
    if current is None:
        return no_update

    tags = await _fetch_docker_hub_tags_async()

    def version_of(match: re.Match[str]) -> tuple[int, ...]:
        return tuple(int(part) for part in match.group("version").split("."))

    best_tag = current_version
    best_version = version_of(current)
    for tag in tags:
        candidate = _VERSION_TAG_RE.match(tag["name"])
        if candidate is None:
            continue
        if candidate.group("node", "minimal") != current.group("node", "minimal"):
            continue
        if version_of(candidate) <= best_version or not _runs_here(tag):
            continue
        best_tag = tag["name"]
        best_version = version_of(candidate)

    return UpdateCheckResponse(
        current_version=current_version,
        latest_version=best_tag,
        update_available=(best_tag != current_version),
    )


@router.get("/update/status")
async def get_update_status() -> UpdateProgress:
    """Get Node-RED update status."""
    return _update_status


async def _restore_image_tag(
    loop: asyncio.AbstractEventLoop, tag: str, restart: bool
) -> None:
    """Put the compose file back on *tag* after a failed update.

    Args:
        loop: The running loop, for the blocking helper calls.
        tag: The tag the compose file named before the update.
        restart: Whether the container was being recreated when the update
            failed, in which case the old one may be gone and is brought back.
    """
    if tag == "unknown":
        _update_status["log"].append(
            "Warning: the previous image tag is unknown; the compose file was not restored."
        )
        return
    result = await loop.run_in_executor(None, containers.set_nodered_image, tag)
    if not result.ok:
        _LOGGER.error("Could not restore the Node-RED image tag %s: %s", tag, result.stderr)
        _update_status["log"].append(
            f"Error: could not restore the image tag {tag}: {result.stderr.strip()}"
        )
        return
    _update_status["log"].append(f"Image tag restored to {tag}.")
    if restart:
        up_result = await loop.run_in_executor(None, containers.start_nodered)
        if not up_result.ok:
            _update_status["log"].append(
                f"Error: Node-RED {tag} did not start again: {up_result.stderr.strip()}"
            )


@router.post("/update/perform")
async def perform_update(background_tasks: BackgroundTasks, target_version: str | None = None) -> dict[str, str]:
    """Perform Node-RED update in background."""
    global _update_status
    
    if _update_status["status"] == "running":
        return {"status": "error", "message": "Update already in progress"}

    if not os.path.exists(COMPOSE_FILE_PATH):
        raise HTTPException(status_code=400, detail="docker-compose.yaml not found")

    _reset_update_status()
    _update_status["status"] = "running"

    async def run_update_task():
        try:
            # 1. Check for update to find target version if not provided
            nonlocal target_version
            if not target_version:
                _update_progress(10, "Checking available updates...", "Checking Docker Hub for latest tags")
                res = await check_update()
                if not res.update_available:
                    _update_status["status"] = "success"
                    _update_progress(100, "Already up to date", f"Current version {res.current_version} is latest.")
                    return
                target_version = res.latest_version

            # 2. Room for the image: a pull that fills / takes the whole
            # controller down, not only Node-RED.
            tags = await _fetch_docker_hub_tags_async()
            size = next((t.get("size_here") for t in tags if t["name"] == target_version), None)
            needed_mb = _space_needed_mb(size)
            free_mb = shutil.disk_usage("/").free // (1024 * 1024)
            if free_mb < needed_mb:
                raise Exception(
                    f"not enough disk space for Node-RED {target_version}: "
                    f"needs {needed_mb} MB free, {free_mb} MB available"
                )

            # 3. Automatic Backup
            _update_progress(20, "Creating automatic backup before update...", "Backing up flows")
            try:
                await create_backup()
                _update_status["log"].append("Automatic backup created successfully.")
            except Exception as e:
                # We can proceed even if backup fails, but warn the log
                _update_status["log"].append(f"Warning: Automatic backup failed: {e}. Proceeding with update.")

            # 4. Modify docker-compose.yaml image tag
            _update_progress(40, f"Updating docker-compose.yaml to version {target_version}...", f"Setting tag to {target_version}")
            
            # The compose file is not written here any more. It is what
            # `docker compose up` executes, so writing it was equivalent to
            # being able to run a container as root with the host filesystem
            # mounted — the same hole as the docker group, reached through the
            # update flow. The helper changes the one tag, after validating it.
            loop = asyncio.get_event_loop()
            previous_tag = _get_current_image_version()
            set_result = await loop.run_in_executor(
                None, containers.set_nodered_image, target_version
            )
            if not set_result.ok:
                raise Exception(
                    f"could not set the Node-RED image tag: "
                    f"{set_result.stderr.strip() or 'unknown error'}"
                )

            recreating = False
            try:
                # 5. Pull new image
                _update_progress(60, "Pulling new Node-RED Docker image...", "docker compose pull")
                pull_result = await loop.run_in_executor(None, containers.pull_nodered)
                if not pull_result.ok:
                    raise Exception(
                        f"docker compose pull failed: {pull_result.stderr.strip()}"
                    )

                # 6. Restart Node-RED container
                _update_progress(80, "Restarting Node-RED container...", "docker compose up -d")
                recreating = True
                up_result = await loop.run_in_executor(None, containers.start_nodered)
                if not up_result.ok:
                    raise Exception(
                        f"docker compose up failed: {up_result.stderr.strip()}"
                    )
            except Exception:
                # The compose file must not be left naming an image that is
                # not there: the next `up` (a reboot, a restore) would try to
                # pull it again and Node-RED would not come back.
                await _restore_image_tag(loop, previous_tag, restart=recreating)
                raise
            finally:
                _STATUS_CACHE["checked_at"] = 0.0

            # 7. Verify and complete
            _update_status["status"] = "success"
            _update_progress(100, "Update complete!", f"Node-RED updated successfully to {target_version}.")
            
        except Exception as e:
            _LOGGER.error("Node-RED update error: %s", e)
            _update_status["status"] = "error"
            _update_status["error"] = str(e)
            _update_status["log"].append(f"Error: {e}")

    background_tasks.add_task(run_update_task)
    return {"status": "started", "message": "Update process started"}

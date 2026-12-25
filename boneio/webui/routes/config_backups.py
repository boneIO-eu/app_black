"""Configuration backups routes for BoneIO Web UI."""

from __future__ import annotations

import asyncio
import io
import logging
import tarfile
import time
from datetime import datetime
from pathlib import Path

from fastapi import Body, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse

from boneio.core.atomic_file import write_atomically
from boneio.core.config.broker_password import current_broker_password, keep_after_restore
from boneio.core.config.hardware_fit import compare_hardware, current_hardware, fit_restored_config
from boneio.core.config.yaml_util import (
    load_config_from_file,
    load_yaml_file,
    update_config_section,
)
from boneio.core.manager import Manager
from boneio.version import __version__
from boneio.webui.routes.config_core import (
    _get_app_state,
    invalidate_config_cache,
    router,
    tell_stored,
)

_LOGGER = logging.getLogger(__name__)

MAX_BACKUPS = 10
#: Backups taken before an API key's change are kept apart, under their own
#: limit: an agent at work for hours must not push out the backups a person
#: made, the one from before an update to 1.7 among them.
MAX_KEY_BACKUPS = 5
_KEY_PREFIX = "config_backup_key_"


def _add_backup_metadata_to_tar(tar: tarfile.TarFile, config_helper):
    import json
    import socket

    meta = {
        "effective_serial": config_helper.serial_number,
        "real_serial": config_helper.real_serial,
        "hostname": socket.gethostname(),
        "created_at": datetime.now().isoformat(),
        "version": __version__,
    }
    meta_bytes = json.dumps(meta, indent=2).encode("utf-8")

    tarinfo = tarfile.TarInfo(name="_boneio_meta.json")
    tarinfo.size = len(meta_bytes)
    tarinfo.mtime = int(datetime.now().timestamp())

    tar.addfile(tarinfo, io.BytesIO(meta_bytes))


def _apply_serial_override_from_tar(fileobj, config_file):
    import json
    try:
        fileobj.seek(0)
    except Exception:
        pass
    effective_serial = None
    try:
        with tarfile.open(fileobj=fileobj, mode="r:gz") as tar:
            try:
                meta_member = tar.getmember("_boneio_meta.json")
                meta_file = tar.extractfile(meta_member)
                if meta_file:
                    meta = json.loads(meta_file.read().decode("utf-8"))
                    effective_serial = meta.get("effective_serial")
            except KeyError:
                pass
    except Exception as e:
        _LOGGER.warning("Could not read backup metadata for override: %s", e)

    if not effective_serial:
        _LOGGER.info("No effective_serial found in backup metadata, skipping override")
        return

    try:
        config_content = load_yaml_file(config_file)
        boneio_data = config_content.get("boneio", {})
        if not isinstance(boneio_data, dict):
            boneio_data = {}

        boneio_data["serial_override"] = effective_serial
        update_config_section(config_file, "boneio", boneio_data)
        _LOGGER.info("Successfully applied serial_override: %s", effective_serial)
    except Exception as e:
        _LOGGER.error("Failed to write serial_override to config: %s", e)


@router.get("/config/download")
async def download_config():
    """Download current configuration as a tar.gz archive."""
    config_file = _get_app_state().yaml_config_file
    config_dir = Path(config_file).parent

    buffer = io.BytesIO()

    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for pattern in ["*.yaml", "*.yml"]:
            for yaml_file in config_dir.glob(pattern):
                if yaml_file.is_file():
                    arcname = yaml_file.name
                    tar.add(str(yaml_file), arcname=arcname)
                    _LOGGER.debug(f"Added {arcname} to config archive")

        for subdir in config_dir.iterdir():
            if subdir.is_dir() and not subdir.name.startswith("."):
                for pattern in ["*.yaml", "*.yml"]:
                    for yaml_file in subdir.glob(pattern):
                        if yaml_file.is_file():
                            arcname = f"{subdir.name}/{yaml_file.name}"
                            tar.add(str(yaml_file), arcname=arcname)
                            _LOGGER.debug(f"Added {arcname} to config archive")

        manager: Manager = _get_app_state().manager
        _add_backup_metadata_to_tar(tar, manager.config_helper)

    buffer.seek(0)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    manager: Manager = _get_app_state().manager
    device_name = manager.config_helper.serial_number
    filename = f"{device_name}_config_{timestamp}.tar.gz"

    _LOGGER.info(f"Downloading config archive: {filename}")

    return StreamingResponse(
        buffer, media_type="application/gzip", headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


@router.post("/config/restore")
async def restore_config(
    file: UploadFile = File(...),
    override_serial: bool = Form(False),
    keep_hardware: bool = Form(True),
):
    """Restore configuration from a tar.gz archive.

    ``keep_hardware`` keeps this controller's revision, sensors and ADC pins
    when the backup comes from another revision (see hardware_fit).
    """
    config_file = _get_app_state().yaml_config_file
    config_dir = Path(config_file).parent
    hardware = current_hardware(config_file)
    broker_password = current_broker_password(str(config_dir))
    restored_files: list[str] = []

    try:
        if not file.filename or not file.filename.endswith((".tar.gz", ".tgz")):
            return {"status": "error", "message": "Invalid file type. Please upload a .tar.gz or .tgz file."}

        contents = await file.read()
        buffer = io.BytesIO(contents)

        # Create backup with version in filename
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_dir = config_dir / "backups"
        backup_dir.mkdir(exist_ok=True)
        backup_path = backup_dir / f"config_backup_v{__version__}_{timestamp}.tar.gz"

        with tarfile.open(backup_path, mode="w:gz") as tar:
            for pattern in ["*.yaml", "*.yml"]:
                for yaml_file in config_dir.glob(pattern):
                    if yaml_file.is_file():
                        tar.add(str(yaml_file), arcname=yaml_file.name)

            for subdir in config_dir.iterdir():
                if subdir.is_dir() and not subdir.name.startswith(".") and subdir.name != "backups":
                    for pattern in ["*.yaml", "*.yml"]:
                        for yaml_file in subdir.glob(pattern):
                            if yaml_file.is_file():
                                tar.add(str(yaml_file), arcname=f"{subdir.name}/{yaml_file.name}")

            _add_backup_metadata_to_tar(tar, _get_app_state().manager.config_helper)

        _LOGGER.info(f"Created backup before restore: {backup_path}")

        # Extract and restore
        with tarfile.open(fileobj=buffer, mode="r:gz") as tar:
            members = tar.getmembers()
            for member in members:
                if ".." in member.name or member.name.startswith("/"):
                    return {"status": "error", "message": f"Invalid file path in archive: {member.name}"}

                if not (member.name.endswith(".yaml") or member.name.endswith(".yml")):
                    _LOGGER.warning(f"Skipping non-YAML file: {member.name}")
                    continue

            for member in members:
                if member.name.endswith(".yaml") or member.name.endswith(".yml"):
                    target_path = config_dir / member.name
                    target_path.parent.mkdir(parents=True, exist_ok=True)

                    source = tar.extractfile(member)
                    if source is None:
                        _LOGGER.warning(f"Could not extract {member.name}")
                        continue

                    with source:
                        write_atomically(target_path, source.read())

                    restored_files.append(member.name)
                    _LOGGER.info(f"Restored: {member.name}")

        keep_after_restore(str(config_dir), broker_password)
        hardware_kept, adc_range_changed = (
            fit_restored_config(config_dir, hardware["version"]) if keep_hardware else ([], False)
        )

        if override_serial:
            _apply_serial_override_from_tar(io.BytesIO(contents), config_file)

        invalidate_config_cache()

        # Validate
        try:
            load_config_from_file(config_file=_get_app_state().yaml_config_file)
            validation_status = "success"
            validation_message = "Configuration is valid"
        except Exception as e:
            validation_status = "warning"
            validation_message = f"Configuration restored but validation failed: {getattr(e, 'reason', e)}"
            _LOGGER.warning("Restored config validation failed: %s", getattr(e, "reason", e))

        return {
            "status": "success",
            "message": f"Restored {len(restored_files)} files from backup",
            "restored_files": restored_files,
            "backup_path": str(backup_path),
            "hardware_kept": hardware_kept,
            "adc_range_changed": adc_range_changed,
            "validation_status": validation_status,
            "validation_message": validation_message,
            "restart_required": True,
        }

    except tarfile.TarError as e:
        _LOGGER.error(f"Failed to extract archive: {e}")
        return {"status": "error", "message": f"Failed to extract archive: {str(e)}"}
    except Exception as e:
        _LOGGER.error(f"Failed to restore config: {e}")
        return {"status": "error", "message": f"Failed to restore configuration: {str(e)}"}
    finally:
        # Also after a restore that failed halfway. Not before the validation:
        # it holds the event loop, and the panels would wait for their answer.
        if restored_files:
            await tell_stored(["all"])


@router.get("/config/backups")
async def list_config_backups():
    """List available configuration backups from disk."""
    config_file = _get_app_state().yaml_config_file
    config_dir = Path(config_file).parent
    backup_dir = config_dir / "backups"

    if not backup_dir.exists():
        return {"backups": []}

    backups = []
    for backup_file in backup_dir.glob("config_backup_*.tar.gz"):
        try:
            before_key = backup_file.name.startswith(_KEY_PREFIX)
            prefix = _KEY_PREFIX if before_key else "config_backup_"
            filename_parts = backup_file.name.removeprefix(prefix).removesuffix(".tar.gz")

            version = None
            timestamp_str = filename_parts
            if filename_parts.startswith("v"):
                parts = filename_parts.split("_", 1)
                if len(parts) == 2:
                    version = parts[0][1:]
                    timestamp_str = parts[1]

            formatted_timestamp = timestamp_str
            if len(timestamp_str) == 15 and timestamp_str[8] == "_":
                date_part = timestamp_str[:8]
                time_part = timestamp_str[9:]
                formatted_timestamp = f"{date_part[:4]}-{date_part[4:6]}-{date_part[6:8]} {time_part[:2]}:{time_part[2:4]}:{time_part[4:6]}"

            file_count = 0
            try:
                with tarfile.open(backup_file, "r:gz") as tar:
                    file_count = len(tar.getmembers())
            except Exception:
                pass

            backups.append(
                {
                    "path": str(backup_file),
                    "filename": backup_file.name,
                    "version": version or "unknown",
                    "timestamp": formatted_timestamp,
                    "timestamp_raw": timestamp_str,
                    "size": backup_file.stat().st_size,
                    "file_count": file_count,
                    "before_key": before_key,
                }
            )
        except Exception as e:
            _LOGGER.warning(f"Error processing backup {backup_file}: {e}")
            continue

    backups.sort(key=lambda b: b["timestamp_raw"], reverse=True)
    return {"backups": backups}


@router.post("/config/restore_backup")
async def restore_config_backup(
    backup_path: str = Body(..., embed=True),
    override_serial: bool = Body(False, embed=True),
    keep_hardware: bool = Body(True, embed=True),
):
    """Restore configuration from a backup file on disk (``keep_hardware`` as in restore_config)."""
    config_file = _get_app_state().yaml_config_file
    config_dir = Path(config_file).parent
    hardware = current_hardware(config_file)
    broker_password = current_broker_password(str(config_dir))
    backup_file = Path(backup_path)

    backup_dir = config_dir / "backups"
    try:
        backup_file = backup_file.resolve()
        backup_dir = backup_dir.resolve()
        if not str(backup_file).startswith(str(backup_dir)):
            return {"status": "error", "message": "Invalid backup path"}
    except Exception:
        return {"status": "error", "message": "Invalid backup path"}

    if not backup_file.exists():
        return {"status": "error", "message": "Backup file not found"}

    restored_files: list[str] = []
    try:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        new_backup_path = backup_dir / f"config_backup_v{__version__}_{timestamp}.tar.gz"

        with tarfile.open(new_backup_path, mode="w:gz") as tar:
            for pattern in ["*.yaml", "*.yml"]:
                for yaml_file in config_dir.glob(pattern):
                    if yaml_file.is_file():
                        tar.add(str(yaml_file), arcname=yaml_file.name)

            for subdir in config_dir.iterdir():
                if subdir.is_dir() and not subdir.name.startswith(".") and subdir.name != "backups":
                    for pattern in ["*.yaml", "*.yml"]:
                        for yaml_file in subdir.glob(pattern):
                            if yaml_file.is_file():
                                tar.add(str(yaml_file), arcname=f"{subdir.name}/{yaml_file.name}")

            _add_backup_metadata_to_tar(tar, _get_app_state().manager.config_helper)

        _LOGGER.info(f"Created backup before restore: {new_backup_path}")

        with tarfile.open(backup_file, mode="r:gz") as tar:
            members = tar.getmembers()
            for member in members:
                if ".." in member.name or member.name.startswith("/"):
                    continue

                if member.name.endswith((".yaml", ".yml")):
                    target_path = config_dir / member.name
                    target_path.parent.mkdir(parents=True, exist_ok=True)

                    source = tar.extractfile(member)
                    if source is None:
                        continue

                    with source:
                        write_atomically(target_path, source.read())

                    restored_files.append(member.name)
                    _LOGGER.info(f"Restored: {member.name}")

        keep_after_restore(str(config_dir), broker_password)
        hardware_kept, adc_range_changed = (
            fit_restored_config(config_dir, hardware["version"]) if keep_hardware else ([], False)
        )

        if override_serial:
            with open(backup_file, "rb") as f:
                _apply_serial_override_from_tar(f, config_file)

        invalidate_config_cache()

        try:
            load_config_from_file(config_file=_get_app_state().yaml_config_file)
            validation_status = "success"
            validation_message = "Configuration is valid"
        except Exception as e:
            validation_status = "warning"
            validation_message = f"Configuration restored but validation failed: {getattr(e, 'reason', e)}"
            _LOGGER.warning("Restored config validation failed: %s", getattr(e, "reason", e))

        return {
            "status": "success",
            "message": f"Restored {len(restored_files)} files from backup",
            "restored_files": restored_files,
            "backup_created": str(new_backup_path),
            "hardware_kept": hardware_kept,
            "adc_range_changed": adc_range_changed,
            "validation_status": validation_status,
            "validation_message": validation_message,
            "restart_required": True,
        }

    except tarfile.TarError as e:
        _LOGGER.error(f"Failed to extract backup: {e}")
        return {"status": "error", "message": f"Failed to extract backup: {str(e)}"}
    except Exception as e:
        _LOGGER.error(f"Failed to restore backup: {e}")
        return {"status": "error", "message": f"Failed to restore backup: {str(e)}"}
    finally:
        # As in restore_config.
        if restored_files:
            await tell_stored(["all"])


@router.post("/config/create_backup")
async def create_config_backup():
    """Create a configuration backup on disk with version in filename."""
    # Off the event loop: packing every YAML file takes a while on a BeagleBone.
    return await asyncio.to_thread(_create_backup)


#: An agent saving section after section would otherwise push every backup a
#: person made out of the ten kept: one restore point per quarter hour is one
#: per agent session, taken before its first change.
_RESTORE_POINT_EVERY_S = 900
_last_restore_point = float("-inf")


async def restore_point(reason: str) -> bool:
    """Back up the configuration before a change nobody made in the panel.

    Returns:
        False if a backup was due and could not be made.
    """
    global _last_restore_point
    if time.monotonic() - _last_restore_point < _RESTORE_POINT_EVERY_S:
        return True
    result = await asyncio.to_thread(_create_backup, before_key=True)
    if result.get("status") != "success":
        return False
    _last_restore_point = time.monotonic()
    _LOGGER.info("Restore point %s %s", result.get("filename"), reason)
    return True


def _create_backup(before_key: bool = False) -> dict:
    config_file = _get_app_state().yaml_config_file
    config_dir = Path(config_file).parent

    try:
        backup_dir = config_dir / "backups"
        backup_dir.mkdir(exist_ok=True)

        limit = MAX_KEY_BACKUPS if before_key else MAX_BACKUPS
        # Only backups of the same kind count, newest first by time: by name a
        # 1.6.9 backup would sort after a 1.6.10 one.
        all_backups = sorted(
            (p for p in backup_dir.glob("config_backup_*.tar.gz") if p.name.startswith(_KEY_PREFIX) == before_key),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        _LOGGER.debug(f"Found {len(all_backups)} existing backups, max allowed: {limit}")

        if len(all_backups) >= limit:
            backups_to_remove = all_backups[limit - 1 :]
            _LOGGER.info(f"Removing {len(backups_to_remove)} old backups to maintain limit of {limit}")
            for old_backup in backups_to_remove:
                try:
                    old_backup.unlink()
                    _LOGGER.info(f"Removed old backup: {old_backup.name}")
                except Exception as e:
                    _LOGGER.warning(f"Failed to remove old backup {old_backup.name}: {e}")

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        prefix = _KEY_PREFIX if before_key else "config_backup_"
        backup_path = backup_dir / f"{prefix}v{__version__}_{timestamp}.tar.gz"

        with tarfile.open(backup_path, mode="w:gz") as tar:
            for pattern in ["*.yaml", "*.yml"]:
                for yaml_file in config_dir.glob(pattern):
                    if yaml_file.is_file():
                        tar.add(str(yaml_file), arcname=yaml_file.name)

            for subdir in config_dir.iterdir():
                if subdir.is_dir() and not subdir.name.startswith(".") and subdir.name != "backups":
                    for pattern in ["*.yaml", "*.yml"]:
                        for yaml_file in subdir.glob(pattern):
                            if yaml_file.is_file():
                                tar.add(str(yaml_file), arcname=f"{subdir.name}/{yaml_file.name}")

            _add_backup_metadata_to_tar(tar, _get_app_state().manager.config_helper)

        _LOGGER.info(f"Created config backup: {backup_path}")

        final_count = len(list(backup_dir.glob("config_backup_*.tar.gz")))
        _LOGGER.debug(f"Total backups after creation: {final_count}")

        file_count = 0
        with tarfile.open(backup_path, "r:gz") as tar:
            file_count = len(tar.getmembers())

        return {
            "status": "success",
            "message": f"Backup created with {file_count} files",
            "backup_path": str(backup_path),
            "filename": backup_path.name,
            "version": __version__,
            "file_count": file_count,
        }

    except Exception as e:
        _LOGGER.error(f"Failed to create backup: {e}")
        return {"status": "error", "message": f"Failed to create backup: {str(e)}"}


@router.get("/config/download_backup")
async def download_config_backup(backup_path: str):
    """Download a specific configuration backup from disk."""
    config_file = _get_app_state().yaml_config_file
    config_dir = Path(config_file).parent
    backup_file = Path(backup_path)

    backup_dir = config_dir / "backups"
    try:
        backup_file = backup_file.resolve()
        backup_dir = backup_dir.resolve()
        if not str(backup_file).startswith(str(backup_dir)):
            raise HTTPException(status_code=403, detail="Invalid backup path")
    except Exception as e:
        raise HTTPException(status_code=403, detail="Invalid backup path") from e

    if not backup_file.exists():
        raise HTTPException(status_code=404, detail="Backup file not found")

    _LOGGER.info(f"Downloading backup: {backup_file.name}")

    return StreamingResponse(
        open(backup_file, "rb"),
        media_type="application/gzip",
        headers={"Content-Disposition": f"attachment; filename={backup_file.name}"},
    )


@router.delete("/config/delete_backup")
async def delete_config_backup(backup_path: str = Body(..., embed=True)):
    """Delete a specific configuration backup from disk."""
    config_file = _get_app_state().yaml_config_file
    config_dir = Path(config_file).parent
    backup_file = Path(backup_path)

    backup_dir = config_dir / "backups"
    try:
        backup_file = backup_file.resolve()
        backup_dir = backup_dir.resolve()
        if not str(backup_file).startswith(str(backup_dir)):
            return {"status": "error", "message": "Invalid backup path"}
    except Exception:
        return {"status": "error", "message": "Invalid backup path"}

    if not backup_file.exists():
        return {"status": "error", "message": "Backup file not found"}

    try:
        backup_file.unlink()
        _LOGGER.info(f"Deleted backup: {backup_file.name}")

        return {"status": "success", "message": f"Backup {backup_file.name} deleted successfully"}
    except Exception as e:
        _LOGGER.error(f"Failed to delete backup: {e}")
        return {"status": "error", "message": f"Failed to delete backup: {str(e)}"}


@router.post("/config/inspect_backup_file")
async def inspect_backup_file(file: UploadFile = File(...)):
    """Inspect uploaded backup file to extract metadata."""
    try:
        contents = await file.read()
        fileobj = io.BytesIO(contents)
        config_helper = _get_app_state().manager.config_helper
        return _inspect_tar_fileobj(fileobj, config_helper, _get_app_state().yaml_config_file)
    except Exception as e:
        _LOGGER.error("Failed to inspect backup file: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/config/inspect_backup_path")
async def inspect_backup_path(backup_path: str = Body(..., embed=True)):
    """Inspect backup file on disk to extract metadata."""
    try:
        config_file = _get_app_state().yaml_config_file
        config_dir = Path(config_file).parent
        backup_file = Path(backup_path)

        backup_dir = config_dir / "backups"
        backup_file = backup_file.resolve()
        backup_dir = backup_dir.resolve()
        if not str(backup_file).startswith(str(backup_dir)):
            raise HTTPException(status_code=400, detail="Invalid backup path")

        if not backup_file.exists():
            raise HTTPException(status_code=404, detail="Backup file not found")

        config_helper = _get_app_state().manager.config_helper
        with open(backup_file, "rb") as f:
            return _inspect_tar_fileobj(f, config_helper, config_file)
    except HTTPException:
        raise
    except Exception as e:
        _LOGGER.error("Failed to inspect backup path: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


def _inspect_tar_fileobj(fileobj, config_helper, config_file):
    import json
    meta = None
    backup_config = ""
    try:
        try:
            fileobj.seek(0)
        except Exception:
            pass
        with tarfile.open(fileobj=fileobj, mode="r:gz") as tar:
            try:
                meta_member = tar.getmember("_boneio_meta.json")
                meta_file = tar.extractfile(meta_member)
                if meta_file:
                    meta = json.loads(meta_file.read().decode("utf-8"))
            except KeyError:
                pass
            try:
                config_member = tar.extractfile("config.yaml")
                if config_member:
                    backup_config = config_member.read().decode("utf-8", errors="replace")
            except KeyError:
                pass
    except Exception as e:
        _LOGGER.warning("Failed to extract backup metadata: %s", e)

    current_serial = config_helper.serial_number
    mismatch = False
    if meta and "effective_serial" in meta:
        mismatch = meta["effective_serial"] != current_serial

    return {
        "backup_meta": meta,
        "current_serial": current_serial,
        "serial_mismatch": mismatch,
        "hardware": compare_hardware(backup_config, Path(config_file).read_text(encoding="utf-8")),
    }

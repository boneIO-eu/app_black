"""Cover control routes for BoneIO Web UI."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException

from boneio.components.cover.venetian import VenetianCover
from boneio.core.cause import caused
from boneio.core.manager import Manager
from boneio.models.actions import CoverAction, CoverPosition, CoverTilt

if TYPE_CHECKING:
    from boneio.components.cover.group import CoverGroup
    from boneio.components.cover.time_based import TimeBasedCover

_LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix="/api/covers", tags=["covers"])


def get_manager():
    """Get manager instance - will be overridden by app initialization."""
    raise NotImplementedError("Manager not initialized")


def _taken(answer: Any) -> None:
    """A 500 when the command reached no device, as for any remote device."""
    if answer is False:
        raise HTTPException(status_code=500, detail="Failed to send command to remote device")


async def _drive_remote(manager: Manager, cover: Any, action: str, data: dict | None = None) -> None:
    """Have a cover's device run the command."""
    _taken(await manager.run_cover_command(cover, action, data))


@router.post("/{cover_id}/action")
async def cover_action(cover_id: str, action_data: CoverAction, manager: Manager = Depends(get_manager)):
    """
    Control cover with specific action (open, close, stop).
    
    Args:
        cover_id: ID of the cover to control.
        action_data: Action to perform (open, close, stop, toggle).
        manager: Manager instance.
        
    Returns:
        Status response.
        
    Raises:
        HTTPException: 404 if cover not found, 400 if invalid action.
    """
    cover = manager.covers.get_controllable(cover_id)
    if not cover:
        raise HTTPException(status_code=404, detail="Cover not found")
    
    action = action_data.action
    if action not in ["open", "close", "stop", "toggle"]:
        raise HTTPException(status_code=400, detail="Invalid action")
    
    with caused("panel"):
        if getattr(cover, "is_remote", False) is True:
            await _drive_remote(manager, cover, action.upper())
        elif action == "open":
            _taken(await cover.open())
        elif action == "close":
            _taken(await cover.close())
        elif action == "stop":
            _taken(await cover.stop())
    
    return {"status": "success"}


@router.post("/{cover_id}/set_position")
async def set_cover_position(cover_id: str, position_data: CoverPosition, manager: Manager = Depends(get_manager)):
    """
    Set cover position.
    
    Args:
        cover_id: ID of the cover to control.
        position_data: Target position (0-100).
        manager: Manager instance.
        
    Returns:
        Status response.
        
    Raises:
        HTTPException: 404 if cover not found, 400 if invalid position.
    """
    cover = manager.covers.get_controllable(cover_id)
    if not cover:
        raise HTTPException(status_code=404, detail="Cover not found")
    
    position = position_data.position
    if position < 0 or position > 100:
        raise HTTPException(status_code=400, detail="Invalid position")
    
    with caused("panel"):
        if getattr(cover, "is_remote", False) is True:
            await _drive_remote(manager, cover, "SET_POSITION", {"position": position})
        else:
            _taken(await cover.set_cover_position(position))
    
    return {"status": "success"}


@router.post("/{cover_id}/set_tilt")
async def set_cover_tilt(cover_id: str, tilt_data: CoverTilt, manager: Manager = Depends(get_manager)):
    """
    Set cover tilt position (for venetian blinds).
    
    Args:
        cover_id: ID of the cover to control.
        tilt_data: Target tilt position (0-100).
        manager: Manager instance.
        
    Returns:
        Status response.
        
    Raises:
        HTTPException: 404 if cover not found, 400 if invalid tilt or cover type.
    """
    cover: TimeBasedCover | VenetianCover | CoverGroup | None = manager.covers.get_controllable(cover_id)
    if not cover:
        raise HTTPException(status_code=404, detail="Cover not found")
    if cover.kind != "venetian":
        raise HTTPException(status_code=400, detail="Invalid cover type")
    
    tilt = tilt_data.tilt
    if tilt < 0 or tilt > 100:
        raise HTTPException(status_code=400, detail="Invalid tilt")
    
    # A group says "venetian" only while every member is one.
    if isinstance(cover, VenetianCover) or getattr(cover, "is_group", False) is True:
        with caused("panel"):
            _taken(await cover.set_tilt(tilt))
    elif getattr(cover, "is_remote", False) is True:
        with caused("panel"):
            await _drive_remote(manager, cover, "TILT", {"tilt_position": tilt})
    else:
        raise HTTPException(status_code=400, detail="Cover does not support tilt control")
    
    return {"status": "success"}

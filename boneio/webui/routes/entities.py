"""``GET /api/entities``: the controller's entities and states, as a native API client is told them.

Served whether the native API is on or not, so a caller learns which: while
it is not running the answer is 409 ``native_api_off``, saying where to turn
it on. Nothing of the native API is imported until the configuration turns
it on.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from boneio.webui.routes import config_core

router = APIRouter(prefix="/api", tags=["entities"])

NATIVE_API_OFF = (
    "The native API is not running, and the list of entities comes from it. An administrator "
    "turns it on in the panel under Settings → Home Assistant; it starts after a restart."
)


def snapshot(entity_ids: list[str] | None = None) -> dict[str, Any] | None:
    """The native API's snapshot, of ``entity_ids`` only when given; None while the API is not running.

    On the event loop, where the bus changes.
    """
    helper = getattr(config_core._get_app_state(), "config_helper", None)
    if getattr(helper, "native_api_enabled", False) is not True:
        return None
    from boneio.webui.routes.native_api import native_bus

    bus = native_bus()
    return None if bus is None else bus.snapshot(entity_ids)


@router.get("/entities")
async def list_entities(ids: str | None = None) -> Any:
    """The snapshot a subscribing client gets; ``ids``, comma-separated, narrows it to those entities."""
    found = snapshot(None if ids is None else ids.split(","))
    if found is None:
        return JSONResponse(status_code=409, content={"code": "native_api_off", "detail": NATIVE_API_OFF})
    return found

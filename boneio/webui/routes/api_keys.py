"""API keys: list, make and revoke the credentials agents and scripts use.

Admin only (policy.py); making one also wants the password confirmed, since a
key outlives the session making it. The secret is in the response that makes
the key and nowhere else, ever.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, StrictBool

from boneio.core.auth.api_keys import DEFAULT_LIFETIME_DAYS, ApiKeyError, ApiKeyStore, KeyScope
from boneio.webui import security_events
from boneio.webui.middleware.auth import get_key_store
from boneio.webui.routes.mcp import client_name

_LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["api-keys"])


class NewKey(BaseModel):
    name: str
    scope: KeyScope
    days: int = DEFAULT_LIFETIME_DAYS
    #: Permissions of the scope set otherwise than their default, chosen with the key.
    permissions: dict[str, StrictBool] | None = None


class Permissions(BaseModel):
    permissions: dict[str, StrictBool]


def _store() -> ApiKeyStore:
    store = get_key_store()
    if store is None:
        raise HTTPException(status_code=503, detail="API keys are not available on this device.")
    return store


@router.get("/api-keys")
async def list_api_keys():
    """Every key, without its secret."""
    keys = await asyncio.to_thread(_store().list_keys)
    return {"keys": [key.public() for key in keys]}


@router.post("/api-keys")
async def create_api_key(body: NewKey, request: Request):
    """Make a key for the caller. The secret is shown this once."""
    owner = getattr(request.state, "user", None) or ""
    try:
        key, secret = await asyncio.to_thread(_store().create, body.name, owner, body.scope, body.days, body.permissions)
    except ApiKeyError as err:
        raise HTTPException(status_code=422, detail=str(err)) from err
    security_events.emit(
        "api_key_created",
        username=owner,
        client=request.client.host if request.client else None,
        where=f"'{key.name}', {key.scope}, until {key.expires_at[:10]}",
    )
    # The name for an MCP client: the panel puts it in the setup it shows with the secret.
    return {"key": key.public(), "secret": secret, "mcp_name": client_name()}


@router.delete("/api-keys/{key_id}")
async def revoke_api_key(key_id: str):
    """Revoke a key; it stops working at once."""
    try:
        key = await asyncio.to_thread(_store().revoke, key_id)
    except ApiKeyError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    return {"revoked": key.public()}


@router.put("/api-keys/{key_id}/permissions")
async def set_api_key_permissions(key_id: str, body: Permissions, request: Request):
    """Change what a key may do; the password was confirmed within minutes (policy), and no key reaches this route.

    Only the fields named change. A name the key's scope has no permission
    for, and a ``read`` or ``propose`` key, are refused with 422.
    """
    store = _store()
    if not any(k.id == key_id for k in await asyncio.to_thread(store.list_keys)):
        raise HTTPException(status_code=404, detail="There is no such API key.")
    try:
        changed = await asyncio.to_thread(store.set_permissions, key_id, body.permissions)
    except ApiKeyError as err:
        raise HTTPException(status_code=422, detail=str(err)) from err
    key = changed[0]
    # Local: the native API module imports this one.
    from boneio.webui.routes.native_api import native_bus

    if (bus := native_bus()) is not None:
        for each in changed:
            bus.announce_permissions(each)
    security_events.emit(
        "api_key_permissions_changed",
        username=getattr(request.state, "user", None) or "",
        client=request.client.host if request.client else None,
        where=f"'{key.name}', {key.id}: " + ", ".join(
            f"{name} {'on' if on else 'off'}" for name, on in sorted(key.effective_permissions().items())),
    )
    return {"key": key.public()}

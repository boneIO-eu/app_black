"""Config changes an agent proposes and an administrator approves.

A key in the ``propose`` scope files a section here instead of saving it, or
changes to single entries of one; it is checked as a save would check it, so
what waits in the panel is something that can be saved. Approving goes through
the save itself, with every guard it has, and reloads the section as the panel
would. Changes to entries are made on the section as it is at the approval, so
two proposals for one section do not undo each other.

Sections holding a secret are refused: the save puts a stored secret back
wherever the mask comes back, so a proposal that kept a password masked and
changed the host beside it would, once approved, send the password there.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import difflib
import hashlib
import json
import logging
from dataclasses import asdict
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel, model_validator

from boneio.core.auth import client_permissions
from boneio.core.config.proposals import PROPOSALS_FILENAME, Proposal, ProposalError, ProposalStore
from boneio.core.config.secret_masking import mask_secrets
from boneio.core.config.sections import (
    ACCESS_SECTIONS,
    AGENT_ENTRY_PLATFORMS,
    AGENT_SECRET_KEYS,
    PERSON_ONLY_SECTIONS,
    RESTART_REQUIRED_SECTIONS,
    SINGLE_BLOCK_SECTIONS,
    secret_sections,
)
from boneio.core.config.yaml_util import _strip_empty_strings_deep
from boneio.core.utils.timeperiod import plain_time_periods
from boneio.webui import security_events
from boneio.webui.routes import config_core, config_entries

_LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["proposals"])

_stores: dict[Path, ProposalStore] = {}


class NewProposal(BaseModel):
    """The whole section in ``data``, or changes to single entries of it (see :mod:`config_entries`)."""

    data: dict | list | None = None
    changes: list | None = None
    rationale: str = ""

    @model_validator(mode="after")
    def _one_of_them(self) -> NewProposal:
        if (self.data is None) == (self.changes is None):
            raise ValueError("send either 'data' or 'changes'")
        return self


class Approval(BaseModel):
    #: Approve although the section changed since the proposal was made.
    force: bool = False


def _store() -> ProposalStore:
    path = Path(config_core._get_app_state().yaml_config_file).parent / PROPOSALS_FILENAME
    if path not in _stores:
        _stores[path] = ProposalStore(path)
    return _stores[path]


async def _current(section: str) -> Any:
    """The section as GET /api/config shows it to an administrator."""
    return (await config_core.get_parsed_config())["config"].get(section)


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _yaml(value: Any) -> list[str]:
    if value is None:
        return []
    plain = json.loads(json.dumps(value, default=str))
    return yaml.safe_dump(plain, sort_keys=False, allow_unicode=True).splitlines()


def _diff(section: str, current: Any, proposed: Any, whole: bool = False) -> str:
    before, after = _yaml(current), _yaml(proposed)
    return "\n".join(difflib.unified_diff(
        before, after, f"{section} (now)", f"{section} (proposed)", lineterm="",
        n=len(before) + len(after) if whole else 3,
    ))


def _adds_only(current: Any, proposed: Any) -> bool:
    """Whether a list is what is there, as the panel is shown it, with entries after it that bring no secret.

    What adding a discovered device files: the one proposal of a section with
    secrets the controller makes itself.
    """
    have = current or []
    if not isinstance(have, list) or not isinstance(proposed, list) or len(proposed) <= len(have):
        return False
    new = proposed[len(have):]
    return _digest(proposed[: len(have)]) == _digest(have) and mask_secrets(new, AGENT_SECRET_KEYS) == new


async def file_proposal(section: str, data, rationale: str, request: Request) -> dict:
    """Queue a checked section for approval, and tell Home Assistant it waits."""
    try:
        base = _digest(await _current(section))
    except HTTPException:
        base = ""  # the files do not load: whoever approves it is asked
    return await _file(section, rationale, request, base, data=data)


async def _file(section: str, rationale: str, request: Request, base: str, data=None, changes=None) -> dict:
    author = getattr(request.state, "user", None) or ""
    key = getattr(request.state, "api_key", None)
    try:
        proposal = await asyncio.to_thread(
            _store().add, section, data, rationale, author, base, key.id if key else "", changes
        )
    except ProposalError as err:
        raise HTTPException(status_code=429, detail=str(err)) from err
    security_events.emit(
        "proposal_filed",
        username=key.owner if key else author,
        client=getattr(getattr(request, "client", None), "host", None),
        where=f"'{section}' from '{key.name if key else author}'",
    )
    return {"id": proposal.id, "section": section, "created_at": proposal.created_at}


def _where_a_person_sets(section: str) -> str:
    """Where in the panel a section no key and no proposal may change is set."""
    if section in ACCESS_SECTIONS:
        return ("Who may reach or change the controller is decided in the panel, with the password: "
                "Settings > Access > API access.")
    return f"'{section}' is set by a person in the panel, under Settings > Access."


@router.post("/config/{section}/proposals")
async def propose_section(section: str, body: NewProposal, request: Request):
    """File a change for an administrator to approve; refused if a save would be."""
    if not config_core._SECTION_NAME.match(section):
        raise HTTPException(status_code=404, detail=f"Not a configuration section: '{section}'")
    if section in PERSON_ONLY_SECTIONS:
        raise HTTPException(
            status_code=403,
            detail=f"{_where_a_person_sets(section)} It is not proposed.",
        )
    if section in secret_sections() and not (body.changes is not None and section in AGENT_ENTRY_PLATFORMS):
        raise HTTPException(
            status_code=403,
            detail=f"'{section}' holds secrets and is changed in the panel only." if section not in AGENT_ENTRY_PLATFORMS
            else f"'{section}' as a whole is saved in the panel only: propose single entries in 'changes'.",
        )
    by_key = getattr(request.state, "api_key", None) is not None
    if body.changes is not None:
        edit = await config_entries.prepare(section, body.changes, by_key=by_key)
        base = _digest(config_entries.touched(section, edit.shown, body.changes))
        made = await _file(section, body.rationale, request, base, changes=body.changes)
        return {"proposal": made | edit.answer()}
    data = _strip_empty_strings_deep(plain_time_periods(body.data))
    errors = await config_core.check_section(section, data)
    if by_key and not errors:
        errors = await config_core.alarm_output_errors(section, data)
    if errors:
        raise HTTPException(
            status_code=422,
            detail={"message": f"Invalid {section} configuration", "errors": errors},
        )
    return {"proposal": await file_proposal(section, data, body.rationale, request)}


@router.get("/proposals/count")
async def count_proposals():
    """How many wait: for the menu's badge, without building a diff for each."""
    return {"pending": len(await asyncio.to_thread(_store().list))}


@router.get("/proposals")
async def list_proposals():
    """Pending proposals, each with a diff against the section as it is now.

    One of ``entries`` shows only those it changes; when it cannot be made
    any more, ``problem`` says why. Whether the whole section would still pass
    its checks is found out as it is approved.
    """
    proposals = await asyncio.to_thread(_store().list)
    config, unreadable = await config_core.known_config() if proposals else ({}, None)
    config = await asyncio.to_thread(config_core._masked, config, None)
    read: dict[str, config_entries.Stored] = {}
    out = []
    for proposal in proposals:
        entry = asdict(proposal)
        del entry["data"], entry["base"], entry["key_id"], entry["changes"]
        entry["entries"] = proposal.changes is not None
        if proposal.changes is None:
            current = config.get(proposal.section)
            entry["diff"] = _diff(proposal.section, current, proposal.data)
            entry["stale"] = unreadable is not None or _digest(current) != proposal.base
        elif unreadable is not None:
            entry |= {"diff": "", "stale": True, "problem": unreadable}
        else:
            entry |= await asyncio.to_thread(_entries_view, proposal, read)
        entry["restart_required"] = proposal.section in RESTART_REQUIRED_SECTIONS
        out.append(entry)
    return {"proposals": out}


def _entries_view(proposal: Proposal, read: dict[str, config_entries.Stored]) -> dict:
    """What a proposal of changes to entries would write, or why it cannot; ``read`` keeps the sections read for it."""
    stale = True
    try:
        if (stored := read.get(proposal.section)) is None:
            stored = read[proposal.section] = config_entries.read_stored(proposal.section)
        stale = _entries_stale(proposal, stored)
        edit = config_entries.preview(proposal.section, proposal.changes, stored)
    except HTTPException as err:
        said = err.detail if isinstance(err.detail, str) else "\n".join(err.detail["errors"])
        return {"diff": "", "stale": stale, "problem": said}
    if edit.changes_nothing():
        return {"diff": "", "stale": False}
    seen = [mask_secrets(list(pair), AGENT_SECRET_KEYS) for pair in edit.pairs()]
    if proposal.section not in SINGLE_BLOCK_SECTIONS:
        seen = [[[entry] if entry is not None else None for entry in pair] for pair in seen]
    # Whole entries, each a part of its own: which one it is stands in its first lines.
    parts = [part for before, after in seen if (part := _diff(proposal.section, before, after, whole=True))]
    head = parts[0].split("\n@@")[0] if parts else ""
    return {"diff": "\n".join([head, *(part[len(head) + 1:] for part in parts)]), "stale": stale}


def _entries_stale(proposal: Proposal, stored: config_entries.Stored) -> bool:
    """Whether an entry the proposal changes is not as it was when it was filed, or one it adds is there."""
    held = config_entries.touched(proposal.section, stored.shown, proposal.changes or [])
    return _digest(held) != proposal.base


@router.post("/proposals/{proposal_id}/approve")
async def approve_proposal(proposal_id: str, request: Request, body: Approval | None = Body(None)):
    """Save the proposed section, through the save route, and reload it.

    Not applied, it is saved all the same: the answer says so in ``applied``
    and ``not_applied``, also of a section that waits for a restart. A key's
    is refused when it touches what an alarm turns on, whatever was so when it
    was filed: its diff does not tell that, and the person can do it in the
    panel.
    """
    store = _store()
    try:
        proposal = await asyncio.to_thread(store.get, proposal_id)
    except ProposalError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    if proposal.section in PERSON_ONLY_SECTIONS:
        raise HTTPException(
            status_code=400,
            detail=f"{_where_a_person_sets(proposal.section)} It is not approved from a proposal: reject this one.",
        )
    if proposal.changes is None and proposal.section in secret_sections() and not (
        proposal.section == "remote_devices" and _adds_only(await _current(proposal.section), proposal.data)
    ):
        raise HTTPException(
            status_code=400,
            detail=f"'{proposal.section}' holds secrets, so the section as a whole is not approved from a proposal: "
                   "reject this one, and have it proposed again or make the change in the panel.",
        )
    forced = bool(body and body.force)
    by_key = bool(proposal.key_id)
    if by_key and proposal.data is not None and (
        errors := await config_core.alarm_output_errors(proposal.section, proposal.data)
    ):
        raise HTTPException(
            status_code=422, detail={"message": f"Invalid {proposal.section} configuration", "errors": errors})
    if proposal.changes is not None:
        if not forced and _entries_stale(
            proposal, await asyncio.to_thread(config_entries.read_stored, proposal.section)
        ) and not (
            await config_entries.prepare(proposal.section, proposal.changes, filed=True, by_key=by_key)
        ).changes_nothing():
            raise HTTPException(status_code=409, detail={
                "message": f"An entry of '{proposal.section}' this changes is not as it was when this was proposed; "
                           "approving it still changes only what it names.",
                "stale": True,
            })
    elif not forced:
        try:
            changed = _digest(await _current(proposal.section)) != proposal.base
            why = f"'{proposal.section}' changed since this was proposed; approving it would undo those changes."
        except HTTPException as err:
            changed = True
            why = f"What '{proposal.section}' holds now is not known; approving this replaces it. {getattr(err, 'full', err.detail)}"
        if changed:
            raise HTTPException(status_code=409, detail={"message": why, "stale": True})
    from boneio.webui.routes.config_backups import restore_point

    async def back_up() -> None:
        if not await restore_point(f"before approving proposal {proposal.id} for '{proposal.section}'"):
            # A person approved it having seen the diff, as a save in the panel
            # (which makes no backup either); the change goes ahead.
            _LOGGER.warning("No restore point before approving proposal %s", proposal.id)

    if proposal.changes is not None:
        result = await config_entries.save_entries(proposal.section, proposal.changes, filed=True, back_up=back_up,
                                                   by_key=by_key)
    else:
        await back_up()
        result = await config_core.update_section_content(proposal.section, copy.deepcopy(proposal.data))
    _LOGGER.info(
        "Proposal %s for '%s' from %s approved by %s",
        proposal.id, proposal.section, proposal.author, getattr(request.state, "user", None),
    )
    # Out of the queue once saved, before the reload: a reload that fails
    # leaves a saved section, and approving it again would save it twice.
    with contextlib.suppress(ProposalError):  # approved twice at once
        await asyncio.to_thread(store.remove, proposal.id)
    return result | await config_core.apply_saved(proposal.section, result, request)


@router.delete("/proposals/{proposal_id}")
async def reject_proposal(proposal_id: str):
    """Drop a proposal unsaved."""
    try:
        await asyncio.to_thread(_store().remove, proposal_id)
    except ProposalError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    return {"rejected": proposal_id}

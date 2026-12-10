# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Calendar approvals over HTTP.

These four routes are the ones that make ``calendar/gate.py`` mean something,
and the ones that could quietly undo it. ``POST /approvals/{id}/approve`` *is*
the human confirmation the whole gate is built around; a request that reaches
it has, by definition, satisfied the gate. So everything protecting it lives a
layer up, in ``api/security.py`` -- a bearer token no cross-site page can
attach, and a Host allowlist a rebound DNS name cannot satisfy.

What this module adds is the part the transport cannot know: approval and
application are kept separate. ``approve`` records the decision; ``apply``
performs the write. They are one call in the CLI because there is a person at
the keyboard, and two here because a UI should be able to show "approved,
applying..." and because a failed write must not cost the approval.

Errors from the gate are mapped to status codes rather than allowed to become
500s. Each of them is a decision the gate made deliberately, and a 500 would
report the refusal as a malfunction.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, status

from ...calendar.gate import describe, expires_at
from ...errors import ApprovalRequired, NotOrganizer, ProposalRejected, UnknownEvent
from ...time_utils import isoformat
from ..deps import Config, Gate
from ..errors import as_http as _as_http
from ..schemas import Proposal

router = APIRouter(prefix="/approvals", tags=["approvals"])


def _render(proposal: Any, settings: Any) -> dict[str, Any]:
    return {
        "proposal_id": proposal.proposal_id,
        "thread_id": proposal.thread_id,
        "batch_id": proposal.batch_id,
        "action": proposal.tool_name.removeprefix("propose_"),
        "status": proposal.status,
        "preview": proposal.preview,
        "text": describe(
            proposal, ttl_hours=settings.approval_ttl_hours, tz=settings.timezone
        ),
        "created_at": proposal.created_at,
        "decided_at": proposal.decided_at,
        "applied_at": proposal.applied_at,
        "expires_at": isoformat(expires_at(proposal, settings.approval_ttl_hours)),
        "graph_event_id": proposal.graph_event_id,
        "result": proposal.result,
    }


@router.get("", response_model=list[Proposal])
def list_proposals(
    gate: Gate, settings: Config, include_decided: bool = False
) -> list[dict[str, Any]]:
    proposals = gate.proposals.recent(50) if include_decided else gate.proposals.pending()
    return [_render(p, settings) for p in proposals]


@router.get("/{proposal_id}", response_model=Proposal)
def get_proposal(proposal_id: str, gate: Gate, settings: Config) -> dict[str, Any]:
    proposal = gate.proposals.get(proposal_id)
    if proposal is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such proposal.")
    return _render(proposal, settings)


@router.post("/{proposal_id}/approve", response_model=Proposal)
def approve(
    proposal_id: str,
    gate: Gate,
    settings: Config,
    edits: Annotated[dict[str, Any] | None, Body(embed=True)] = None,
) -> dict[str, Any]:
    """Record the user's yes. Does not write to the calendar.

    ``edits`` replaces the arguments wholesale, and re-derives the fingerprint
    and the preview from them -- so what is approved is always exactly what was
    last shown.
    """
    try:
        return _render(gate.approve(proposal_id, edits=edits), settings)
    except (ApprovalRequired, ProposalRejected, NotOrganizer, UnknownEvent) as exc:
        raise _as_http(exc) from exc


@router.post("/{proposal_id}/reject", response_model=Proposal)
def reject(proposal_id: str, gate: Gate, settings: Config) -> dict[str, Any]:
    try:
        return _render(gate.reject(proposal_id), settings)
    except ApprovalRequired as exc:
        raise _as_http(exc) from exc


@router.post("/{proposal_id}/apply", response_model=Proposal)
def apply(proposal_id: str, gate: Gate, settings: Config) -> dict[str, Any]:
    """Write an approved proposal to the calendar.

    Separate from approving so a failed write leaves the approval standing and
    retryable, rather than forcing the user to agree to the same thing twice.
    """
    try:
        return _render(gate.apply(proposal_id), settings)
    except (ApprovalRequired, NotOrganizer, ProposalRejected, UnknownEvent) as exc:
        raise _as_http(exc) from exc
    except Exception as exc:
        # The gate has already recorded this on the row as `failed`, so the
        # state is consistent; the caller still needs to hear about it.
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, f"The calendar write failed: {exc}"
        ) from exc

# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The calendar, for display -- and one direct path into the propose pipeline.

Read-only for listing, and reading from the same table the gate reads from --
so what the Agenda panel shows is exactly the set of events `calendar/gate.py`
will accept an id from. An event that only ever appeared in an email is
absent here for the same reason it is refused there: the containment rule is
one rule, not one per surface.

Conflicts are not recomputed here. `outlook_calendar.find_conflicts` already
ran at fetch time and left its answer in `raw_json.conflicts_with`; repeating
that work per request would let the two ever disagree.

`propose-cancel` is the one write-adjacent route here, and it only proposes.
Cancelling needs no new information beyond the event id and an optional
note, unlike moving a meeting, which needs a new time the Agenda panel has no
form for -- so a one-click cancel goes straight through the gate, and a move
is handed to Chat instead of a second date-time picker being built to
duplicate what Chat already does. Either way the result is a row in
`calendar_proposals`; nothing is written to Outlook from this route.
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Body

from ...calendar.args import Action
from ...calendar.gate import describe
from ...errors import CosError
from ...time_utils import isoformat, local_now, utc_now
from ..deps import Config, Db, Gate
from ..errors import as_http
from ..schemas import CalendarEvent, ProposalCreated

router = APIRouter(prefix="/calendar", tags=["calendar"])

SOURCE = "outlook_calendar"

# Matches ADDRESSABLE_LOOKAHEAD_DAYS in the connector: the Agenda panel should
# never claim to show an event the gate would then refuse to act on.
DEFAULT_DAYS = 14


@router.get("/events", response_model=list[CalendarEvent])
def list_events(conn: Db, settings: Config, days: int = DEFAULT_DAYS) -> list[dict[str, Any]]:
    now = utc_now()
    # The floor is the start of *today*, not "now" -- the panel draws a
    # 24-hour clock face, and the hours above the now-line are today's
    # completed meetings. Nothing here filters by end time, so an
    # in-progress meeting and a finished one are both present; a meeting
    # that started ten minutes ago and is still running must still show as
    # busy, or a day view built on this list would draw its own current
    # slot as free.
    today_start = local_now(settings.timezone).replace(hour=0, minute=0, second=0, microsecond=0)
    horizon = isoformat(now + timedelta(days=max(1, min(days, DEFAULT_DAYS))))

    rows = conn.execute(
        """
        SELECT external_id, title, occurs_at, ends_at, signals_json, raw_json,
               printf('ME%03d', e.number) AS handle, p.name AS project_name,
               p.handle AS project_id
          FROM items JOIN calendar_events e USING(external_id)
          LEFT JOIN projects p ON p.project_key=e.project_key
         WHERE source = ?
           AND occurs_at IS NOT NULL
           AND occurs_at >= ?
           AND occurs_at <= ?
           AND calendar_deleted = 0
           AND json_extract(raw_json, '$.response') IS NOT 'declined'
         ORDER BY occurs_at
        """,
        (SOURCE, isoformat(today_start), horizon),
    )

    events: list[dict[str, Any]] = []
    for row in rows:
        signals = json.loads(row["signals_json"] or "{}")
        raw = json.loads(row["raw_json"] or "{}")
        events.append(
            {
                "event_id": row["external_id"],
                "handle": row["handle"],
                "project_name": row["project_name"],
                "project_id": row["project_id"],
                "subject": row["title"],
                "starts_at": row["occurs_at"],
                "ends_at": row["ends_at"],
                "location": raw.get("location", ""),
                "attendees": raw.get("attendees") or [],
                "is_all_day": bool(raw.get("is_all_day")),
                "you_organize_it": bool(signals.get("i_authored")),
                "in_briefing_window": bool(signals.get("is_recent")),
                "is_cancelled": bool(raw.get("is_cancelled")),
                "conflicts_with": raw.get("conflicts_with") or [],
            }
        )
    return events


@router.post("/events/{event_id}/propose-cancel", response_model=ProposalCreated)
def propose_cancel(
    event_id: str,
    gate: Gate,
    settings: Config,
    comment: Annotated[str, Body(embed=True)] = "",
) -> dict[str, Any]:
    """Propose cancelling one event. Writes nothing; the approval is a
    separate, explicit step in the Approvals view, same as every other
    proposal regardless of what created it.
    """
    try:
        proposal = gate.propose(
            Action.CANCEL,
            {"event_id": event_id, "comment": comment},
            thread_id="agenda",
            batch_id=f"agenda-{uuid.uuid4().hex[:12]}",
        )
    except CosError as exc:
        raise as_http(exc) from exc

    return {
        "proposal_id": proposal.proposal_id,
        "status": proposal.status,
        "preview": proposal.preview,
        "text": describe(
            proposal, ttl_hours=settings.approval_ttl_hours, tz=settings.timezone
        ),
    }

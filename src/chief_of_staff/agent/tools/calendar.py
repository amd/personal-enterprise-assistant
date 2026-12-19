# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The calendar tools the agent can see.

All three actions propose changes. The functions that reach Graph live in
``calendar/gate.py``, are private, and are named in no other module -- which
``test_import_boundaries`` checks against the whole source tree. So the worst
outcome of a successful prompt injection here is a row in
``calendar_proposals`` and a dialog the user did not expect, rather than a
meeting somebody did not agree to.

Three shapes are deliberate:

**Arguments are scalars, never a filter.** There is no ``when``, no
``matching``, no list of ids. Each proposal names exactly one event, and
``args.FORBIDDEN_FIELDS`` fails at import if that ever stops being true.

**The event id must come from ``calendar upcoming``.** The gate refuses any
id that does not resolve to a stored calendar item, so an id pasted into an
email body is not an instruction the agent can carry out.

**A refusal is returned, not raised.** The gate raises for every rule it
enforces; raising through a tool call ends the conversation, and what the user
sees is a crash rather than "I can't do that, because you don't organise it".
The message is written for the user and read aloud by the model, so it says
what is wrong without describing the rule closely enough to route around.
"""

from __future__ import annotations

import json
from typing import Literal

from langchain_core.tools import BaseTool, tool

from ...calendar.args import Action
from ...calendar.gate import CalendarGate
from ...errors import CosError
from ...events import emit


def _refusal(exc: CosError) -> str:
    """A refusal the model can relay and the user can act on."""
    emit("calendar.refused", reason=type(exc).__name__)
    return json.dumps({"refused": str(exc)})


def build_calendar_tools(
    gate: CalendarGate, *, thread_id: str, batch_id: str
) -> list[BaseTool]:
    """The ``propose_*`` surface for one conversation turn.

    ``batch_id`` groups everything proposed in this turn, so a request that
    produces three changes is approved as three decisions the user sees
    together rather than three unrelated dialogs.
    """
    index = {"next": 0}

    def _propose(action: Action, payload: dict[str, object]) -> str:
        try:
            proposal = gate.propose(
                action,
                {k: v for k, v in payload.items() if v not in (None, "", [])},
                thread_id=thread_id,
                batch_id=batch_id,
                action_index=index["next"],
            )
        except CosError as exc:
            return _refusal(exc)
        index["next"] += 1
        return json.dumps(
            {
                "proposal_id": proposal.proposal_id,
                "status": "waiting for the user to approve it",
                "preview": proposal.preview,
                "note": (
                    "Nothing has changed yet. Tell the user what will happen and "
                    "that it needs their approval. Do not claim it is done."
                ),
            }
        )

    @tool
    def propose_calendar(
        action: Literal["create", "update", "cancel"],
        event_id: str = "",
        subject: str = "",
        starts_at: str = "",
        ends_at: str = "",
        attendees: list[str] | None = None,
        location: str = "",
        notes: str = "",
        message: str = "",
    ) -> str:
        """Propose only. Every proposal requires separate user approval.
        create requires subject and ISO starts_at/ends_at with offsets. Optional attendees
        are email addresses. update and cancel require an event_id from calendar upcoming
        for a meeting the user organizes. For time changes supply both times with offsets.
        create/update accept location and agenda notes. cancel accepts a notification message.
        """
        if action == "cancel":
            if subject or starts_at or ends_at or attendees or location or notes:
                return json.dumps({"refused": "Cancel accepts only event_id and message."})
            return _propose(Action.CANCEL, {"event_id": event_id, "comment": message})
        if message or (action == "create" and event_id) or (action == "update" and attendees):
            return json.dumps({"refused": "These fields do not match the proposed action."})
        payload: dict[str, object] = {
            "subject": subject,
            "starts_at": starts_at,
            "ends_at": ends_at,
            "location": location,
            "body": notes,
        }
        if action == "create":
            return _propose(Action.CREATE, {**payload, "attendees": attendees or []})
        return _propose(Action.UPDATE, {**payload, "event_id": event_id})

    return [propose_calendar]

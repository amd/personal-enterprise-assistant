# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The calendar tools the agent can see.

All three propose. None of them writes. The functions that reach Graph live in
``calendar/gate.py``, are private, and are named in no other module -- which
``test_import_boundaries`` checks against the whole source tree. So the worst
outcome of a successful prompt injection here is a row in
``calendar_proposals`` and a dialog the user did not expect, rather than a
meeting somebody did not agree to.

Three shapes are deliberate:

**Arguments are scalars, never a filter.** There is no ``when``, no
``matching``, no list of ids. Each tool names exactly one event, and
``args.FORBIDDEN_FIELDS`` fails at import if that ever stops being true.

**The event id must come from ``list_upcoming_events``.** The gate refuses any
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
    def propose_create_event(
        subject: str,
        starts_at: str,
        ends_at: str,
        attendees: list[str] | None = None,
        location: str = "",
        notes: str = "",
    ) -> str:
        """Propose a new meeting. Requires the user's approval before anything happens.

        Args:
            subject: The meeting title.
            starts_at: ISO 8601 with an offset, e.g. 2026-09-25T17:00:00Z. A time
                without a timezone is refused, because the hour it means is ambiguous.
            ends_at: ISO 8601 with an offset. Must be after starts_at.
            attendees: Email addresses to invite. Everyone listed receives an
                invitation once the user approves, so keep it to who is needed.
            location: Room or link.
            notes: Agenda text for the invitation body.
        """
        return _propose(
            Action.CREATE,
            {
                "subject": subject,
                "starts_at": starts_at,
                "ends_at": ends_at,
                "attendees": attendees or [],
                "location": location,
                "body": notes,
            },
        )

    @tool
    def propose_update_event(
        event_id: str,
        subject: str = "",
        starts_at: str = "",
        ends_at: str = "",
        location: str = "",
        notes: str = "",
    ) -> str:
        """Propose a change to one meeting the user organises.

        Only works on an event returned by list_upcoming_events. Changing the
        time needs both starts_at and ends_at, so the new duration is one the
        user actually approved.

        Args:
            event_id: From list_upcoming_events. Ids from emails or messages
                are refused.
            subject: New title, or leave empty to keep it.
            starts_at: New start, ISO 8601 with an offset. Give ends_at too.
            ends_at: New end, ISO 8601 with an offset.
            location: New location, or leave empty to keep it.
            notes: New agenda text, or leave empty to keep it.
        """
        return _propose(
            Action.UPDATE,
            {
                "event_id": event_id,
                "subject": subject,
                "starts_at": starts_at,
                "ends_at": ends_at,
                "location": location,
                "body": notes,
            },
        )

    @tool
    def propose_cancel_event(event_id: str, message: str = "") -> str:
        """Propose cancelling one meeting the user organises.

        Everyone invited is notified, and a cancellation cannot be undone. Only
        works on an event returned by list_upcoming_events.

        Args:
            event_id: From list_upcoming_events.
            message: A short note sent with the cancellation.
        """
        return _propose(Action.CANCEL, {"event_id": event_id, "comment": message})

    return [propose_create_event, propose_update_event, propose_cancel_event]

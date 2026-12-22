# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Outlook calendar connector.

Two things make this different from every other source, and both are decisions
rather than details.

**The window runs forwards.** ``ctx.window`` is a lookback -- what happened
since yesterday -- because that is what mail, Jira and GitHub contribute. A
calendar contributes the opposite: the briefing exists to prepare the day
*ahead*. So this connector reads ``window.end`` as "now" and looks forward from
there. Yesterday's meetings are not actionable at 7am and are deliberately not
fetched; a future meeting that was moved or cancelled still appears, because it
is still in the forward window.

**Times are pinned to UTC at the API boundary.** Graph will happily return a
naive ``"2026-09-24T14:00:00.0000000"`` alongside a *Windows* zone name like
``"Pacific Standard Time"`` -- which ``ZoneInfo`` cannot parse, so the obvious
"just use the mailbox timezone" approach yields a naive datetime and a silent
offset error. Asking for UTC explicitly makes every parse deterministic and
every datetime aware, and conversion to the user's zone happens once, at the
display edge, using our own IANA setting.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from ..errors import AuthError, CosError
from ..integrations.graph.client import GraphClient
from ..time_utils import isoformat, parse_iso
from .base import (
    AuthState,
    AuthStatus,
    FetchContext,
    FetchResult,
    Item,
    Outcome,
    Signals,
)
from .registry import register
from .text import clean_text

SOURCE = "outlook_calendar"

# Two horizons, because the briefing and the agent need different things.
#
# The briefing narrates one day ahead: that is what "prepare today" means for a
# 7am run, and a Friday briefing does not reach Monday on purpose.
BRIEFING_LOOKAHEAD_HOURS = 24

# The fetch reaches much further, because an event the agent cannot see is one
# it cannot act on. `calendar/gate.py` refuses any event id that does not
# resolve to a stored item -- that is what stops an id pasted into an email
# from being a working instruction -- so the *stored* set is exactly the set
# that can be moved or cancelled. With a one-day fetch the agent could create a
# meeting for next Tuesday and then be unable to change it, which is a worse
# surface than either extreme.
#
# Events past the briefing horizon are stored with `is_recent=False` and are
# excluded from task extraction, so widening this does not widen the briefing.
ADDRESSABLE_LOOKAHEAD_DAYS = 14

# Agendas are shorter than mail threads, but an invite with a pasted design doc
# is not rare. Same reasoning as mail: cap so one event cannot dominate a prompt.
BODY_CHARS = 8_000

SELECT = (
    "id,subject,start,end,organizer,attendees,isAllDay,isCancelled,isOrganizer,"
    "location,isOnlineMeeting,responseStatus,seriesMasterId,type,webLink,"
    "body,bodyPreview,createdDateTime,lastModifiedDateTime,showAs"
)

# Both preferences in one header. UTC for the reason in the module docstring;
# text bodies because stripping Outlook's HTML ourselves loses agenda structure.
PREFER = {"Prefer": 'outlook.timezone="UTC", outlook.body-content-type="text"'}

# Responses that mean the user has not yet dealt with the invitation. Graph
# spells "no response" two different ways depending on how the event was created.
UNANSWERED = {"none", "notresponded"}

# The user said no. It is not part of their day and should not be ranked as if
# it were. Cancelled events are kept -- a cancellation is news worth surfacing.
DECLINED = "declined"

# ``showAs`` values that mean "this does not occupy your time". An organizer
# who marks an event free is broadcasting, not asking. ``oof`` is someone
# else's absence, which is information about them and never an action for you.
NON_COMMITTING = frozenset({"free", "oof", "workingelsewhere"})


def event_subject(event: dict[str, Any]) -> str:
    """Sync and live approval checks must represent untitled events identically."""
    return str(event.get("subject") or "(no subject)")


def _address(entry: dict[str, Any] | None) -> str:
    return str((entry or {}).get("emailAddress", {}).get("address", "")).lower()


def _event_time(slot: dict[str, Any] | None) -> datetime | None:
    """Parse a Graph date-time slot, which is naive plus a separate zone name.

    Safe only because ``PREFER`` pins the response to UTC -- see the module
    docstring for what happens otherwise.
    """
    raw = (slot or {}).get("dateTime")
    if not raw:
        return None
    zone = str((slot or {}).get("timeZone") or "UTC")
    if zone.upper() != "UTC":
        # Graph ignored our Prefer header. Refusing to guess is the point: a
        # wrong offset looks plausible and corrupts every downstream time.
        raise ValueError(f"Expected UTC from Graph, got {zone!r}")
    # Graph emits 7 fractional digits; fromisoformat accepts at most 6.
    if "." in raw:
        head, _, frac = raw.partition(".")
        raw = f"{head}.{frac[:6]}"
    return parse_iso(raw if raw.endswith("Z") else f"{raw}Z")


def needs_response(event: dict[str, Any], response: str, *, i_organized: bool) -> bool:
    """Whether this event is genuinely waiting on the user.

    "Unanswered" is necessary but nowhere near sufficient. Graph reports every
    OOO block, holiday marker and cancelled meeting as ``notResponded``
    forever, because nobody ever responds to them -- so on a real calendar the
    bare test was wrong half the time.
    """
    if i_organized or response not in UNANSWERED:
        return False
    # An all-day entry is a day marker -- somebody's PTO, a holiday, a
    # conference. It is information about the calendar, not a question.
    if event.get("isAllDay"):
        return False
    # A cancellation frees a slot. It is worth surfacing, but never as an
    # action item.
    if event.get("isCancelled"):
        return False
    return str(event.get("showAs") or "").lower() not in NON_COMMITTING


def find_conflicts(items: list[Item]) -> dict[str, list[str]]:
    """Map each event to the events it overlaps.

    Being double-booked is the single most actionable thing a calendar can tell
    you in a morning briefing, and it is a pure interval comparison -- no model
    involved. All-day events are excluded: they overlap everything, which would
    mark an entire day as conflicted and say nothing.
    """
    timed = [
        item for item in items if item.occurs_at and item.ends_at and not item.raw.get("is_all_day")
    ]
    conflicts: dict[str, list[str]] = {}
    for i, a in enumerate(timed):
        for b in timed[i + 1 :]:
            assert a.occurs_at and a.ends_at and b.occurs_at and b.ends_at
            if a.occurs_at < b.ends_at and b.occurs_at < a.ends_at:
                conflicts.setdefault(a.external_id, []).append(b.title)
                conflicts.setdefault(b.external_id, []).append(a.title)
    return conflicts


class OutlookCalendarConnector:
    name = SOURCE
    credential = "graph"

    def __init__(self, client: GraphClient | None = None) -> None:
        self._client = client or GraphClient()

    # -- contract ---------------------------------------------------------

    def is_configured(self) -> bool:
        # Same mailbox, same token as mail. Being signed in is the whole setup.
        return self._client.auth.is_authenticated()

    def check_auth(self) -> AuthStatus:
        if not self._client.auth.is_authenticated():
            return AuthStatus(
                source=SOURCE,
                state=AuthState.NEEDS_SIGN_IN,
                detail="No Microsoft Graph token.",
                remedy="cos auth graph",
            )
        try:
            me = self._client.me()
        except AuthError as exc:
            return AuthStatus(
                source=SOURCE,
                state=AuthState.EXPIRED,
                detail=str(exc),
                remedy=exc.remedy or "cos auth graph",
            )
        except CosError as exc:
            return AuthStatus(source=SOURCE, state=AuthState.UNKNOWN, detail=str(exc))
        return AuthStatus(
            source=SOURCE,
            state=AuthState.OK,
            account=me.get("mail") or me.get("userPrincipalName"),
        )

    def fetch(self, ctx: FetchContext) -> FetchResult:
        start = ctx.window.end
        briefing_end = start + timedelta(hours=BRIEFING_LOOKAHEAD_HOURS)
        end = start + timedelta(days=ADDRESSABLE_LOOKAHEAD_DAYS)
        view_start = isoformat(start.replace(microsecond=0))
        view_end = isoformat(end.replace(microsecond=0))

        params = {
            "startDateTime": view_start,
            "endDateTime": view_end,
            "$select": SELECT,
            "$orderby": "start/dateTime",
            "$top": "50",
        }
        paged_with_status = getattr(self._client, "paged_with_status", None)
        if paged_with_status is None:
            events = self._client.paged(
                "/me/calendarView",
                params=params,
                extra_headers=PREFER,
                max_items=ctx.max_items,
            )
            truncated = len(events) >= ctx.max_items
        else:
            events, truncated = paged_with_status(
                "/me/calendarView",
                params=params,
                extra_headers=PREFER,
                max_items=ctx.max_items,
            )

        items: list[Item] = []
        declined = 0
        for event in events:
            response = str((event.get("responseStatus") or {}).get("response", "")).lower()
            if response == DECLINED:
                declined += 1
                continue
            items.append(self._to_item(event, ctx, response, briefing_end))

        # Conflicts need every event in the window, so they are attached after
        # the loop rather than computed per item -- but only within the
        # briefing horizon. Being double-booked a week on Tuesday is true and
        # not news; surfacing it every morning until then would train the user
        # to ignore the one that matters.
        conflicts = find_conflicts([item for item in items if item.signals.is_recent])
        if conflicts:
            items = [
                replace(item, raw={**item.raw, "conflicts_with": conflicts[item.external_id]})
                if item.external_id in conflicts
                else item
                for item in items
            ]

        return FetchResult(
            source=SOURCE,
            items=items,
            outcome=Outcome.OK,
            stats={
                "fetched": len(events),
                "filtered_declined": declined,
                "conflicts": len(conflicts),
                # Both horizons are reported, because "9 events" and "9 events
                # the briefing will mention" stopped being the same number.
                "in_briefing_window": sum(1 for i in items if i.signals.is_recent),
                "window_start": view_start,
                "briefing_window_end": briefing_end.isoformat(),
                "window_end": view_end,
                "reconciliation_limit": ctx.max_items,
            },
            source_snapshot_ids=(
                None
                if truncated
                else frozenset(str(event["id"]) for event in events if event.get("id"))
            ),
        )

    def lookup_event(self, event_id: str, ctx: FetchContext) -> Item:
        """Refresh a missing event, including one moved beyond the view window."""
        from ..calendar.gate import read_event

        event = read_event(self._client, event_id, select=SELECT, headers=PREFER)
        item = self.event_item(event_id, event, ctx)
        return replace(item, signals=replace(item.signals, is_recent=False))

    def event_item(self, event_id: str, event: dict[str, Any], ctx: FetchContext) -> Item:
        """Map a single Graph response using the same fields as a calendar sync."""
        if event.get("id") != event_id or not event.get("start") or not event.get("end"):
            raise ValueError("Graph returned an incomplete calendar event")
        response = str((event.get("responseStatus") or {}).get("response", "")).lower()
        return self._to_item(
            event, ctx, response, ctx.window.end + timedelta(hours=BRIEFING_LOOKAHEAD_HOURS)
        )

    # -- mapping ----------------------------------------------------------

    def _to_item(
        self,
        event: dict[str, Any],
        ctx: FetchContext,
        response: str,
        briefing_end: datetime,
    ) -> Item:
        organizer = _address(event.get("organizer"))
        attendees = [_address(a) for a in event.get("attendees", [])]
        subject = event_subject(event)
        me = ctx.me.lower()

        # isOrganizer is authoritative when present; the address compare is a
        # fallback for delegated and room mailboxes where it is absent.
        i_organized = bool(event["isOrganizer"]) if "isOrganizer" in event else organizer == me

        body = clean_text((event.get("body") or {}).get("content")) or clean_text(
            event.get("bodyPreview")
        )

        starts_at = _event_time(event.get("start"))
        ends_at = _event_time(event.get("end"))

        # These two are plain UTC instants, unlike start/end which Graph wraps
        # in a zone-bearing slot.
        created_raw = event.get("createdDateTime")
        modified_raw = event.get("lastModifiedDateTime")
        created_at = parse_iso(created_raw) if created_raw else None
        updated_at = parse_iso(modified_raw) if modified_raw else None

        signals = Signals(
            # Whether this event is inside the day the briefing is about. It
            # used to be hardcoded True, which was honest when the fetch and
            # the briefing shared one window. They no longer do: events are
            # now fetched two weeks out so the agent can move or cancel them,
            # and this flag is what keeps those out of the briefing.
            is_recent=starts_at is None or starts_at <= briefing_end,
            i_authored=i_organized,
            # True of every event on your own calendar, so it carries no ranking
            # information here. Recorded because it is a fact, not a signal.
            i_participated=True,
            # The one genuinely actionable calendar signal: an invitation the
            # user has not answered. Organizers are excluded -- Graph reports
            # their own response as "organizer", which is not a pending action.
            #
            # The three exclusions were measured, not guessed. On a real
            # calendar this fired on 6 of 10 events and 3 were wrong: two
            # all-day OOO blocks and one cancelled meeting. Each is
            # "unanswered" in Graph's terms and none is waiting on anybody.
            awaiting_me=needs_response(event, response, i_organized=i_organized),
            mentions_me=me in attendees or organizer == me,
            from_chain=ctx.distance(organizer) is not None,
            chain_distance=ctx.distance(organizer),
            is_unread=False,  # no such concept for an event
            # Deliberately never set. Every event has a start time, so a
            # "deadline" flag would be true of all of them -- exactly the
            # mistake that made awaiting_me fire on 87% of the inbox.
            has_deadline=False,
        )

        return Item(
            source=SOURCE,
            kind="event",
            external_id=str(event.get("id", "")),
            title=subject,
            url=event.get("webLink", ""),
            body=body[:BODY_CHARS],
            author=organizer,
            scope="calendar",
            # created_at/updated_at carry the event's own span, which is what
            # every consumer of a calendar item actually wants to sort by.
            # created/updated describe the *record*; occurs/ends describe the
            # meeting. A two-week OOO block created last month would otherwise
            # report its October end date as "when it changed".
            created_at=created_at,
            updated_at=updated_at,
            occurs_at=starts_at,
            ends_at=ends_at,
            # Occurrences of a recurring meeting cluster under their series, so
            # "the Monday standup" is one thread rather than five unrelated items.
            thread_key=event.get("seriesMasterId") or None,
            signals=signals,
            raw={
                "attendees": attendees,
                "attendee_count": len(attendees),
                "organizer_name": (event.get("organizer") or {})
                .get("emailAddress", {})
                .get("name", ""),
                "is_all_day": bool(event.get("isAllDay")),
                "is_cancelled": bool(event.get("isCancelled")),
                "is_online": bool(event.get("isOnlineMeeting")),
                "location": (event.get("location") or {}).get("displayName", ""),
                "response": response,
                "show_as": event.get("showAs", ""),
                "series_type": event.get("type", ""),
                "last_modified": event.get("lastModifiedDateTime", ""),
            },
        )


@register(SOURCE)
def _build() -> OutlookCalendarConnector:
    return OutlookCalendarConnector()

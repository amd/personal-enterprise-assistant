# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Validated arguments for a calendar mutation.

Everything the agent asks for passes through here before it is stored, shown to
the user, or sent to Graph. The types are frozen, the constructor is a
validator, and nothing downstream accepts a raw dict -- so "the preview and the
write agree" is a consequence of there being only one representation, not of
two code paths being kept in step.

Three of the rules are security rather than hygiene, and are easy to mistake
for fussiness:

**No field may name a set of events.** There is no ``when``, ``query``,
``matching`` or ``where`` anywhere in these types, and ``FORBIDDEN_FIELDS`` is
checked at import time so there never will be. A tool that accepts "cancel
everything matching X" hands an attacker a selector: the text that reaches the
model is attacker-influenced, and the blast radius of one approved proposal
stops being one event. ``UpdateArgs`` and ``CancelArgs`` name exactly one
``event_id``.

**Fields that get their own preview line are collapsed to one line.** A subject
containing a newline can forge preview text -- ``"Lunch\\nAttendees: (none)"``
renders as two lines and hides a real attendee list from the person approving
it. The preview is the only thing standing between injected text and the
user's calendar, so nothing it renders may contain a line break it did not put
there.

**``event_id`` is charset-validated because it is interpolated into a URL
path.** ``/me/events/{id}`` with an id of ``x/../../users/someone/events/y`` is
a different mailbox. Slashes, dots and percent signs are rejected outright
rather than escaped, because a rejection is visible and an escape that misses
is not.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from ..connectors.text import INVISIBLE_RE
from ..errors import ProposalRejected
from ..time_utils import isoformat, utc_now


class Action(StrEnum):
    """The complete set of calendar mutations this application can perform.

    Closed on purpose. Adding a member means adding a private write function in
    ``gate.py`` and a preview renderer, and the boundary test fails until both
    exist.
    """

    CREATE = "create"
    UPDATE = "update"
    CANCEL = "cancel"
    ACCEPT = "accept"
    TENTATIVE = "tentative"
    DECLINE = "decline"


# Argument names that would let one proposal reach more than one event. The
# check runs at import, so a future field called `when` is an ImportError
# rather than a quietly widened blast radius.
FORBIDDEN_FIELDS = frozenset(
    {
        "when", "query", "filter", "filters", "where", "matching", "match",
        "pattern", "search", "criteria", "predicate", "all", "any", "scope",
        "event_ids", "events", "range",
    }
)

# Deliberately tight. Too low costs an error message the user can read; too
# high sends meeting invitations to twenty people who did not expect one.
MAX_ATTENDEES = 20

MAX_SUBJECT = 255
MAX_LOCATION = 255
MAX_BODY = 4_000
MAX_COMMENT = 1_000
MAX_EVENT_ID = 512

# A meeting. Blocking out a fortnight is a legitimate thing to want and not
# something an agent should do on one approval.
MAX_DURATION = timedelta(hours=24)

# Scheduling something eighteen months out is a date-parsing bug far more often
# than it is an intention.
MAX_HORIZON = timedelta(days=365)

# Slight backdating is normal -- a proposal approved the morning after it was
# drafted. Days into the past is a parse error.
MAX_BACKDATE = timedelta(days=1)

# Graph event ids are base64url-ish. Everything that could change which
# resource the path addresses is excluded; see the module docstring.
EVENT_ID_RE = re.compile(r"^[A-Za-z0-9_=+-]{8,}$")

# Not RFC 5322 -- that grammar accepts things no mail system will. This is the
# shape an address has to have before it is worth sending anything to.
ADDRESS_RE = re.compile(r"^[^@\s,;<>\"]+@[^@\s,;<>\".]+\.[A-Za-z]{2,}$")

# C0 and C1 control characters, which is everything that can move a cursor or
# start a terminal escape sequence.
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def one_line(value: object, *, limit: int, field: str) -> str:
    """Collapse to a single printable line, or reject it.

    Used for every field the preview gives a line of its own.
    """
    text = INVISIBLE_RE.sub("", str(value or ""))
    text = CONTROL_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        raise ProposalRejected(f"{field} is longer than {limit} characters")
    return text


def block_text(value: object, *, limit: int, field: str) -> str:
    """Multi-line text for a body. Newlines survive; control characters do not."""
    text = INVISIBLE_RE.sub("", str(value or ""))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = CONTROL_RE.sub(" ", text.replace("\n", "\x00")).replace("\x00", "\n")
    text = re.sub(r"[ \t]+", " ", text).strip()
    if len(text) > limit:
        raise ProposalRejected(f"{field} is longer than {limit} characters")
    return text


def _event_id(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        raise ProposalRejected("event_id is required")
    if len(text) > MAX_EVENT_ID:
        raise ProposalRejected("event_id is implausibly long")
    if not EVENT_ID_RE.match(text):
        # Naming the rejected characters would help an attacker more than it
        # helps the user, who cannot do anything about an id they never typed.
        raise ProposalRejected("event_id is not a well-formed Graph event id")
    return text


def _moment(value: object, *, field: str) -> datetime:
    """Parse a timestamp, refusing one that does not say which zone it means.

    Deliberately ``fromisoformat`` and not ``time_utils.parse_iso``. That
    helper stamps UTC on a naive string, which is right everywhere else in this
    codebase -- the connector pins Graph to UTC, so a missing offset there means
    UTC and nothing else. It is wrong here. A naive time in a *proposal* is a
    model that never said which zone it meant, and assuming UTC turns a 10am
    meeting into a 3am one for a user in Pacific time. Silently, and with a
    preview that agrees with itself.
    """
    if isinstance(value, datetime):
        moment = value
    else:
        try:
            moment = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise ProposalRejected(f"{field} is not a valid timestamp") from exc
    if moment.tzinfo is None:
        raise ProposalRejected(
            f"{field} has no timezone, so the hour it means is ambiguous"
        )
    return moment


def _span(start: datetime, end: datetime) -> None:
    now = utc_now()
    if end <= start:
        raise ProposalRejected("the meeting ends before it starts")
    if end - start > MAX_DURATION:
        raise ProposalRejected(f"a single event may not run longer than {MAX_DURATION}")
    if start < now - MAX_BACKDATE:
        raise ProposalRejected("that start time is in the past")
    if start > now + MAX_HORIZON:
        raise ProposalRejected("that start time is more than a year away")


def _attendees(value: object) -> tuple[str, ...]:
    if value is None or value == "":
        return ()
    if isinstance(value, str):
        # A model that was asked for a list and returned "a@x.com, b@y.com" is
        # common enough to accept, and the split is unambiguous.
        value = [part for part in re.split(r"[,;]", value) if part.strip()]
    if not isinstance(value, list | tuple):
        raise ProposalRejected("attendees must be a list of email addresses")

    seen: dict[str, None] = {}
    for entry in value:
        address = one_line(entry, limit=320, field="attendee").lower()
        if not ADDRESS_RE.match(address):
            raise ProposalRejected(f"{address!r} is not a valid email address")
        seen.setdefault(address, None)
    if len(seen) > MAX_ATTENDEES:
        raise ProposalRejected(
            f"{len(seen)} attendees exceeds the limit of {MAX_ATTENDEES}"
        )
    return tuple(seen)


@dataclass(frozen=True, slots=True)
class CreateArgs:
    subject: str
    starts_at: datetime
    ends_at: datetime
    attendees: tuple[str, ...] = ()
    location: str = ""
    body: str = ""
    overlaps: tuple[tuple[str, str], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            **({"overlaps": dict(self.overlaps)} if self.overlaps else {}),
            "subject": self.subject,
            "starts_at": isoformat(self.starts_at),
            "ends_at": isoformat(self.ends_at),
            "attendees": list(self.attendees),
            "location": self.location,
            "body": self.body,
        }


@dataclass(frozen=True, slots=True)
class UpdateArgs:
    """A partial edit. ``None`` means "leave it alone"; it never means "clear it"."""

    event_id: str
    subject: str | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    location: str | None = None
    body: str | None = None
    expected: EventSnapshot | None = None

    @property
    def changes(self) -> tuple[str, ...]:
        return tuple(
            name
            for name in ("subject", "starts_at", "ends_at", "location", "body")
            if getattr(self, name) is not None
        )

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"event_id": self.event_id}
        for name in ("subject", "location", "body"):
            if (value := getattr(self, name)) is not None:
                payload[name] = value
        for name in ("starts_at", "ends_at"):
            if (moment := getattr(self, name)) is not None:
                payload[name] = isoformat(moment)
        if self.expected is not None:
            payload["expected"] = self.expected.as_dict()
        return payload


@dataclass(frozen=True, slots=True)
class CancelArgs:
    event_id: str
    comment: str = ""
    expected: EventSnapshot | None = None

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"event_id": self.event_id, "comment": self.comment}
        if self.expected is not None:
            payload["expected"] = self.expected.as_dict()
        return payload


@dataclass(frozen=True, slots=True)
class EventSnapshot:
    """The event state a person saw when approving an existing-event change."""

    subject: str
    starts_at: datetime | None
    ends_at: datetime | None
    attendees: tuple[str, ...]
    organizer: str
    role: str
    series_type: str
    last_modified: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "subject": self.subject,
            "starts_at": isoformat(self.starts_at) if self.starts_at else "",
            "ends_at": isoformat(self.ends_at) if self.ends_at else "",
            "attendees": list(self.attendees),
            "organizer": self.organizer,
            "role": self.role,
            "series_type": self.series_type,
            "last_modified": self.last_modified,
        }


@dataclass(frozen=True, slots=True)
class ResponseArgs:
    """One invitation response, with Graph required to notify its organizer."""

    event_id: str
    response: str
    comment: str = ""
    expected: EventSnapshot | None = None

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "event_id": self.event_id,
            "response": self.response,
            "comment": self.comment,
        }
        if self.expected is not None:
            payload["expected"] = self.expected.as_dict()
        return payload


Args = CreateArgs | UpdateArgs | CancelArgs | ResponseArgs


def _snapshot(value: object) -> EventSnapshot | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ProposalRejected("expected event state is invalid")
    try:
        starts_at = value.get("starts_at") or None
        ends_at = value.get("ends_at") or None
        role = _snapshot_text(value.get("role"), limit=20)
        if role not in {"organizer", "attendee"}:
            raise ValueError
        return EventSnapshot(
            # This describes an existing meeting, not a new invitation. It
            # must round-trip byte-for-byte because it is part of the approval
            # fingerprint. In particular, an old invite may legitimately have
            # more than MAX_ATTENDEES or a subject with deliberate spacing.
            subject=_snapshot_text(value.get("subject"), limit=MAX_SUBJECT),
            starts_at=_moment(starts_at, field="expected starts_at") if starts_at else None,
            ends_at=_moment(ends_at, field="expected ends_at") if ends_at else None,
            attendees=_snapshot_attendees(value.get("attendees")),
            organizer=_snapshot_text(value.get("organizer"), limit=320),
            role=role,
            series_type=_snapshot_text(value.get("series_type"), limit=40),
            last_modified=_snapshot_text(value.get("last_modified"), limit=80),
        )
    except (AttributeError, TypeError, ValueError) as exc:
        raise ProposalRejected("expected event state is invalid") from exc


def _snapshot_text(value: object, *, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError
    return value


def _snapshot_attendees(value: object) -> tuple[str, ...]:
    if not isinstance(value, list | tuple) or any(not isinstance(item, str) for item in value):
        raise ValueError
    return tuple(value)


def _build_create(payload: dict[str, Any]) -> CreateArgs:
    subject = one_line(payload.get("subject"), limit=MAX_SUBJECT, field="subject")
    if not subject:
        raise ProposalRejected("subject is required")
    starts_at = _moment(payload.get("starts_at"), field="starts_at")
    ends_at = _moment(payload.get("ends_at"), field="ends_at")
    _span(starts_at, ends_at)
    overlaps = payload.get("overlaps", {})
    if not isinstance(overlaps, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in overlaps.items()
    ):
        raise ProposalRejected("Invalid calendar overlap information.")
    return CreateArgs(
        overlaps=tuple(overlaps.items()),
        subject=subject,
        starts_at=starts_at,
        ends_at=ends_at,
        attendees=_attendees(payload.get("attendees")),
        location=one_line(payload.get("location"), limit=MAX_LOCATION, field="location"),
        body=block_text(payload.get("body"), limit=MAX_BODY, field="body"),
    )


def _build_update(payload: dict[str, Any]) -> UpdateArgs:
    subject = payload.get("subject")
    location = payload.get("location")
    body = payload.get("body")
    starts_at = payload.get("starts_at")
    ends_at = payload.get("ends_at")

    start = _moment(starts_at, field="starts_at") if starts_at is not None else None
    end = _moment(ends_at, field="ends_at") if ends_at is not None else None
    if (start is None) != (end is None):
        # Moving one edge produces a meeting whose new length nobody chose, and
        # the preview would show a duration the approver never agreed to.
        raise ProposalRejected("changing the time needs both starts_at and ends_at")
    if start is not None and end is not None:
        _span(start, end)

    args = UpdateArgs(
        event_id=_event_id(payload.get("event_id")),
        subject=(
            one_line(subject, limit=MAX_SUBJECT, field="subject")
            if subject is not None
            else None
        ),
        starts_at=start,
        ends_at=end,
        location=(
            one_line(location, limit=MAX_LOCATION, field="location")
            if location is not None
            else None
        ),
        body=block_text(body, limit=MAX_BODY, field="body") if body is not None else None,
        expected=_snapshot(payload.get("expected")),
    )
    if not args.changes:
        raise ProposalRejected("an update must change something")
    return args


def _build_cancel(payload: dict[str, Any]) -> CancelArgs:
    return CancelArgs(
        event_id=_event_id(payload.get("event_id")),
        comment=one_line(payload.get("comment"), limit=MAX_COMMENT, field="comment"),
        expected=_snapshot(payload.get("expected")),
    )


def _build_response(payload: dict[str, Any], response: str) -> ResponseArgs:
    return ResponseArgs(
        event_id=_event_id(payload.get("event_id")),
        response=response,
        comment=one_line(payload.get("comment"), limit=MAX_COMMENT, field="comment"),
        expected=_snapshot(payload.get("expected")),
    )


_BUILDERS: dict[Action, Callable[[dict[str, Any]], Args]] = {
    Action.CREATE: _build_create,
    Action.UPDATE: _build_update,
    Action.CANCEL: _build_cancel,
    Action.ACCEPT: lambda payload: _build_response(payload, "accept"),
    Action.TENTATIVE: lambda payload: _build_response(payload, "tentative"),
    Action.DECLINE: lambda payload: _build_response(payload, "decline"),
}


def build(action: Action, payload: dict[str, Any] | None) -> Args:
    """Validate raw arguments into the type for ``action``.

    Called twice per proposal: once when it is raised, and again at apply time
    from what was stored. The second call is not redundant -- it means a row
    edited in the database between approval and application still has to pass
    every rule, and the validated object the write uses is built from the
    stored bytes rather than from anything held in memory.
    """
    if not isinstance(payload, dict):
        raise ProposalRejected("arguments must be an object")
    unknown = set(payload) & FORBIDDEN_FIELDS
    if unknown:
        raise ProposalRejected(
            f"{', '.join(sorted(unknown))} would select more than one event"
        )
    return _BUILDERS[action](payload)


def canonical_json(payload: dict[str, Any]) -> str:
    """Byte-stable JSON, so the same arguments always hash the same."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _assert_no_predicate_fields() -> None:
    """Fail at import if an argument type grows a way to name a set of events."""
    for kind in (CreateArgs, UpdateArgs, CancelArgs, ResponseArgs):
        offending = {f.name for f in fields(kind)} & FORBIDDEN_FIELDS
        if offending:
            raise AssertionError(
                f"{kind.__name__} declares {sorted(offending)}, which would let one "
                "approval reach more than one event. See calendar/args.py."
            )


_assert_no_predicate_fields()

# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What the user is shown before a calendar change happens.

Rendered by this module from validated arguments, and never by the model. The
distinction is the whole point of the confirmation gate: if the preview were
the model's own description of what it intends to do, approving it would
confirm a *claim* rather than an *action*, and the two can differ for exactly
the reason the gate exists.

So nothing here takes prose as input. Every line is a label this module chose,
paired with a value read off a ``CreateArgs`` / ``UpdateArgs`` / ``CancelArgs``
-- the same object the write will use, not a copy of it.

``notifies`` gets its own field because it is the part people skim past. A
calendar write is rarely just a calendar write: creating an event sends
invitations, cancelling one sends a cancellation to everybody who was invited,
and both reach outside the company if an external address is on the list. The
blast radius of an approval is the mail it sends, so it is stated in full and
never summarised as a count.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from .args import Args, CancelArgs, CreateArgs, ResponseArgs, UpdateArgs

# Labels are fixed strings in this module so that a preview line can never be
# named by its own content.
LABELS = {
    "subject": "Subject",
    "starts_at": "Starts",
    "ends_at": "Ends",
    "location": "Location",
    "body": "Notes",
}

HEADLINES = {
    "create": "Create a meeting and invite the people below",
    "update": "Change an existing meeting",
    "cancel": "Cancel a meeting and notify everyone invited",
    "accept": "Accept an invitation and notify its organizer",
    "tentative": "Tentatively accept an invitation and notify its organizer",
    "decline": "Decline an invitation and notify its organizer",
}


def local(moment: datetime, tz: str) -> str:
    """Format an instant in the user's timezone.

    Stored times are UTC; a preview in UTC is one the user has to convert in
    their head, which is how a 9am meeting gets approved for 2am.
    """
    try:
        zone = ZoneInfo(tz)
    except Exception:  # a bad tz must not block an approval
        zone = ZoneInfo("UTC")
    return moment.astimezone(zone).strftime("%a %d %b %Y, %H:%M %Z")


def _duration(start: datetime, end: datetime) -> str:
    minutes = int((end - start).total_seconds() // 60)
    hours, rest = divmod(minutes, 60)
    if hours and rest:
        return f"{hours}h {rest}m"
    return f"{hours}h" if hours else f"{rest}m"


def _domain(address: str) -> str:
    return address.partition("@")[2].lower()


@dataclass(frozen=True, slots=True)
class Preview:
    """The approval surface. Everything here came from validated arguments."""

    action: str
    headline: str
    lines: tuple[tuple[str, str], ...]
    notifies: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "headline": self.headline,
            "lines": [list(pair) for pair in self.lines],
            "notifies": list(self.notifies),
            "warnings": list(self.warnings),
        }

    def render(self) -> str:
        width = max((len(label) for label, _ in self.lines), default=0)
        out = [self.headline, ""]
        out += [f"  {label:<{width}}  {value}" for label, value in self.lines]
        out += ["", f"  Notifies {len(self.notifies)}: " + (
            ", ".join(self.notifies) if self.notifies else "nobody"
        )]
        out += [f"  ! {warning}" for warning in self.warnings]
        return "\n".join(out)


def _external(addresses: tuple[str, ...], me: str) -> tuple[str, ...]:
    home = _domain(me)
    return tuple(a for a in addresses if home and _domain(a) != home)


def _create_preview(args: CreateArgs, *, tz: str, me: str) -> Preview:
    lines = [
        (LABELS["subject"], args.subject),
        (
            LABELS["starts_at"],
            f"{local(args.starts_at, tz)}  "
            f"({_duration(args.starts_at, args.ends_at)})",
        ),
        (LABELS["ends_at"], local(args.ends_at, tz)),
    ]
    if args.location:
        lines.append((LABELS["location"], args.location))
    if args.body:
        lines.append((LABELS["body"], _elide(args.body)))

    warnings = []
    if outside := _external(args.attendees, me):
        warnings.append(
            f"{len(outside)} recipient(s) outside your organisation: {', '.join(outside)}"
        )
    if not args.attendees:
        warnings.append("No attendees -- this blocks time on your own calendar only.")
        if args.overlaps:
            names = ", ".join(title for _, title in args.overlaps)
            warnings.append(f"Overlaps {names}. Approve to book this time anyway.")
    return Preview(
        action="create",
        headline=HEADLINES["create"],
        lines=tuple(lines),
        notifies=args.attendees,
        warnings=tuple(warnings),
    )


def _update_preview(
    args: UpdateArgs, *, tz: str, me: str, current: Mapping[str, Any]
) -> Preview:
    """A diff, not a restatement.

    ``current`` comes from the stored calendar item -- something the user has
    already been shown in a briefing -- so the "from" side of every change is
    data they have seen rather than anything the model supplied.
    """
    lines: list[tuple[str, str]] = [
        (LABELS["subject"], str(current.get("subject") or "(unknown event)"))
    ]
    if (existing := current.get("starts_at")) is not None:
        lines.append((LABELS["starts_at"], local(existing, tz)))

    for name in args.changes:
        value = getattr(args, name)
        shown = local(value, tz) if isinstance(value, datetime) else _elide(str(value))
        was = current.get(name)
        was_shown = local(was, tz) if isinstance(was, datetime) else str(was or "")
        label = f"{LABELS[name]} ->"
        lines.append((label, f"{was_shown}  =>  {shown}" if was_shown else shown))

    attendees = tuple(current.get("attendees") or ())
    warnings = ["Everyone invited is notified of the change."] if attendees else []
    if outside := _external(attendees, me):
        warnings.append(f"{len(outside)} of them are outside your organisation.")
    return Preview(
        action="update",
        headline=HEADLINES["update"],
        lines=tuple(lines),
        notifies=attendees,
        warnings=tuple(warnings),
    )


def _cancel_preview(
    args: CancelArgs, *, tz: str, me: str, current: Mapping[str, Any]
) -> Preview:
    lines = [(LABELS["subject"], str(current.get("subject") or "(unknown event)"))]
    if (existing := current.get("starts_at")) is not None:
        lines.append((LABELS["starts_at"], local(existing, tz)))
    if args.comment:
        lines.append(("Message", args.comment))

    attendees = tuple(current.get("attendees") or ())
    warnings = ["A cancellation cannot be undone; the meeting must be recreated."]
    if outside := _external(attendees, me):
        warnings.append(f"{len(outside)} recipient(s) outside your organisation.")
    return Preview(
        action="cancel",
        headline=HEADLINES["cancel"],
        lines=tuple(lines),
        notifies=attendees,
        warnings=tuple(warnings),
    )


def _response_preview(
    args: ResponseArgs, *, tz: str, current: Mapping[str, Any]
) -> Preview:
    lines = [(LABELS["subject"], str(current.get("subject") or "(unknown event)"))]
    if (existing := current.get("starts_at")) is not None:
        lines.append((LABELS["starts_at"], local(existing, tz)))
    if args.comment:
        lines.append(("Message", args.comment))
    organizer = str(current.get("organizer") or "")
    return Preview(
        action=args.response,
        headline=HEADLINES[args.response],
        lines=tuple(lines),
        notifies=(organizer,) if organizer else (),
        warnings=("Your response will be sent to the organizer.",),
    )


def _elide(text: str, limit: int = 240) -> str:
    """One line for display. The full text is in ``args_json`` either way."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else f"{flat[: limit - 1]}…"


def build_preview(
    args: Args, *, tz: str, me: str, current: Mapping[str, Any] | None = None
) -> Preview:
    if isinstance(args, CreateArgs):
        return _create_preview(args, tz=tz, me=me)
    if isinstance(args, UpdateArgs):
        return _update_preview(args, tz=tz, me=me, current=current or {})
    if isinstance(args, CancelArgs):
        return _cancel_preview(args, tz=tz, me=me, current=current or {})
    return _response_preview(args, tz=tz, current=current or {})

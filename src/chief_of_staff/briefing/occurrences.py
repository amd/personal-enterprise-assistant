# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Evidence-only identity for independent weekly timesheet requests.

Most conversation threads represent one task forever. Timesheets are a narrow
exception: the same reminder thread can ask for a distinct week of work. This
module recognizes only an explicit period written in source evidence. It never
uses model-generated candidate text or an item's timestamp as a stand-in for a
period, because a late reminder must still update its original completed task.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date

from ..connectors.base import Item

_TIMESHEET = re.compile(r"\btimesheet\b", re.IGNORECASE)
_ISO_WEEK = re.compile(r"(?<!\d)(?P<year>\d{4})-W(?P<week>\d{2})(?!\d)", re.IGNORECASE)
_WEEK_OF = re.compile(
    r"\bweek\s+(?:of|starting|beginning)\s+(?:the\s+)?(?P<date>\d{4}-\d{2}-\d{2})\b",
    re.IGNORECASE,
)
_WEEK_RANGE = re.compile(
    r"(?<!\d)(?P<start>\d{4}-\d{2}-\d{2})\s*(?:to|through|[-\u2013\u2014])\s*"
    r"(?P<end>\d{4}-\d{2}-\d{2})(?!\d)",
    re.IGNORECASE,
)


def timesheet_week_from_text(title: str, body: str) -> str | None:
    """Return one explicit ISO week from a timesheet source, if unambiguous.

    A calendar timestamp alone is deliberately insufficient. The source must
    say ``timesheet`` and name either an ISO week, a Monday ``week of`` date,
    or a Monday-through-Sunday ISO date range. Multiple different periods are
    ambiguous, so callers keep the ordinary thread identity.
    """
    text = f"{title}\n{body}"
    if not _TIMESHEET.search(text):
        return None

    weeks = {
        week
        for week in (
            *_iso_weeks(text),
            *_week_of_dates(text),
            *_week_ranges(text),
        )
        if week is not None
    }
    return next(iter(weeks)) if len(weeks) == 1 else None


def timesheet_week(items: Sequence[Item]) -> str | None:
    """Return a shared explicit timesheet week for an evidence cluster.

    A cluster containing evidence for more than one week has no safe single
    occurrence. Keeping its original task key is preferable to inventing a
    task per message.
    """
    weeks = {
        week
        for item in items
        if (week := timesheet_week_from_text(item.title, item.body)) is not None
    }
    return next(iter(weeks)) if len(weeks) == 1 else None


def timesheet_week_groups(items: Sequence[Item]) -> dict[str, tuple[Item, ...]] | None:
    """Safely split one thread when every item names a different work week.

    This is for a fetch that contains several explicit weekly reminders from
    the same source thread. A message with no explicit period makes the whole
    cluster unsafe to split, rather than becoming a speculative extra task.
    """
    grouped: dict[str, list[Item]] = {}
    for item in items:
        week = timesheet_week_from_text(item.title, item.body)
        if week is None:
            return None
        grouped.setdefault(week, []).append(item)
    if len(grouped) < 2:
        return None
    return {week: tuple(grouped[week]) for week in sorted(grouped)}


def cluster_for_timesheet_week(
    cluster_key: str, week: str | None, legacy_week: str | None
) -> str:
    """Choose a stable cluster key without changing the first task's key.

    ``legacy_week`` comes only from evidence linked to the original cluster's
    existing task. A replay for that week keeps the old cluster, including its
    completed status. A later explicit week gets one deterministic suffix;
    repeated extraction of that later week therefore reaches the same task.
    """
    if week is None or legacy_week is None or week == legacy_week:
        return cluster_key
    return f"{cluster_key}:week:{week}"


def _iso_weeks(text: str) -> tuple[str | None, ...]:
    return tuple(
        _week_from_iso(match.group("year"), match.group("week"))
        for match in _ISO_WEEK.finditer(text)
    )


def _week_of_dates(text: str) -> tuple[str | None, ...]:
    dates = (_date(match.group("date")) for match in _WEEK_OF.finditer(text))
    return tuple(_week_from_monday(value) for value in dates)


def _week_ranges(text: str) -> tuple[str | None, ...]:
    ranges = (
        (_date(match.group("start")), _date(match.group("end")))
        for match in _WEEK_RANGE.finditer(text)
    )
    return tuple(_week_from_range(start, end) for start, end in ranges)


def _week_from_iso(year: str, week: str) -> str | None:
    try:
        monday = date.fromisocalendar(int(year), int(week), 1)
    except ValueError:
        return None
    return _format_week(monday)


def _week_from_monday(value: date | None) -> str | None:
    return _format_week(value) if value is not None and value.weekday() == 0 else None


def _week_from_range(start: date | None, end: date | None) -> str | None:
    if start is None or end is None or start.weekday() != 0 or end.weekday() != 6:
        return None
    if (end - start).days != 6:
        return None
    return _format_week(start)


def _date(value: str) -> date | None:
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _format_week(value: date) -> str:
    year, week, _ = value.isocalendar()
    return f"{year}-W{week:02d}"

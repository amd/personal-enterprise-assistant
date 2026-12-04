# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Timezone-aware time helpers.

Every datetime in this application is aware. Ruff's DTZ rules enforce it, because
naive datetimes caused a real bug in the prototype: Graph returns calendar times
in UTC by default, and a bare "14:00" handed to a model gets reported as local,
silently wrong by the offset.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

# The PRD: "covering the last 24 hours (72 hours on Mondays)".
DEFAULT_LOOKBACK_HOURS = 24
MONDAY_LOOKBACK_HOURS = 72

# A catch-up run after a long sleep must not replay the entire backlog.
MAX_LOOKBACK_HOURS = 24 * 14


def utc_now() -> datetime:
    return datetime.now(UTC)


def local_now(tz: str) -> datetime:
    return datetime.now(ZoneInfo(tz))


@dataclass(frozen=True, slots=True)
class Window:
    """The time range a briefing run covers."""

    start: datetime
    end: datetime
    lookback_hours: int
    reason: str  # "default" | "monday" | "catch_up" | "first_run" | "manual"

    @property
    def duration(self) -> timedelta:
        return self.end - self.start


def default_lookback_hours(now_local: datetime) -> int:
    """24h, or 72h on Mondays so the weekend is covered."""
    return MONDAY_LOOKBACK_HOURS if now_local.weekday() == 0 else DEFAULT_LOOKBACK_HOURS


def compute_window(
    tz: str,
    *,
    now: datetime | None = None,
    last_success: datetime | None = None,
) -> Window:
    """The window to fetch.

    Extends back to ``last_success`` when that is further than the nominal
    lookback -- a laptop closed over a long weekend would otherwise silently lose
    everything between the missed run and now, which is the failure mode the
    actboard prior art had.
    """
    end = now or utc_now()
    now_local = end.astimezone(ZoneInfo(tz))

    hours = default_lookback_hours(now_local)
    reason = "monday" if hours == MONDAY_LOOKBACK_HOURS else "default"
    start = end - timedelta(hours=hours)

    if last_success is not None and last_success < start:
        start = last_success
        reason = "catch_up"

    floor = end - timedelta(hours=MAX_LOOKBACK_HOURS)
    if start < floor:
        start = floor

    return Window(
        start=start,
        end=end,
        lookback_hours=int((end - start).total_seconds() // 3600),
        reason=reason,
    )


def first_run_window(window: Window, days: int) -> Window:
    """A deeper window for a source that has never successfully fetched.

    Separate from `extend_back_to`, and deliberately **not** clamped by
    `MAX_LOOKBACK_HOURS`. That ceiling guards *catch-up*: a laptop closed for a
    month must not wake up and replay the entire backlog, because the user has
    already seen most of it. A first run is the opposite situation -- the user
    has seen none of it, and the store is empty -- so the reasoning that
    produced the ceiling does not apply, and borrowing it would cap a fresh
    install at fourteen days for no reason that holds.

    Per *source*, not per run, so a connector configured weeks after the others
    still backfills its own history rather than inheriting a window sized for
    sources that have been running all along.

    Never narrows: a `days` smaller than the nominal lookback leaves the
    nominal one in place, so setting this low cannot quietly make the first
    run shallower than an ordinary one.
    """
    if days <= 0 or window.reason == "manual":
        return window
    start = window.end - timedelta(days=days)
    if start >= window.start:
        return window
    return Window(
        start=start,
        end=window.end,
        lookback_hours=int((window.end - start).total_seconds() // 3600),
        reason="first_run",
    )


def extend_back_to(window: Window, last_success: datetime | None) -> Window:
    """Widen a window so it reaches back to a source's last success.

    Catch-up is *per source*, not per run. If Teams was broken for three days
    while mail kept working, mail should fetch its usual 24 hours and Teams
    should fetch three days -- one shared window would either re-fetch
    everything for everyone or silently lose whatever Teams missed.

    Never narrows: a source that succeeded an hour ago still gets the full
    nominal lookback, because "succeeded" does not mean "saw everything".
    """
    if last_success is None or last_success >= window.start:
        return window

    floor = window.end - timedelta(hours=MAX_LOOKBACK_HOURS)
    start = max(last_success, floor)
    return Window(
        start=start,
        end=window.end,
        lookback_hours=int((window.end - start).total_seconds() // 3600),
        reason="catch_up",
    )


def isoformat(dt: datetime) -> str:
    """UTC ISO-8601 with a trailing Z. The only format written to SQLite."""
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def parse_iso(value: str) -> datetime:
    """Parse an ISO-8601 string, tolerating the trailing Z. Always returns aware."""
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)

# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Window arithmetic -- the Monday bump and catch-up after a missed run."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from chief_of_staff.time_utils import (
    DEFAULT_LOOKBACK_HOURS,
    MAX_LOOKBACK_HOURS,
    MONDAY_LOOKBACK_HOURS,
    compute_window,
    isoformat,
    parse_iso,
)

TZ = "America/Los_Angeles"

# 2026-09-21 is a Monday; 2026-09-23 is a Wednesday. 15:00Z is mid-morning
# Pacific either way, so the local weekday matches the UTC weekday here.
MONDAY = datetime(2026, 9, 21, 15, 0, tzinfo=UTC)
WEDNESDAY = datetime(2026, 9, 23, 15, 0, tzinfo=UTC)


def test_weekday_uses_24h():
    w = compute_window(TZ, now=WEDNESDAY)
    assert w.lookback_hours == DEFAULT_LOOKBACK_HOURS
    assert w.reason == "default"
    assert w.end == WEDNESDAY


def test_monday_covers_the_weekend():
    w = compute_window(TZ, now=MONDAY)
    assert w.lookback_hours == MONDAY_LOOKBACK_HOURS
    assert w.reason == "monday"
    assert w.start == MONDAY - timedelta(hours=72)


def test_recent_success_does_not_shrink_the_window():
    """A run an hour ago must not narrow the window to one hour."""
    recent = WEDNESDAY - timedelta(hours=1)
    w = compute_window(TZ, now=WEDNESDAY, last_success=recent)
    assert w.reason == "default"
    assert w.start == WEDNESDAY - timedelta(hours=DEFAULT_LOOKBACK_HOURS)


def test_missed_run_extends_the_window():
    """The long-weekend case: without this, everything before the nominal
    lookback is silently lost."""
    stale = WEDNESDAY - timedelta(days=5)
    w = compute_window(TZ, now=WEDNESDAY, last_success=stale)
    assert w.reason == "catch_up"
    assert w.start == stale
    assert w.lookback_hours > DEFAULT_LOOKBACK_HOURS


def test_catch_up_is_capped():
    ancient = WEDNESDAY - timedelta(days=365)
    w = compute_window(TZ, now=WEDNESDAY, last_success=ancient)
    assert w.lookback_hours <= MAX_LOOKBACK_HOURS
    assert w.start == WEDNESDAY - timedelta(hours=MAX_LOOKBACK_HOURS)


def test_windows_are_always_aware():
    w = compute_window(TZ, now=WEDNESDAY)
    assert w.start.tzinfo is not None
    assert w.end.tzinfo is not None


def test_iso_roundtrip_preserves_instant():
    assert parse_iso(isoformat(WEDNESDAY)) == WEDNESDAY


def test_parse_iso_assumes_utc_when_naive():
    assert parse_iso("2026-09-23T15:00:00").tzinfo is not None

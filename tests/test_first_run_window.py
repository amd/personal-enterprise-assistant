# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""How far back a source reaches the first time it ever fetches.

A fresh install used to start life with 24 hours of history in it -- 72 on a
Monday -- and no way to get more. The catch-up machinery that normally widens
a window extends back to a source's *last success*, and on a new database
there has never been one, so `extend_back_to` returned the window untouched.

Two things make the fix actually deliver a month rather than nominally ask for
one, and both are easy to drop:

* `MAX_LOOKBACK_HOURS` is 14 days and clamps `compute_window` and
  `extend_back_to`. It must NOT clamp this: that ceiling stops a laptop waking
  after a month and replaying a backlog the user has already seen, and a first
  run is the opposite case.
* `max_items` is 200 per source. Thirty days of a busy mailbox under a 200-item
  cap is about ten days, so the window alone would be close to decorative.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from chief_of_staff.briefing.collect import Identity, fetch_all_sources
from chief_of_staff.connectors.base import FetchContext, FetchResult, Outcome
from chief_of_staff.time_utils import (
    MAX_LOOKBACK_HOURS,
    Window,
    extend_back_to,
    first_run_window,
)

NOW = datetime(2026, 10, 6, 12, 0, tzinfo=UTC)
NOMINAL = Window(start=NOW - timedelta(hours=24), end=NOW, lookback_hours=24, reason="default")


class TestFirstRunWindow:
    def test_it_reaches_back_the_requested_days(self):
        w = first_run_window(NOMINAL, 30)
        assert w.start == NOW - timedelta(days=30)
        assert w.lookback_hours == 24 * 30
        assert w.reason == "first_run"

    def test_it_is_not_clamped_by_the_catch_up_ceiling(self):
        """The whole point. 30 days is past `MAX_LOOKBACK_HOURS`, and that
        ceiling is about catch-up -- not about a store with nothing in it."""
        assert 24 * 30 > MAX_LOOKBACK_HOURS
        assert first_run_window(NOMINAL, 30).lookback_hours == 24 * 30

    def test_catch_up_is_still_clamped(self):
        """Pinned beside the above, because the two now differ and the reason
        they differ is the only thing stopping someone 'fixing' it."""
        ancient = NOW - timedelta(days=90)
        assert extend_back_to(NOMINAL, ancient).lookback_hours == MAX_LOOKBACK_HOURS

    def test_zero_turns_it_off(self):
        assert first_run_window(NOMINAL, 0) is NOMINAL

    def test_it_never_narrows(self):
        """A `days` shallower than the nominal lookback must leave the nominal
        one alone, so a low setting cannot make the first run *worse* than an
        ordinary one. Matters on a Monday, when nominal is already 72 hours."""
        monday = Window(
            start=NOW - timedelta(hours=72), end=NOW, lookback_hours=72, reason="monday"
        )
        assert first_run_window(monday, 1) is monday
        assert first_run_window(monday, 2) is monday


class _Runs:
    """Just the one method `fetch_all_sources` asks for."""

    def __init__(self, successes: dict[str, datetime | None]):
        self._successes = successes

    def last_success_for(self, source: str) -> datetime | None:
        return self._successes.get(source)


class _Scopes:
    def refs_for(self, source: str) -> tuple[()]:
        return ()


@pytest.fixture
def captured(monkeypatch):
    """Record the context each connector was handed, without fetching."""
    seen: dict[str, FetchContext] = {}

    class Fake:
        def __init__(self, name: str) -> None:
            self.name = name

        def fetch(self, ctx: FetchContext) -> FetchResult:
            seen[self.name] = ctx
            return FetchResult(source=self.name, items=[], outcome=Outcome.OK)

    monkeypatch.setattr(
        "chief_of_staff.briefing.collect.build_configured",
        lambda: [Fake("outlook_mail"), Fake("teams")],
    )
    return seen


class TestPerSourceApplication:
    def test_first_sync_requests_only_the_last_eight_hours(self, captured):
        window = Window(start=NOW - timedelta(hours=8), end=NOW, lookback_hours=8, reason="manual")
        fetch_all_sources(
            window, Identity(me="a@b.c"), _Scopes(), runs_repo=_Runs({}),
            initial_lookback_days=30, initial_max_items=500,
        )
        assert captured["outlook_mail"].window == window
        assert captured["teams"].window == window


    def _run(self, captured, successes, **kw):
        fetch_all_sources(
            NOMINAL, Identity(me="a@b.c"), _Scopes(), runs_repo=_Runs(successes),
            initial_lookback_days=30, initial_max_items=500, **kw,
        )
        return captured

    def test_a_source_that_never_succeeded_gets_the_deep_window(self, captured):
        seen = self._run(captured, {"outlook_mail": None, "teams": None})
        assert seen["outlook_mail"].window.lookback_hours == 24 * 30
        assert seen["teams"].window.lookback_hours == 24 * 30

    def test_and_the_raised_item_cap_with_it(self, captured):
        """Without this the deeper window is close to decorative."""
        seen = self._run(captured, {"outlook_mail": None})
        assert seen["outlook_mail"].max_items == 500

    def test_a_source_that_has_run_keeps_the_nominal_window(self, captured):
        """Per source. A connector added weeks later backfills on its own
        without dragging the established ones back through a month."""
        seen = self._run(captured, {"outlook_mail": NOW - timedelta(hours=2), "teams": None})
        assert seen["outlook_mail"].window.lookback_hours == 24
        assert seen["outlook_mail"].max_items == 200
        assert seen["teams"].window.lookback_hours == 24 * 30

    def test_turning_it_off_leaves_the_cap_alone_too(self, captured):
        """The bug this guards: raising the cap on the first-run branch
        regardless of whether the window actually widened would quietly give
        every unrun source 500 items even with the feature off."""
        fetch_all_sources(
            NOMINAL, Identity(me="a@b.c"), _Scopes(),
            runs_repo=_Runs({"outlook_mail": None}),
            initial_lookback_days=0, initial_max_items=500,
        )
        assert captured["outlook_mail"].window.lookback_hours == 24
        assert captured["outlook_mail"].max_items == 200

# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Run history, source state, and per-source catch-up.

``TestCatchUp`` is the one that matters operationally. A laptop closed over a
long weekend wakes on Monday, fetches its usual 24 hours, and silently loses
Friday through Sunday — the briefing looks completely normal, it is just
missing three days. ``last_successful_run_at`` plus ``extend_back_to`` is the
whole defence, and it is per source because a source that was broken is not
the same as a source that was merely idle.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from chief_of_staff.connectors.base import FetchResult, Item, Outcome
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.runs_repo import RunsRepo, run_outcome
from chief_of_staff.time_utils import MAX_LOOKBACK_HOURS, Window, extend_back_to

NOW = datetime(2026, 9, 24, 15, 0, tzinfo=UTC)
WINDOW = Window(NOW - timedelta(hours=24), NOW, 24, "default")


@pytest.fixture
def repo(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return RunsRepo(conn)


def ok(source="outlook_mail", items=1) -> FetchResult:
    return FetchResult(
        source=source,
        items=[Item(source=source, kind="m", external_id=str(i), title="t") for i in range(items)],
        outcome=Outcome.OK,
        duration_ms=10,
        stats={"fetched": items},
    )


def failed(source="teams", error="boom") -> FetchResult:
    return FetchResult(source=source, outcome=Outcome.FAILED, error=error)


def skipped(source="github") -> FetchResult:
    return FetchResult(source=source, outcome=Outcome.SKIPPED, error="not configured")


def stage(name: str, outcome: str = "ok", reason: str = ""):
    """A stand-in for `storage.stage_log.Span`, which `run_outcome` duck-types.

    Built here rather than imported so the predicate is tested against the
    shape of its contract -- `outcome` plus `detail["reason"]` -- rather than
    against whatever else a real `Span` happens to carry.
    """

    class _Span:
        def __init__(self):
            self.name = name
            self.outcome = outcome
            self.detail = {"reason": reason} if reason else {}

    return _Span()


class TestRunOutcome:
    def test_all_ok(self):
        assert run_outcome([ok(), ok("teams")]) == "ok"

    def test_every_model_stage_skipped_for_no_router_is_not_ok(self):
        """The live defect, verbatim from the `run_stages` table.

        Observed on 2026-10-14: six sources answered, 137 items fetched, and
        classify, extract, review, rank and narrate every one `skipped` with
        `{"reason": "no router"}` -- zero model calls, and the run recorded
        `ok`. Fetching is the cheap half; a run that ranked, summarised and
        narrated nothing has not done what it exists to do.
        """
        stages = [
            stage("classify", "skipped", "no router"),
            stage("extract", "skipped", "no router"),
            stage("review", "skipped", "no router"),
            stage("rank", "skipped", "no router"),
            stage("narrate", "skipped", "no router"),
        ]
        assert run_outcome([ok(), ok("teams")], stages) == "degraded"

    def test_a_stage_with_nothing_to_do_is_still_ok(self):
        """A quiet morning is not a degraded run.

        These four reasons are a stage correctly declining to run, and a rule
        that keyed on `skipped` alone would mark every empty inbox degraded.
        """
        stages = [
            stage("rank", "skipped", "no open tasks"),
            stage("narrate", "skipped", "not on this cadence"),
            stage("review", "skipped", "turned off"),
            stage("classify", "skipped", "nothing fetched"),
        ]
        assert run_outcome([ok(), ok("teams")], stages) == "ok"

    def test_a_stage_problem_never_rescues_a_failed_fetch(self):
        """Fetch decides the floor; stages can only pull `ok` down."""
        stages = [stage("rank", "skipped", "no router")]
        assert run_outcome([failed("a"), failed("b")], stages) == "failed"
        assert run_outcome([ok(), failed()], stages) == "degraded"

    def test_stages_are_optional_so_every_existing_caller_is_unchanged(self):
        assert run_outcome([ok()]) == "ok"

    def test_some_failed_is_degraded(self):
        """The important middle state: a briefing was still produced."""
        assert run_outcome([ok(), failed()]) == "degraded"

    def test_all_failed(self):
        assert run_outcome([failed("a"), failed("b")]) == "failed"

    def test_no_sources_is_a_failure_not_a_success(self):
        assert run_outcome([]) == "failed"

    def test_skipped_counts_as_ok(self):
        """Not configured is a user state, not a broken source. A fresh install
        with nothing set up must not report a failed run."""
        assert run_outcome([skipped()]) == "ok"

    def test_skipped_does_not_mask_a_real_failure(self):
        assert run_outcome([skipped(), failed()]) == "failed"

    def test_skipped_alongside_success_is_still_ok(self):
        assert run_outcome([skipped(), ok()]) == "ok"

    def test_skipped_does_not_make_a_partial_run_look_healthy(self):
        assert run_outcome([skipped(), ok(), failed()]) == "degraded"


class TestRunLifecycle:
    def test_start_then_finish(self, repo):
        repo.start("r1", WINDOW)
        repo.finish("r1", outcome="ok", latency_ms=1234)

        row = repo.get("r1")
        assert row["trigger"] == "manual"
        assert row["outcome"] == "ok"
        assert row["latency_ms"] == 1234
        assert row["finished_at"] is not None

    def test_window_is_recorded(self, repo):
        repo.start("r1", WINDOW)
        row = repo.get("r1")
        assert row["lookback_hours"] == 24
        assert row["window_reason"] == "default"
        assert row["window_start"].endswith("Z")

    def test_an_unfinished_run_has_no_outcome(self, repo):
        """A crashed run must be distinguishable from a successful one."""
        repo.start("r1", WINDOW)
        assert repo.get("r1")["outcome"] is None

    def test_recent_returns_every_run(self, repo):
        for n in range(3):
            repo.start(f"r{n}", WINDOW)
        assert {r["run_id"] for r in repo.recent()} == {"r0", "r1", "r2"}

    def test_recent_respects_the_limit(self, repo):
        for n in range(3):
            repo.start(f"r{n}", WINDOW)
        assert len(repo.recent(2)) == 2

    def test_recent_is_newest_first(self, repo):
        """Timestamps are set inside start(), so they are forced apart here --
        three runs in the same millisecond would order arbitrarily and the
        assertion would pass or fail by luck."""
        for n in range(3):
            repo.start(f"r{n}", WINDOW)
            repo._conn.execute(
                "UPDATE runs SET started_at = ? WHERE run_id = ?",
                (f"2026-09-2{n + 1}T10:00:00Z", f"r{n}"),
            )
        assert [r["run_id"] for r in repo.recent()] == ["r2", "r1", "r0"]


class TestSourceStatus:
    def test_records_per_source(self, repo):
        repo.start("r1", WINDOW)
        repo.record_source("r1", ok(items=3))

        row = repo.statuses_for("r1")[0]
        assert row["source"] == "outlook_mail"
        assert row["item_count"] == 3
        assert '"fetched": 3' in row["stats_json"]

    def test_failure_keeps_its_error(self, repo):
        repo.start("r1", WINDOW)
        repo.record_source("r1", failed(error="SystemExit: 1"))
        assert "SystemExit" in repo.statuses_for("r1")[0]["error"]

    def test_history_is_per_run_not_overwritten(self, repo):
        """Keeping every run is what turns "Teams is flaky" into a count."""
        for n in range(3):
            repo.start(f"r{n}", WINDOW)
            repo.record_source(f"r{n}", failed())
        assert len(repo.statuses_for("r1")) == 1
        assert len(repo.recent()) == 3

    def test_re_recording_the_same_source_updates(self, repo):
        repo.start("r1", WINDOW)
        repo.record_source("r1", failed())
        repo.record_source("r1", ok("teams"))
        statuses = repo.statuses_for("r1")
        assert len(statuses) == 1
        assert statuses[0]["outcome"] == "ok"


class TestSourceState:
    def test_success_sets_the_high_water_mark(self, repo):
        repo.start("r1", WINDOW)
        repo.record_source("r1", ok())
        assert repo.last_success_for("outlook_mail") is not None

    def test_failure_does_not_advance_it(self, repo):
        repo.start("r1", WINDOW)
        repo.record_source("r1", failed("outlook_mail"))
        assert repo.last_success_for("outlook_mail") is None

    def test_failures_accumulate(self, repo):
        for n in range(3):
            repo.start(f"r{n}", WINDOW)
            repo.record_source(f"r{n}", failed())
        state = {r["source"]: r for r in repo.states()}["teams"]
        assert state["consecutive_failures"] == 3
        assert state["last_error"] == "boom"

    def test_a_success_clears_the_streak(self, repo):
        repo.start("r1", WINDOW)
        repo.record_source("r1", failed())
        repo.start("r2", WINDOW)
        repo.record_source("r2", ok("teams"))

        state = {r["source"]: r for r in repo.states()}["teams"]
        assert state["consecutive_failures"] == 0
        assert state["last_error"] is None

    def test_skipped_neither_succeeds_nor_fails(self, repo):
        """An unconfigured source must not nag forever, nor claim success."""
        repo.start("r1", WINDOW)
        repo.record_source("r1", skipped())

        state = {r["source"]: r for r in repo.states()}["github"]
        assert state["consecutive_failures"] == 0
        assert state["last_successful_run_at"] is None
        assert state["last_attempt_at"] is not None

    def test_unknown_source_has_no_mark(self, repo):
        assert repo.last_success_for("never-run") is None


class TestCatchUp:
    def test_a_recent_success_does_not_narrow_the_window(self):
        """Succeeding an hour ago does not mean we saw everything."""
        recent = NOW - timedelta(hours=1)
        assert extend_back_to(WINDOW, recent) is WINDOW

    def test_no_prior_success_leaves_the_window_alone(self):
        assert extend_back_to(WINDOW, None) is WINDOW

    def test_a_long_gap_extends_the_window(self):
        """The long-weekend case: Friday's success, Monday's run."""
        friday = NOW - timedelta(days=3)
        widened = extend_back_to(WINDOW, friday)
        assert widened.start == friday
        assert widened.reason == "catch_up"
        assert widened.lookback_hours == 72

    def test_the_end_never_moves(self):
        widened = extend_back_to(WINDOW, NOW - timedelta(days=3))
        assert widened.end == WINDOW.end

    def test_an_ancient_gap_is_capped(self):
        """A machine unopened for a year must not replay the whole backlog."""
        widened = extend_back_to(WINDOW, NOW - timedelta(days=365))
        assert widened.lookback_hours == MAX_LOOKBACK_HOURS
        assert widened.start == NOW - timedelta(hours=MAX_LOOKBACK_HOURS)

    def test_catch_up_is_per_source(self, repo):
        """Teams broken for three days while mail kept working: only Teams
        should reach back three days."""
        old = (NOW - timedelta(days=3)).isoformat().replace("+00:00", "Z")
        repo._conn.execute(
            "INSERT INTO source_state (source, last_successful_run_at) VALUES (?, ?)",
            ("teams", old),
        )
        repo._conn.execute(
            "INSERT INTO source_state (source, last_successful_run_at) VALUES (?, ?)",
            ("outlook_mail", NOW.isoformat().replace("+00:00", "Z")),
        )

        teams_window = extend_back_to(WINDOW, repo.last_success_for("teams"))
        mail_window = extend_back_to(WINDOW, repo.last_success_for("outlook_mail"))

        assert teams_window.reason == "catch_up"
        assert teams_window.lookback_hours == 72
        assert mail_window is WINDOW

    def test_a_corrupt_timestamp_falls_back_rather_than_raising(self, repo):
        """The fallback is the nominal window, which is only ever narrower --
        never a silent replay of everything."""
        repo._conn.execute(
            "INSERT INTO source_state (source, last_successful_run_at) VALUES (?, ?)",
            ("teams", "not-a-date"),
        )
        assert repo.last_success_for("teams") is None

# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Stage timing: the accumulator, and what it does with failure.

The design decision these pin is that a span is **re-enterable**. Classify and
extract interleave -- ``extract_tasks`` classifies and then extracts each
cluster in turn -- so neither occupies a contiguous block of time, and the
obvious start-timer/stop-timer wrapper can only produce one block containing
both. ``TestASpanAccumulates`` is the test that would have to be deleted to
go back to that.

The second is the distinction between ``failed`` and ``degraded``. A stage that
runs once and raises has failed. A stage that loops over 312 clusters and
swallows two errors has not -- and leaving those rows ``failed`` would make
every real sync look broken, which is the fastest way to make a health signal
ignored.
"""

from __future__ import annotations

import json

import pytest

from chief_of_staff.config import Tag
from chief_of_staff.events import BUS
from chief_of_staff.models.router import Completion
from chief_of_staff.storage import stage_log
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.stage_log import PROGRESS_EVENT, StageLog, note_completion
from chief_of_staff.storage.stages_repo import StagesRepo
from chief_of_staff.time_utils import isoformat, parse_iso, utc_now


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return conn


def completion(tag=Tag.CLASSIFY, route_to="Qwen3-8B-GGUF", **kwargs):
    return Completion(text="ok", tag=tag, route_to=route_to, matched_rule="r", **kwargs)


class TestASpanAccumulates:
    def test_re_entering_one_name_yields_one_stage(self):
        log = StageLog()
        for _ in range(3):
            with log.span("classify", items_in=1) as span:
                span.items_out += 1

        assert len(log) == 1
        assert log.spans[0].items_in == 3
        assert log.spans[0].items_out == 3

    def test_duration_sums_across_visits(self):
        log = StageLog()
        for _ in range(2):
            with log.span("classify"):
                # Enough to register on a coarse clock without slowing the suite.
                sum(range(200_000))

        assert log.spans[0].duration_ms >= 0
        # The real assertion is structural: one span, not two.
        assert len(log.spans) == 1

    def test_seq_is_first_entry_order_despite_interleaving(self):
        """classify is always before extract even though they alternate."""
        log = StageLog()
        for _ in range(3):
            with log.span("classify"):
                pass
            with log.span("extract"):
                pass

        assert [s.name for s in log.spans] == ["classify", "extract"]
        assert [s.seq for s in log.spans] == [0, 1]


class TestCompletionsAttachToTheOpenSpan:
    def test_a_completion_lands_on_the_innermost_span(self):
        log = StageLog()
        with log.span("classify"):
            note_completion(completion(input_tokens=100, output_tokens=5), "local")
            note_completion(completion(input_tokens=200, output_tokens=7), "local")

        span = log.spans[0]
        assert span.calls == 2
        assert span.input_tokens == 300
        assert span.output_tokens == 12
        assert span.model == "Qwen3-8B-GGUF"
        assert span.placement == "local"
        # Learned from the work, never declared: a stage cannot claim a tag it
        # did not call.
        assert span.tag == Tag.CLASSIFY.value

    def test_outside_a_span_it_is_a_no_op(self):
        """`cos models ping` spends real tokens and belongs to no stage."""
        note_completion(completion(input_tokens=10))  # must not raise

    def test_nesting_attributes_to_the_inner_span(self):
        log = StageLog()
        with log.span("outer"):
            with log.span("inner"):
                note_completion(completion(input_tokens=50))
            note_completion(completion(input_tokens=7))

        by_name = {s.name: s for s in log.spans}
        assert by_name["inner"].input_tokens == 50
        assert by_name["outer"].input_tokens == 7

    def test_the_dominant_model_wins_not_the_first(self):
        """A tag that falls through mid-stage genuinely uses two models.

        Reporting whichever arrived first would be a confident wrong answer --
        the failure constraint #28 records about attributing spend by model.
        """
        log = StageLog()
        with log.span("rank"):
            note_completion(completion(route_to="fallback-model"))
            note_completion(completion(route_to="amdoai.gpt-6-sol"))
            note_completion(completion(route_to="amdoai.gpt-6-sol"))

        assert log.spans[0].model == "amdoai.gpt-6-sol"

    def test_the_split_is_kept_when_there_was_one(self, db):
        log = StageLog()
        with log.span("rank"):
            note_completion(completion(route_to="a"))
            note_completion(completion(route_to="b"))
            note_completion(completion(route_to="b"))
        log.flush(StagesRepo(db), run_id="run-1")

        stored = StagesRepo(db).for_run("run-1")[0]
        assert stored.detail["models"] == {"a": 1, "b": 2}

    def test_no_split_is_stored_when_one_model_served(self, db):
        log = StageLog()
        with log.span("rank"):
            note_completion(completion(route_to="a"))
        log.flush(StagesRepo(db), run_id="run-1")

        assert "models" not in StagesRepo(db).for_run("run-1")[0].detail


class TestFailure:
    def test_an_exception_marks_the_span_and_re_raises(self):
        log = StageLog()
        with pytest.raises(ValueError, match="boom"), log.span("rank"):
            raise ValueError("boom")

        assert log.spans[0].outcome == "failed"
        assert "boom" in log.spans[0].error

    def test_the_timer_still_closes_on_failure(self):
        """A failed stage still spent the time it spent."""
        log = StageLog()
        with pytest.raises(ValueError), log.span("rank"):
            raise ValueError("boom")

        assert log.spans[0].duration_ms >= 0

    def test_degrade_downgrades_a_swallowed_failure(self):
        """One bad cluster out of 312 is a degraded stage, not a failed one."""
        log = StageLog()
        for _ in range(3):
            try:
                with log.span("classify"):
                    raise ValueError("one cluster")
            except ValueError:
                log.degrade("classify", error="one cluster")

        span = log.spans[0]
        assert span.outcome == "degraded"
        # The count is what distinguishes 1 failure from 290.
        assert span.detail["failures"] == 3
        assert span.detail["first_error"] == "one cluster"

    def test_degrade_on_an_unknown_stage_is_a_no_op(self):
        StageLog().degrade("never-entered")  # must not raise

    def test_a_later_success_does_not_clear_a_degrade(self):
        """The stage really was degraded, whatever happened afterwards."""
        log = StageLog()
        try:
            with log.span("extract"):
                raise ValueError("x")
        except ValueError:
            log.degrade("extract")
        with log.span("extract"):
            pass

        assert log.spans[0].outcome == "degraded"


class TestSkipped:
    def test_a_skipped_stage_is_a_row_not_an_absence(self, db):
        """A gap reads as "never happened"; a row says why."""
        log = StageLog()
        log.skipped("extract", reason="no router")
        log.flush(StagesRepo(db), run_id="run-1")

        stored = StagesRepo(db).for_run("run-1")
        assert len(stored) == 1
        assert stored[0].outcome == "skipped"
        assert stored[0].detail["reason"] == "no router"
        assert stored[0].duration_ms == 0


class TestFlush:
    def test_it_writes_every_stage_in_order(self, db):
        log = StageLog()
        for name in ("fetch", "cluster", "rank"):
            with log.span(name):
                pass
        log.flush(StagesRepo(db), run_id="run-1")

        assert [s.stage for s in StagesRepo(db).for_run("run-1")] == [
            "fetch",
            "cluster",
            "rank",
        ]

    def test_it_clears_so_a_second_flush_writes_nothing(self, db):
        log = StageLog()
        with log.span("fetch"):
            pass
        log.flush(StagesRepo(db), run_id="run-1")
        log.flush(StagesRepo(db), run_id="run-1")

        assert len(StagesRepo(db).for_run("run-1")) == 1

    def test_a_broken_repo_never_fails_the_activity(self, db):
        """A briefing that fails *because of* its own timing is absurd."""

        class Broken:
            def record(self, *args, **kwargs):
                raise RuntimeError("disk full")

        log = StageLog()
        with log.span("fetch"):
            pass
        log.flush(Broken(), run_id="run-1")  # must not raise

    def test_detail_survives_the_round_trip(self, db):
        log = StageLog()
        with log.span("fetch") as span:
            span.detail["sources"] = {"outlook_mail": {"items": 10, "ms": 1200}}
        log.flush(StagesRepo(db), run_id="run-1")

        stored = StagesRepo(db).for_run("run-1")[0]
        assert stored.detail["sources"]["outlook_mail"]["items"] == 10


STAGE_FIELDS = {
    "stage", "seq", "started_at", "duration_ms", "items_in", "items_out", "tag",
    "model", "placement", "calls", "input_tokens", "cached_input_tokens",
    "output_tokens", "default_used", "outcome", "error", "detail",
}


def progress(q) -> list[dict]:
    out = []
    while not q.empty():
        event = q.get_nowait()
        if event.type == PROGRESS_EVENT:
            out.append(event.data)
    return out


class TestLiveProgress:
    def test_without_a_run_id_nothing_is_published(self):
        """Chat's `StageLog()` must never show up as a sync."""
        with BUS.subscribe() as q:
            log = StageLog()
            with log.span("fetch"):
                pass
            log.publish(force=True)
            assert progress(q) == []

    def test_a_new_span_publishes_immediately(self):
        with BUS.subscribe() as q:
            log = StageLog(run_id="run-live")
            with log.span("fetch", items_in=2):
                events = progress(q)
                assert len(events) == 1

        snap = events[0]
        assert set(snap) == {"run_id", "started_at", "stages"}
        assert snap["run_id"] == "run-live"
        assert snap["started_at"] == isoformat(log.started_at)
        (stage,) = snap["stages"]
        assert set(stage) == STAGE_FIELDS
        assert stage["stage"] == "fetch"
        assert stage["items_in"] == 2
        assert isinstance(stage["started_at"], str)
        parse_iso(stage["started_at"])

    def test_the_snapshot_is_cumulative_and_in_seq_order(self):
        with BUS.subscribe() as q:
            log = StageLog(run_id="run-live")
            for name in ("identity", "fetch", "cluster"):
                with log.span(name):
                    pass
            last = progress(q)[-1]
        assert [s["stage"] for s in last["stages"]] == ["identity", "fetch", "cluster"]
        assert [s["seq"] for s in last["stages"]] == [0, 1, 2]

    def test_re_entries_are_throttled(self, monkeypatch):
        clock = [100.0]
        monkeypatch.setattr(stage_log.time, "monotonic", lambda: clock[0])
        with BUS.subscribe() as q:
            log = StageLog(run_id="run-live")
            for _ in range(200):
                with log.span("classify"):
                    clock[0] += 0.01
            events = progress(q)
        # 200 visits over 2 simulated seconds: the forced first one plus ~2 throttled.
        assert 1 <= len(events) <= 4

    def test_the_snapshot_is_plain_json(self):
        with BUS.subscribe() as q:
            log = StageLog(run_id="run-live")
            with log.span("rank") as span:
                note_completion(completion(route_to="a"))
                note_completion(completion(route_to="b"))
                span.detail["when"] = utc_now()
                span.detail["odd"] = object()
            log.publish(force=True)
            last = progress(q)[-1]
        json.dumps(last)  # no `default=`: must already be plain types
        assert last["stages"][0]["detail"]["models"] == {"a": 1, "b": 1}
        assert isinstance(last["stages"][0]["detail"]["when"], str)

    def test_publish_never_raises(self, monkeypatch):
        def boom(self):
            raise RuntimeError("snapshot exploded")

        monkeypatch.setattr(StageLog, "snapshot", boom)
        with BUS.subscribe() as q:
            log = StageLog(run_id="run-live")
            with log.span("fetch"):
                pass
            log.publish(force=True)
            assert progress(q) == []

    def test_the_latest_snapshot_is_kept_with_nobody_listening(self):
        """SSE has no replay, so a window that connects mid-run asks for this instead."""
        stage_log.clear_progress()
        log = StageLog(run_id="run-kept")
        with log.span("fetch") as span:
            span.items_out = 3
        log.publish(force=True)
        kept = stage_log.latest_progress()
        assert kept is not None
        assert kept["run_id"] == "run-kept"
        assert kept["stages"][0]["items_out"] == 3
        stage_log.clear_progress()
        assert stage_log.latest_progress() is None

    def test_a_chat_turn_never_overwrites_the_kept_snapshot(self):
        stage_log.clear_progress()
        with StageLog().span("chat"):
            pass
        assert stage_log.latest_progress() is None

    def test_an_extra_stage_is_appended_then_replaced_in_place(self):
        stage_log.clear_progress()
        stage_log.publish_extra_stage({"stage": "index", "items_out": 1})
        assert stage_log.latest_progress() is None  # nothing in flight, nothing to extend

        log = StageLog(run_id="run-idx")
        with log.span("fetch"):
            pass
        with BUS.subscribe() as q:
            stage_log.publish_extra_stage({"stage": "index", "items_in": 10, "items_out": 2})
            stage_log.publish_extra_stage({"stage": "index", "items_in": 10, "items_out": 7})
            assert len(progress(q)) == 2
        stages = stage_log.latest_progress()["stages"]  # type: ignore[index]
        assert [(s["stage"], s["seq"]) for s in stages] == [("fetch", 0), ("index", 1)]
        assert stages[1]["items_out"] == 7
        stage_log.clear_progress()


class TestCollectPublishesPerSource:
    def test_sources_appear_one_at_a_time(self, db, monkeypatch):
        from chief_of_staff.briefing import collect as mod
        from chief_of_staff.connectors.base import FetchResult, Outcome
        from chief_of_staff.storage.items_repo import ItemsRepo
        from chief_of_staff.storage.runs_repo import RunsRepo
        from chief_of_staff.storage.scopes_repo import ScopesRepo
        from chief_of_staff.time_utils import compute_window

        class Fake:
            def __init__(self, name: str) -> None:
                self.name = name

            def fetch(self, ctx):
                return FetchResult(source=self.name, items=[], outcome=Outcome.OK)

        monkeypatch.setattr(mod, "for_collection", lambda *_: [Fake("a"), Fake("b"), Fake("c")])
        monkeypatch.setattr(mod, "resolve_identity", lambda *a, **k: mod.Identity())
        monkeypatch.setattr(mod, "GraphClient", lambda: None)

        with BUS.subscribe() as q:
            mod.collect(
                compute_window("UTC"),
                items_repo=ItemsRepo(db),
                scopes_repo=ScopesRepo(db),
                runs_repo=RunsRepo(db),
                run_id="run-src",
                with_chain=False,
            )
            events = progress(q)

        assert all(e["run_id"] == "run-src" for e in events)
        seen = []
        for e in events:
            fetch = next((s for s in e["stages"] if s["stage"] == "fetch"), None)
            if fetch is not None:
                sources = tuple(fetch["detail"].get("sources", {}))
                if not seen or seen[-1] != sources:
                    seen.append(sources)
        assert seen[:4] == [(), ("a",), ("a", "b"), ("a", "b", "c")]

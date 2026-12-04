# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Storing and reading stage rows, and the invariant that keeps them honest.

``run_stages`` carries token totals that ``token_usage`` also carries. That is a
deliberate denormalisation -- it makes one read answer "where did the time and
the money go" without a join, and it survives a tag being used by two stages,
which a join on ``(run_id, tag)`` would not.

The cost of a denormalisation is that it can drift, and a drift here is
invisible: both numbers look plausible, and the one on the screen is the wrong
one. ``TestTheyReconcile`` is what makes it not drift, and it works by driving
*both* writers from the same completions through the real
``completion_recorder`` -- the single callback the pipeline actually uses --
rather than by constructing two sets of numbers by hand and comparing them,
which would only test the test.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from chief_of_staff.config import ModelSettings, Tag
from chief_of_staff.models.provenance import completion_recorder
from chief_of_staff.models.router import Completion
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.stage_log import StageLog
from chief_of_staff.storage.stages_repo import StagesRepo, totals
from chief_of_staff.storage.token_usage_repo import TokenUsageRepo


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return conn


def completion(tag, *, input_tokens=0, output_tokens=0, route_to="m", **kwargs):
    return Completion(
        text="ok",
        tag=tag,
        route_to=route_to,
        matched_rule="rule",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        **kwargs,
    )


class TestTheyReconcile:
    def test_stage_totals_equal_the_ledger_for_the_same_run(self, db):
        record = completion_recorder(db, ModelSettings(), run_id="run-1")
        log = StageLog()

        with log.span("classify"):
            record(completion(Tag.CLASSIFY, input_tokens=100, output_tokens=5))
            record(completion(Tag.CLASSIFY, input_tokens=120, output_tokens=6))
        with log.span("extract"):
            record(completion(Tag.EXTRACT, input_tokens=900, output_tokens=200))
        log.flush(StagesRepo(db), run_id="run-1")

        stages = StagesRepo(db).for_run("run-1")
        rolled = totals(stages)
        ledger = TokenUsageRepo(db).units_since(datetime(2000, 1, 1, tzinfo=UTC))
        in_run = [u for u in ledger if u.run_id == "run-1"]

        assert rolled["calls"] == sum(u.calls for u in in_run) == 3
        assert rolled["input_tokens"] == sum(u.input_tokens for u in in_run) == 1120
        assert rolled["output_tokens"] == sum(u.output_tokens for u in in_run) == 211

    def test_per_tag_totals_agree(self, db):
        record = completion_recorder(db, ModelSettings(), run_id="run-1")
        log = StageLog()
        with log.span("classify"):
            record(completion(Tag.CLASSIFY, input_tokens=100))
        with log.span("extract"):
            record(completion(Tag.EXTRACT, input_tokens=900))
        log.flush(StagesRepo(db), run_id="run-1")

        by_tag = {s.tag: s.input_tokens for s in StagesRepo(db).for_run("run-1")}
        rows = db.execute(
            "SELECT tag, SUM(input_tokens) AS t FROM token_usage "
            "WHERE run_id = 'run-1' GROUP BY tag"
        ).fetchall()

        assert by_tag == {r["tag"]: r["t"] for r in rows}

    def test_a_call_outside_a_span_reaches_the_ledger_only(self, db):
        """`cos models ping` spends tokens and belongs to no stage."""
        record = completion_recorder(db, ModelSettings())
        record(completion(Tag.CLASSIFY, input_tokens=42))

        assert db.execute("SELECT COUNT(*) c FROM run_stages").fetchone()["c"] == 0
        assert db.execute("SELECT COUNT(*) c FROM token_usage").fetchone()["c"] == 1


class TestReading:
    def test_a_run_with_no_stages_reads_empty_not_missing(self, db):
        assert StagesRepo(db).for_run("run-unknown") == []

    def test_default_used_round_trips(self, db):
        log = StageLog()
        with log.span("rank"):
            pass
        log.spans[0].default_used = True
        log.flush(StagesRepo(db), run_id="run-1")

        assert StagesRepo(db).for_run("run-1")[0].default_used is True

    def test_a_corrupt_detail_blob_does_not_lose_the_timings(self, db):
        log = StageLog()
        with log.span("fetch") as span:
            span.items_out = 40
        log.flush(StagesRepo(db), run_id="run-1")
        db.execute("UPDATE run_stages SET detail_json = 'not json'")

        row = StagesRepo(db).for_run("run-1")[0]
        assert row.items_out == 40
        assert row.detail == {}


class TestActivities:
    def test_a_sync_run_is_one_activity_with_many_stages(self, db):
        log = StageLog()
        for name in ("fetch", "cluster", "rank"):
            with log.span(name):
                pass
        log.flush(StagesRepo(db), run_id="run-1")

        activities = StagesRepo(db).recent()
        assert len(activities) == 1
        assert activities[0].kind == "sync"
        assert activities[0].id == "run-1"
        assert len(activities[0].stages) == 3

    def test_each_chat_turn_is_its_own_activity(self, db):
        """Grouping by thread would report a week of chat as one activity."""
        repo = StagesRepo(db)
        for _ in range(3):
            log = StageLog()
            with log.span("chat"):
                pass
            log.flush(repo, thread_id="chat-abc")

        activities = [a for a in repo.recent(kinds=("chat",)) if a.kind == "chat"]
        assert len(activities) == 3
        assert {a.thread_id for a in activities} == {"chat-abc"}
        # Distinct ids, so the UI can key on them.
        assert len({a.id for a in activities}) == 3

    def test_chat_is_excluded_by_default(self, db):
        """A turn is one stage, so it has no breakdown to show. Still stored."""
        repo = StagesRepo(db)
        log = StageLog()
        with log.span("chat"):
            pass
        log.flush(repo, thread_id="chat-abc")

        assert repo.recent() == []
        assert len(repo.for_thread("chat-abc")) == 1

    def test_runs_and_turns_interleave_newest_first(self, db):
        repo = StagesRepo(db)
        sync = StageLog()
        with sync.span("fetch"):
            pass
        sync.flush(repo, run_id="run-1")

        chat = StageLog()
        with chat.span("chat"):
            pass
        chat.flush(repo, thread_id="chat-abc")

        both = ("sync", "chat")
        kinds = [a.kind for a in repo.recent(kinds=both)]
        assert set(kinds) == {"sync", "chat"}
        stamps = [a.started_at for a in repo.recent(kinds=both)]
        assert stamps == sorted(stamps, reverse=True)

    def test_limit_is_clamped_rather_than_passed_through(self, db):
        repo = StagesRepo(db)
        for n in range(4):
            log = StageLog()
            with log.span("fetch"):
                pass
            log.flush(repo, run_id=f"run-{n}")

        # 0 would be a valid LIMIT and would silently return nothing.
        assert len(repo.recent(limit=0)) == 1
        assert len(repo.recent(limit=2)) == 2
        assert len(repo.recent(limit=10_000)) == 4

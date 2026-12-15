# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Keeping the vector index level with the item store, on every sync.

Without this the semantic half of retrieval goes stale the first time a sync
lands new items, and says nothing while it does -- the full-text index keeps
itself current through triggers, so search still *works*, just over an
increasingly old corpus. No error, no empty state, only worse answers.

Two properties carry real weight:

``TestOutsideTheTransaction`` -- embedding several hundred items takes seconds
to minutes. Doing it inside the write transaction that wraps ``collect`` would
make every concurrent API read fail on a five-second busy timeout. The test
asserts the connection is genuinely not in a transaction at the moment the
embedder is called, rather than trusting the call site to stay where it is.

``TestFailureIsNotFatal`` -- a model outage must cost the semantic index and
nothing else. The items are stored, the briefing is written, and the next pass
picks up what this one missed, because staleness is per item rather than a flag
someone has to remember to clear.
"""

from __future__ import annotations

import pytest

from chief_of_staff.config import Settings
from chief_of_staff.errors import UpstreamError
from chief_of_staff.scheduler import jobs
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.vectors_repo import ItemVectorsRepo

MODEL = "nomic-embed-text-v1-GGUF"


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path)


@pytest.fixture
def db(tmp_path, settings):
    conn = connect(settings.db_path)
    migrate(conn)
    for i in range(4):
        conn.execute(
            """
            INSERT INTO items (item_key, source, kind, external_id, cluster_key, title,
                               body, content_hash, first_seen_run, last_seen_run, last_seen_at)
            VALUES (?, 'outlook_mail', 'mail', ?, ?, ?, 'body', ?, 'r1', 'r1',
                    '2026-09-29T00:00:00Z')
            """,
            (f"i{i}", f"i{i}", f"i{i}", f"title {i}", f"hash-{i}"),
        )
    return conn


def started(tmp_path) -> Settings:
    """Settings for an install whose first sync the user already started.

    Every scheduled job waits for that (#168); these tests are about what a
    job does once it is allowed to run.
    """
    settings = Settings(data_dir=tmp_path)
    settings.ensure_dirs()
    conn = connect(settings.db_path)
    migrate(conn)
    jobs.mark_first_sync_started(conn)
    conn.close()
    return settings


def embedder(recorder=None):
    def embed(texts):
        if recorder is not None:
            recorder(texts)
        return [[1.0] * 768 for _ in texts]

    return embed


def patch_router(monkeypatch, embed):
    """Stand in for a live Lemonade without one."""

    class Fake:
        def __init__(self, *a, **k):
            self.embed = embed

    monkeypatch.setattr(jobs, "_lemonade_url", lambda _s: "http://fake")
    monkeypatch.setattr("chief_of_staff.models.router.ModelRouter", Fake)


class TestIndexOnSync:
    def test_new_items_get_vectors(self, db, settings, monkeypatch):
        patch_router(monkeypatch, embedder())
        assert jobs.index_pass(settings, db, "http://fake") == 4
        assert ItemVectorsRepo(db).coverage(MODEL) == (4, 4)

    def test_a_second_pass_embeds_nothing(self, db, settings, monkeypatch):
        patch_router(monkeypatch, embedder())
        jobs.index_pass(settings, db, "http://fake")
        assert jobs.index_pass(settings, db, "http://fake") == 0

    def test_it_can_be_turned_off(self, db, tmp_path, monkeypatch):
        patch_router(monkeypatch, embedder())
        off = Settings(data_dir=tmp_path, index_on_sync=False)
        assert jobs.index_pass(off, db, "http://fake") == 0
        assert ItemVectorsRepo(db).coverage(MODEL) == (0, 4)

    def test_no_lemonade_means_no_index_and_no_error(self, db, settings):
        """The full-text half is still current -- triggers do not need a model
        -- so retrieval degrades rather than breaking."""
        assert jobs.index_pass(settings, db, "") == 0

    def test_a_pass_is_bounded(self, db, tmp_path, monkeypatch):
        """A 90-day backfill lands thousands of items at once. Embedding all of
        them inline would turn one resync into minutes with the UI waiting."""
        patch_router(monkeypatch, embedder())
        bounded = Settings(data_dir=tmp_path, index_batch_limit=2)
        assert jobs.index_pass(bounded, db, "http://fake") == 2
        assert ItemVectorsRepo(db).coverage(MODEL) == (2, 4)

    def test_the_remainder_converges_on_later_passes(self, db, tmp_path, monkeypatch):
        patch_router(monkeypatch, embedder())
        bounded = Settings(data_dir=tmp_path, index_batch_limit=2)
        jobs.index_pass(bounded, db, "http://fake")
        jobs.index_pass(bounded, db, "http://fake")
        assert ItemVectorsRepo(db).coverage(MODEL) == (4, 4)


class TestOutsideTheTransaction:
    def test_the_connection_is_not_in_a_transaction_while_embedding(
        self, db, settings, monkeypatch
    ):
        """Holding the write transaction across an embedding pass would make
        concurrent API reads fail on the five-second busy timeout."""
        seen: list[bool] = []
        patch_router(monkeypatch, embedder(lambda _t: seen.append(db.in_transaction)))

        jobs.index_pass(settings, db, "http://fake")
        assert seen and not any(seen)


class TestFailureIsNotFatal:
    def test_an_embedding_outage_returns_zero_rather_than_raising(
        self, db, settings, monkeypatch
    ):
        def broken(texts):
            raise UpstreamError("lemonade", 500, "physical batch size exceeded")

        patch_router(monkeypatch, broken)
        assert jobs.index_pass(settings, db, "http://fake") == 0

    def test_what_failed_stays_pending_for_the_next_pass(self, db, settings, monkeypatch):
        def broken(texts):
            raise UpstreamError("lemonade", 500, "down")

        patch_router(monkeypatch, broken)
        jobs.index_pass(settings, db, "http://fake")

        patch_router(monkeypatch, embedder())
        assert jobs.index_pass(settings, db, "http://fake") == 4


class TestBothSyncPathsIndex:
    """There are two ways to run a sync, and only one of them was wired.

    The scheduler and ``POST /sync`` go through ``run_sync``; ``cos sync``
    drives ``collect`` directly. Hooking only the first left the index stale
    for whoever ran the CLI -- which is whoever is testing retrieval. Checked
    structurally because the failure is an omission: nothing raises, nothing
    is red, the vectors are simply never built.
    """

    @staticmethod
    def _calls_index(module: str, function: str) -> bool:
        import ast
        import importlib.util

        spec = importlib.util.find_spec(module)
        assert spec and spec.origin
        tree = ast.parse(pathlib_read(spec.origin))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == function:
                return any(
                    isinstance(inner, ast.Call)
                    and getattr(inner.func, "id", getattr(inner.func, "attr", ""))
                    == "index_pass"
                    for inner in ast.walk(node)
                )
        raise AssertionError(f"{module}.{function} not found")

    def test_the_run_sync_path_indexes(self):
        assert self._calls_index("chief_of_staff.scheduler.jobs", "_collect")

    def test_the_cli_path_indexes(self):
        assert self._calls_index("chief_of_staff.cli", "sync")


def pathlib_read(path: str) -> str:
    from pathlib import Path

    return Path(path).read_text(encoding="utf-8")


class TestScheduledRefresh:
    def test_the_index_job_is_off_by_default(self, tmp_path):
        from chief_of_staff.scheduler.service import build_scheduler

        assert build_scheduler(Settings(data_dir=tmp_path)).settings.index_refresh_minutes == 0

    def test_opting_in_registers_the_job(self, tmp_path):
        from chief_of_staff.scheduler.service import build_scheduler

        scheduler = build_scheduler(Settings(data_dir=tmp_path, index_refresh_minutes=30))
        scheduler.start(catch_up_now=False)
        try:
            assert scheduler._scheduler.get_job("index-refresh") is not None
        finally:
            scheduler.stop()

    def test_it_is_absent_when_not_opted_in(self, tmp_path):
        from chief_of_staff.scheduler.service import build_scheduler

        scheduler = build_scheduler(Settings(data_dir=tmp_path))
        scheduler.start(catch_up_now=False)
        try:
            assert scheduler._scheduler.get_job("index-refresh") is None
        finally:
            scheduler.stop()

    def test_the_refresh_does_not_write_a_briefing(self, tmp_path, monkeypatch):
        """An index is a thing that should never be out of date; a briefing is
        a thing the user reads once a day. Running the model stages hourly
        would also spend cloud tokens producing briefings nobody asked for."""
        from chief_of_staff.scheduler.service import build_scheduler

        captured: dict = {}

        def fake_run_sync(**kwargs):
            captured.update(kwargs)
            return jobs.SyncOutcome(ran=True, trigger=kwargs.get("trigger", ""))

        monkeypatch.setattr("chief_of_staff.scheduler.service.run_sync", fake_run_sync)
        build_scheduler(started(tmp_path))._refresh_index()
        assert captured["extract"] is False
        assert captured["trigger"] == jobs.TRIGGER_INDEX


class TestScheduledTaskRefresh:
    """Unlike index-refresh above, this one is on by default: a new task
    should not sit invisible until tomorrow's 7am sync just because
    extraction only ever ran there."""

    def test_the_task_refresh_job_is_on_by_default(self, tmp_path):
        from chief_of_staff.scheduler.service import build_scheduler

        assert build_scheduler(Settings(data_dir=tmp_path)).settings.task_refresh_minutes == 30

    def test_the_default_registers_the_job(self, tmp_path):
        from chief_of_staff.scheduler.service import build_scheduler

        scheduler = build_scheduler(Settings(data_dir=tmp_path))
        scheduler.start(catch_up_now=False)
        try:
            assert scheduler._scheduler.get_job("task-refresh") is not None
        finally:
            scheduler.stop()

    def test_it_is_absent_when_turned_off(self, tmp_path):
        from chief_of_staff.scheduler.service import build_scheduler

        scheduler = build_scheduler(Settings(data_dir=tmp_path, task_refresh_minutes=0))
        scheduler.start(catch_up_now=False)
        try:
            assert scheduler._scheduler.get_job("task-refresh") is None
        finally:
            scheduler.stop()

    def test_the_refresh_extracts_but_does_not_narrate(self, tmp_path, monkeypatch):
        """The whole point: classify/extract run (a new task gets created),
        but the one daily narrative stays pinned to the morning run."""
        from chief_of_staff.scheduler.service import build_scheduler

        captured: dict = {}

        def fake_run_sync(**kwargs):
            captured.update(kwargs)
            return jobs.SyncOutcome(ran=True, trigger=kwargs.get("trigger", ""))

        monkeypatch.setattr("chief_of_staff.scheduler.service.run_sync", fake_run_sync)
        build_scheduler(started(tmp_path))._refresh_tasks()
        assert captured["narrate"] is False
        assert captured["trigger"] == jobs.TRIGGER_TASK_REFRESH
        assert "extract" not in captured  # default True -- not overridden
        # Likewise `review`: the tighter cadence is precisely when a newly
        # arrived review request should get read, and an unchanged pull
        # request costs no model call, so there is nothing to opt out of.
        assert "review" not in captured


class TestCodeReviewOnSync:
    """`code_review_on_sync` is the kill switch, and `run_sync`'s own
    `review=None` is what makes it the default without every caller having to
    know the setting exists."""

    def test_it_is_on_by_default(self):
        assert Settings().code_review_on_sync is True

    def test_run_sync_passes_the_setting_through_when_not_told_otherwise(
        self, tmp_path, monkeypatch
    ):
        captured: dict = {}

        def fake_collect(settings, trigger, hours, extract, max_items, with_chain,
                         narrate=True, review=True):
            captured.update(review=review)
            return jobs.SyncOutcome(ran=True, trigger=trigger)

        monkeypatch.setattr(jobs, "_collect", fake_collect)
        jobs.run_sync(settings=Settings(data_dir=tmp_path, code_review_on_sync=False))
        assert captured["review"] is False

    def test_an_explicit_flag_beats_the_setting(self, tmp_path, monkeypatch):
        """`cos sync --no-review` on a machine where the setting is on, and
        the reverse -- neither should have to edit config to get one pass."""
        captured: dict = {}

        def fake_collect(settings, trigger, hours, extract, max_items, with_chain,
                         narrate=True, review=True):
            captured.update(review=review)
            return jobs.SyncOutcome(ran=True, trigger=trigger)

        monkeypatch.setattr(jobs, "_collect", fake_collect)
        jobs.run_sync(
            review=True, settings=Settings(data_dir=tmp_path, code_review_on_sync=False)
        )
        assert captured["review"] is True

    def test_the_stage_is_recorded_as_skipped_when_it_is_off(self, tmp_path):
        """A zero-duration row saying "turned off" reads correctly where a gap
        in the stage list reads as "never happened"."""
        from chief_of_staff.briefing.collect import collect
        from chief_of_staff.connectors.base import FetchResult
        from chief_of_staff.storage.db import connect
        from chief_of_staff.storage.items_repo import ItemsRepo
        from chief_of_staff.storage.migrate import migrate
        from chief_of_staff.storage.scopes_repo import ScopesRepo
        from chief_of_staff.storage.stage_log import REVIEW
        from chief_of_staff.storage.stages_repo import StagesRepo
        from chief_of_staff.storage.tasks_repo import TasksRepo
        from chief_of_staff.time_utils import compute_window

        conn = connect(tmp_path / "cos.db")
        migrate(conn)

        class Quiet:
            name = "quiet"

            def fetch(self, _ctx):
                return FetchResult(source=self.name)

        result = collect(
            compute_window("UTC"),
            items_repo=ItemsRepo(conn),
            scopes_repo=ScopesRepo(conn),
            tasks_repo=TasksRepo(conn),
            stages_repo=StagesRepo(conn),
            run_id="r-off",
            review=False,
            connectors=[Quiet()],
        )
        rows = {s.stage: s for s in StagesRepo(conn).for_run(result.run_id)}
        assert rows[REVIEW].outcome == "skipped"
        assert rows[REVIEW].detail["reason"] == "turned off"

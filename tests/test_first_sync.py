# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The first sync is the user's to start (#168).

The service starts at logon, before onboarding. Without this gate the
ten-minute wake check ran a full sync within minutes of the first credential
being connected -- over a half-configured account set, spending model tokens
on a run nobody asked for. These tests drive the real scheduler jobs against a
fresh database and look for the one thing that proves a sync happened: a row
in ``runs``.

``_collect`` is replaced by a fake that writes exactly that row, so a gate that
leaks shows up as a row here rather than as a real pass against live sources.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from chief_of_staff.api.app import create_app
from chief_of_staff.api.deps import db_dep, settings_dep
from chief_of_staff.config import Settings
from chief_of_staff.scheduler import jobs, service
from chief_of_staff.scheduler.jobs import (
    REASON_FIRST_SYNC_PENDING,
    first_sync_started,
    mark_first_sync_started,
)
from chief_of_staff.scheduler.service import JOBS, build_scheduler
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.settings_repo import FIRST_SYNC_KEY, SettingsRepo
from chief_of_staff.time_utils import isoformat, utc_now

TOKEN = "t" * 43


@pytest.fixture
def settings(tmp_path):
    # Hour 0, so the catch-up always finds today's briefing owed: a gate that
    # leaks on the wake check must not be hidden by "not due yet".
    return Settings(
        data_dir=tmp_path,
        api_port=8765,
        briefing_hour=0,
        index_refresh_minutes=60,
        code_review_on_sync=False,
    )


@pytest.fixture
def db(settings):
    settings.ensure_dirs()
    conn = connect(settings.db_path)
    migrate(conn)
    return conn


@pytest.fixture
def scheduler_conn(db, monkeypatch):
    """The scheduler opens its own per-thread connection; hand it ours."""
    monkeypatch.setattr(service, "get_connection", lambda _path: db, raising=False)
    monkeypatch.setattr(jobs, "get_connection", lambda _path: db)
    return db


@pytest.fixture
def fake_collect(db, monkeypatch):
    """Stands in for a full pass, leaving the same evidence one does."""
    triggers: list[str] = []

    def collect(settings, trigger, *args, **kwargs):
        triggers.append(trigger)
        record_run(db, trigger)
        return jobs.SyncOutcome(ran=True, trigger=trigger, run_id=f"run-{len(triggers)}")

    monkeypatch.setattr(jobs, "_collect", collect)
    return triggers


@pytest.fixture
def events(monkeypatch):
    seen: list[tuple[str, dict]] = []
    monkeypatch.setattr(service, "emit", lambda name, **data: seen.append((name, data)))
    return seen


def record_run(conn, trigger: str = "manual") -> None:
    # `runs.trigger` admits only these three; every scheduled pass is "schedule".
    trigger = trigger if trigger in ("manual", "chat") else "schedule"
    now = isoformat(utc_now())
    n = conn.execute("SELECT COUNT(*) AS n FROM runs").fetchone()["n"]
    conn.execute(
        """
        INSERT INTO runs (run_id, trigger, started_at, window_start, window_end,
                          window_reason, lookback_hours)
        VALUES (?, ?, ?, ?, ?, 'nominal', 24)
        """,
        (f"run-{n}", trigger, now, now, now),
    )


def runs(conn) -> int:
    return int(conn.execute("SELECT COUNT(*) AS n FROM runs").fetchone()["n"])


class TestTheFlag:
    def test_a_fresh_database_has_not_started(self, db):
        assert first_sync_started(db) is False
        assert SettingsRepo(db).get(FIRST_SYNC_KEY) is None

    def test_marking_it_survives_a_new_connection(self, db, settings):
        mark_first_sync_started(db)
        assert first_sync_started(connect(settings.db_path)) is True

    def test_marking_twice_keeps_the_first_time(self, db):
        mark_first_sync_started(db)
        first = SettingsRepo(db).first_sync_started_at()
        mark_first_sync_started(db)
        assert SettingsRepo(db).first_sync_started_at() == first


class TestUpgradeBackfill:
    """Upgrading must never silently stop someone's 7am briefing."""

    def test_an_install_with_a_briefing_is_treated_as_started(self, db):
        record_run(db, "schedule")
        db.execute(
            """
            INSERT INTO briefings (briefing_id, run_id, created_at, local_date,
                                   headline, narrative_md)
            VALUES ('b1', 'run-0', ?, '2026-11-09', 'h', 'n')
            """,
            (isoformat(utc_now()),),
        )
        assert first_sync_started(db) is True
        # Written back, so the answer no longer depends on history surviving.
        assert SettingsRepo(db).first_sync_started_at()

    def test_an_install_with_only_a_run_is_treated_as_started(self, db):
        record_run(db, "task_refresh")
        assert first_sync_started(db) is True


class TestScheduledJobsWaitForTheUser:
    @pytest.mark.parametrize("name", sorted(JOBS))
    def test_no_job_syncs_on_a_fresh_install(
        self, name, settings, scheduler_conn, fake_collect, events
    ):
        outcome = JOBS[name](build_scheduler(settings))

        assert outcome.ran is False
        assert fake_collect == []
        assert runs(scheduler_conn) == 0
        # One event per skipped firing, and it is a skip, not an error.
        assert [e for e in events if e[0] == "sync.skipped"] == [
            ("sync.skipped", {"trigger": outcome.trigger, "reason": REASON_FIRST_SYNC_PENDING})
        ]

    def test_the_startup_catch_up_does_not_sync_either(
        self, settings, scheduler_conn, fake_collect, events, monkeypatch
    ):
        """The job registered for "now" at start is the wake check itself.

        Started paused, so the job is fired here rather than by the
        scheduler's own thread racing this test for the connection.
        """
        from apscheduler.schedulers.background import BackgroundScheduler

        class Paused(BackgroundScheduler):
            def start(self, *args, **kwargs):
                super().start(paused=True)

        monkeypatch.setattr(service, "BackgroundScheduler", Paused)
        scheduler = build_scheduler(settings)
        scheduler.start(catch_up_now=True)
        try:
            job = scheduler._scheduler.get_job("startup-catch-up")
            assert job is not None
            outcome = job.func()
        finally:
            scheduler.stop()
        assert outcome.ran is False
        assert runs(scheduler_conn) == 0

    @pytest.mark.parametrize("name", sorted(JOBS))
    def test_every_job_runs_once_the_user_has_started(
        self, name, settings, scheduler_conn, fake_collect, events
    ):
        mark_first_sync_started(scheduler_conn)

        outcome = JOBS[name](build_scheduler(settings))

        assert outcome.ran is True
        assert runs(scheduler_conn) == 1
        assert not [e for e in events if e[0] == "sync.skipped"]


class TestManualSyncStartsIt:
    @pytest.fixture
    def client(self, settings, db, monkeypatch):
        monkeypatch.setattr("chief_of_staff.api.security.current_token", lambda: TOKEN)
        app = create_app(settings, with_scheduler=False)
        app.dependency_overrides[db_dep] = lambda: db
        app.dependency_overrides[settings_dep] = lambda: settings
        test_client = TestClient(app, base_url="http://127.0.0.1:8765")
        test_client.headers.update({"Authorization": f"Bearer {TOKEN}"})
        return test_client

    def test_status_reports_a_fresh_install(self, client):
        assert client.get("/status").json()["first_sync_started"] is False

    def test_post_sync_runs_and_sets_the_flag(self, client, db, monkeypatch):
        started: list[str] = []

        def run_sync(**kwargs):
            started.append(kwargs["trigger"])
            record_run(db, kwargs["trigger"])

        monkeypatch.setattr("chief_of_staff.api.routes.system.run_sync", run_sync)
        monkeypatch.setattr(
            "chief_of_staff.api.routes.system.for_collection", lambda _conn: [object()]
        )

        assert client.post("/sync").status_code == 200

        assert started == ["manual"]
        assert runs(db) == 1
        assert first_sync_started(db) is True
        assert client.get("/status").json()["first_sync_started"] is True

    def test_the_scheduler_syncs_after_a_manual_one(
        self, client, settings, db, scheduler_conn, fake_collect, monkeypatch
    ):
        monkeypatch.setattr("chief_of_staff.api.routes.system.run_sync", lambda **kw: None)
        monkeypatch.setattr(
            "chief_of_staff.api.routes.system.for_collection", lambda _conn: [object()]
        )
        client.post("/sync")

        assert JOBS["task-refresh"](build_scheduler(settings)).ran is True
        assert fake_collect == [jobs.TRIGGER_TASK_REFRESH]


class TestCliSyncStartsIt:
    def test_cos_sync_sets_the_flag(self, settings, db, monkeypatch):
        from chief_of_staff import cli

        class Stop(Exception):
            pass

        def collect(*args, **kwargs):
            raise Stop

        monkeypatch.setenv("COS_DATA_DIR", str(settings.data_dir))
        monkeypatch.setattr(cli, "get_settings", lambda: settings)
        monkeypatch.setattr("chief_of_staff.storage.db.get_connection", lambda _path: db)
        monkeypatch.setattr("chief_of_staff.briefing.collect.collect", collect)

        result = CliRunner().invoke(cli.app, ["sync", "--no-extract"])

        # It never got as far as fetching, and the flag is already set.
        assert isinstance(result.exception, Stop)
        assert first_sync_started(db) is True

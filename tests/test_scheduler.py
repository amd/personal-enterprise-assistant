# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The morning run, and the ways a laptop defeats a cron expression.

``TestBriefingDue`` is the whole catch-up feature in one place. Each case is a
real morning: the machine was asleep, the app was closed, the user is an early
riser, the run already happened. The failure this guards against is the quiet
one -- a briefing that never ran produces no error and no empty screen, just
yesterday's news presented as today's.

``TestSingleFlight`` covers the collision that is almost guaranteed rather than
unlikely: the 7am job fires while the user is hitting refresh.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from chief_of_staff.config import Settings
from chief_of_staff.events import BUS
from chief_of_staff.scheduler.jobs import (
    TRIGGER_MANUAL,
    SyncOutcome,
    is_briefing_due,
    last_briefing_at,
    run_sync,
    scheduled_time_today,
    sync_in_progress,
)
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.time_utils import isoformat

TZ = "America/Los_Angeles"
ZONE = ZoneInfo(TZ)


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, timezone=TZ, briefing_hour=7)


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return conn


def record_run(conn, when: datetime) -> str:
    run_id = f"run-{when.timestamp()}"
    conn.execute(
        """
        INSERT INTO runs (run_id, trigger, started_at, window_start, window_end,
                          window_reason, lookback_hours)
        VALUES (?, 'schedule', ?, ?, ?, 'nominal', 24)
        """,
        (run_id, isoformat(when), isoformat(when), isoformat(when)),
    )
    return run_id


def record_briefing(conn, when: datetime) -> None:
    """A run that actually produced a narrative -- what `is_briefing_due` asks
    about now, not merely a pass of some kind having happened."""
    run_id = record_run(conn, when)
    conn.execute(
        """
        INSERT INTO briefings (briefing_id, run_id, created_at, local_date,
                                headline, narrative_md)
        VALUES (?, ?, ?, ?, 'h', 'narrative')
        """,
        (f"brief-{when.timestamp()}", run_id, isoformat(when), when.date().isoformat()),
    )


def local(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 9, day, hour, minute, tzinfo=ZONE)


class TestBriefingDue:
    def test_a_fresh_install_is_due_after_the_hour(self, db, settings):
        assert is_briefing_due(db, settings, now_local=local(24, 9)) is True

    def test_a_fresh_install_is_not_due_before_the_hour(self, db, settings):
        """Booting at 6am must not deliver yesterday's briefing."""
        assert is_briefing_due(db, settings, now_local=local(24, 6)) is False

    def test_a_run_after_the_hour_settles_it(self, db, settings):
        record_briefing(db, local(24, 7, 1))
        assert is_briefing_due(db, settings, now_local=local(24, 9)) is False

    def test_yesterdays_run_does_not_count(self, db, settings):
        """The overnight case: asleep at 7am, opened at 9."""
        record_briefing(db, local(23, 7, 1))
        assert is_briefing_due(db, settings, now_local=local(24, 9)) is True

    def test_a_run_earlier_today_but_before_the_hour_does_not_count(self, db, settings):
        """A 6am manual sync is not the 7am briefing."""
        record_briefing(db, local(24, 6, 30))
        assert is_briefing_due(db, settings, now_local=local(24, 9)) is True

    def test_a_long_weekend_is_due(self, db, settings):
        record_briefing(db, local(20, 7, 1))
        assert is_briefing_due(db, settings, now_local=local(24, 9)) is True

    def test_a_failed_run_still_counts_as_having_happened(self, db, settings):
        """Otherwise a source that is simply down re-runs every ten minutes.

        A failed run still produces the deterministic-fallback narrative --
        the model is never required for `compose_deterministic` -- so it
        still gets saved as a briefing even on a morning the cloud never
        answered.
        """
        record_briefing(db, local(24, 7, 1))
        db.execute("UPDATE runs SET outcome = 'failed'")
        assert is_briefing_due(db, settings, now_local=local(24, 9)) is False

    def test_a_pass_with_no_briefing_does_not_count(self, db, settings):
        """The task-refresh/index cadence: a pass happened, but on purpose it
        produced no narrative. Must not fool the morning catch-up into
        thinking today's real briefing already ran."""
        record_run(db, local(24, 7, 1))
        assert is_briefing_due(db, settings, now_local=local(24, 9)) is True

    def test_exactly_on_the_hour_is_due(self, db, settings):
        assert is_briefing_due(db, settings, now_local=local(24, 7)) is True

    def test_the_target_is_the_configured_hour(self, settings):
        assert scheduled_time_today(settings, local(24, 15)).hour == 7

    def test_a_different_hour_moves_the_boundary(self, db, tmp_path):
        late = Settings(data_dir=tmp_path, timezone=TZ, briefing_hour=10)
        assert is_briefing_due(db, late, now_local=local(24, 9)) is False
        assert is_briefing_due(db, late, now_local=local(24, 11)) is True


class TestLastBriefingAt:
    def test_no_briefings_is_none_not_an_error(self, db):
        assert last_briefing_at(db) is None

    def test_the_latest_wins(self, db):
        record_briefing(db, local(22, 7))
        record_briefing(db, local(24, 7))
        assert last_briefing_at(db).astimezone(ZONE).day == 24

    def test_a_run_with_no_briefing_is_invisible_to_it(self, db):
        """A task-refresh/index pass is a row in `runs`, not in `briefings`."""
        record_run(db, local(24, 7))
        assert last_briefing_at(db) is None

    def test_a_corrupt_timestamp_does_not_stop_the_morning(self, db):
        """Returning None makes the briefing due, which is the safe direction."""
        record_briefing(db, local(24, 7))
        db.execute("UPDATE briefings SET created_at = 'not a date'")
        assert last_briefing_at(db) is None


class TestSingleFlight:
    """The 7am job and a user hitting refresh will collide."""

    def test_a_second_run_is_refused_not_queued(self, monkeypatch, settings):
        started = threading.Event()
        release = threading.Event()

        def slow(*args, **kwargs) -> SyncOutcome:
            started.set()
            release.wait(timeout=5)
            return SyncOutcome(ran=True, trigger="first")

        monkeypatch.setattr("chief_of_staff.scheduler.jobs._collect", slow)

        results: list[SyncOutcome] = []
        first = threading.Thread(
            target=lambda: results.append(run_sync(settings=settings))
        )
        first.start()
        assert started.wait(timeout=5)

        second = run_sync(trigger=TRIGGER_MANUAL, settings=settings)
        release.set()
        first.join(timeout=5)

        assert second.ran is False
        assert second.skipped is True
        assert "already running" in second.reason
        assert results and results[0].ran is True

    def test_the_lock_is_released_after_a_failure(self, monkeypatch, settings):
        """A crashed run must not wedge every later one."""

        def boom(*args, **kwargs) -> SyncOutcome:
            raise RuntimeError("fetch exploded")

        monkeypatch.setattr("chief_of_staff.scheduler.jobs._collect", boom)
        with pytest.raises(RuntimeError):
            run_sync(settings=settings)

        monkeypatch.setattr(
            "chief_of_staff.scheduler.jobs._collect",
            lambda *a, **k: SyncOutcome(ran=True, trigger="after"),
        )
        assert run_sync(settings=settings).ran is True

    def test_runs_are_sequential_not_concurrent(self, monkeypatch, settings):
        overlap = []
        active = {"n": 0}
        lock = threading.Lock()

        def counted(*args, **kwargs) -> SyncOutcome:
            with lock:
                active["n"] += 1
                overlap.append(active["n"])
            threading.Event().wait(0.02)
            with lock:
                active["n"] -= 1
            return SyncOutcome(ran=True, trigger="x")

        monkeypatch.setattr("chief_of_staff.scheduler.jobs._collect", counted)
        threads = [
            threading.Thread(target=lambda: run_sync(settings=settings)) for _ in range(6)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        assert max(overlap) == 1


class TestCatchUpWindow:
    def test_collect_extends_each_source_from_its_own_high_water_mark(self):
        """The per-source part of catch-up, which is where the days are lost.

        A run-level window would fetch 24 hours for everything on Monday and
        silently drop Friday through Sunday for the sources that were down.
        """
        from chief_of_staff.time_utils import Window, extend_back_to, utc_now

        now = utc_now()
        nominal = Window(
            start=now - timedelta(hours=24), end=now, lookback_hours=24, reason="nominal"
        )
        stale = extend_back_to(nominal, now - timedelta(days=3))
        fresh = extend_back_to(nominal, now - timedelta(hours=2))

        assert stale.lookback_hours >= 71
        assert stale.reason == "catch_up"
        # Never narrows: a source that succeeded an hour ago still gets the
        # full nominal window, not a one-hour one.
        assert fresh.lookback_hours == 24


class TestSyncFinishedOrdering:
    """`sync.finished` used to be emitted from inside `_collect`, before
    `run_sync`'s `finally` released `_running` -- so a listener reacting to
    the event by starting its own resync (or a UI reading `sync_running` off
    a poll that landed in that gap) would see the lock still held. The event
    must be observable only after the lock is free.
    """

    def test_finished_is_observed_only_after_the_lock_is_released(self, monkeypatch, settings):
        monkeypatch.setattr(
            "chief_of_staff.scheduler.jobs._collect",
            lambda *a, **k: SyncOutcome(ran=True, trigger=TRIGGER_MANUAL, run_id="r1"),
        )

        seen_locked: list[bool] = []
        # The subscriber has to exist before `emit` runs, or `EventBus.emit`
        # takes its cheap exit and never constructs an event at all -- a
        # subscription added after the fact would prove nothing.
        with BUS.subscribe() as q:
            run_sync(trigger=TRIGGER_MANUAL, settings=settings)
            event = q.get(timeout=5)
            while event.type != "sync.finished":
                event = q.get(timeout=5)
            seen_locked.append(sync_in_progress())

        assert seen_locked == [False]

    def test_the_lock_is_free_at_the_instant_finished_is_emitted(
        self, monkeypatch, settings
    ):
        """The same invariant, asserted where it actually holds.

        The test above drains the bus *after* ``run_sync`` has returned, by
        which point the ``finally`` has released the lock no matter where the
        emit sat -- so it is satisfied by both the old and the new ordering
        and cannot detect a regression. Recording the lock state inside
        ``emit`` itself removes the timing from the question entirely.

        The ``sync.started`` row is a control, not decoration: without it this
        passes just as happily when the recorder never fired at all, which is
        the standing weakness of any assertion built on an absence.
        """
        recorded: list[tuple[str, bool]] = []

        def record(type_, /, **data):
            recorded.append((type_, sync_in_progress()))

        # Patched on the module rather than on the bus, because `jobs.py`
        # imported `emit` by name -- rebinding `BUS.emit` would leave the call
        # site pointing at the original function.
        monkeypatch.setattr("chief_of_staff.scheduler.jobs.emit", record)

        def fake_collect(*args, **kwargs):
            # Mirrors the real `_collect`, which emits `sync.started` from
            # inside the lock. That is the half of the ordering this change
            # deliberately does NOT move.
            record("sync.started")
            return SyncOutcome(ran=True, trigger=TRIGGER_MANUAL, run_id="r1")

        monkeypatch.setattr("chief_of_staff.scheduler.jobs._collect", fake_collect)

        run_sync(trigger=TRIGGER_MANUAL, settings=settings)

        assert recorded == [("sync.started", True), ("sync.finished", False)]


class TestLiveProgressOpensAtTheLock:
    """The first seconds of a sync -- finding the model server -- used to have
    no snapshot at all, so the UI showed "Syncing · 0 steps" and looked hung."""

    def test_the_probe_itself_is_visible(self, monkeypatch, settings):
        from chief_of_staff.briefing import collect as collect_mod
        from chief_of_staff.connectors.base import FetchResult
        from chief_of_staff.storage import stage_log

        during_probe: list[dict | None] = []

        class Quiet:
            name = "quiet"

            def fetch(self, _ctx):
                return FetchResult(source=self.name)

        def probe(_settings):
            during_probe.append(stage_log.latest_progress())
            return ""

        def fake_collect(window, **kwargs):
            return collect_mod.CollectResult(run_id=kwargs["run_id"], window=window)

        monkeypatch.setattr("chief_of_staff.scheduler.jobs._lemonade_url", probe)
        monkeypatch.setattr(collect_mod, "collect", fake_collect)
        monkeypatch.setattr(
            "chief_of_staff.connectors.account_collection.for_collection",
            lambda *_args, **_kwargs: [Quiet()],
        )
        monkeypatch.setattr(
            "chief_of_staff.storage.token_usage_repo.TokenUsageRepo.roll_up_into_run",
            lambda self, run_id: None,
        )

        run_sync(trigger=TRIGGER_MANUAL, settings=settings)

        (snap,) = during_probe
        assert snap is not None
        lines = [line["text"] for line in snap["log"]]
        assert lines[0].startswith("sync started · manual · window ")
        assert lines[1] == "lemonade: looking for the model server…"
        # Cleared once the run is over, so the next one starts blank.
        assert stage_log.latest_progress() is None

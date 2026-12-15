# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The sync's write lock, and the briefing it is allowed to claim.

Two fixes share this file because both were found on one real install and both
are about a pass that runs unattended doing damage nobody sees.

**The lock.** `_collect` used to wrap the whole pass in one transaction, which
BEGIN IMMEDIATE takes up front -- across six-plus minutes of model calls.
SQLite permits one writer, so every other write in the process waited out the
five-second busy timeout and raised. Measured: a chat message sent during a
sync answered HTTP 500, `sqlite3.OperationalError: database is locked`, from
`chat_sessions_repo.touch`. Syncs ran 394-506 seconds every 30 minutes.

**The briefing.** A pass that fetched nothing still wrote one, because
narrate's deterministic fallback is non-empty even for zero tasks -- and a
briefing row is what `is_briefing_due` reads. On a fresh install the service
started before the user had signed in, the pass failed in 15ms, and the day
was marked done.
"""

from __future__ import annotations

import sqlite3

import pytest

from chief_of_staff.briefing.collect import collect, persist
from chief_of_staff.connectors.base import FetchResult, Item, Outcome
from chief_of_staff.storage.db import connect, transaction
from chief_of_staff.storage.items_repo import ItemsRepo, WriteResult
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.runs_repo import RunsRepo
from chief_of_staff.storage.scopes_repo import ScopesRepo
from chief_of_staff.storage.tasks_repo import TasksRepo
from chief_of_staff.time_utils import compute_window, utc_now


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return conn


def an_item(key: str = "outlook_mail:message:m1") -> Item:
    return Item(
        source="outlook_mail", kind="message", external_id=key.rsplit(":", 1)[-1],
        title="Hello", body="body", author="a@b.c", created_at=utc_now(),
    )


class QuietConnector:
    name = "quiet"

    def fetch(self, _ctx):
        return FetchResult(source=self.name)


class TestPersistIsAtomicOnItsOwn:
    """The one invariant the pass-wide transaction existed for: items stored
    against cluster keys whose aliases never landed split a cluster, and a
    split cluster re-keys its tasks -- which is how a completed task comes
    back. It now lives where it applies."""

    def test_a_failure_rolls_the_pair_back_together(self, db, monkeypatch):
        repo = ItemsRepo(db)

        def boom(*a, **k):
            raise RuntimeError("alias write failed")

        monkeypatch.setattr(ItemsRepo, "record_aliases", boom)
        with pytest.raises(RuntimeError):
            persist([an_item()], repo, run_id="r1")

        assert db.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0, (
            "the items write must not survive an alias write that failed"
        )

    def test_the_pair_lands_when_it_succeeds(self, db):
        write, clusters, _ = persist([an_item()], ItemsRepo(db), run_id="r1")
        assert write.inserted == 1 and clusters == 1
        assert db.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1


class TestTheSyncDoesNotHoldTheWriteLock:
    def test_another_connection_can_write_during_a_pass(self, db, tmp_path, monkeypatch):
        """The regression this exists to prevent. A second connection standing
        in for the chat route must be able to write *while* the pass is in the
        middle of its model stages.

        The probe runs where extraction would: that is the 368-second stretch
        in the real pass, and it was squarely inside the old transaction."""
        other = connect(tmp_path / "cos.db")
        locked: list[str] = []

        def probe_mid_pass(*a, **k):
            # Exactly what `chat_sessions_repo.touch` does: a short write on a
            # different connection, with the default five-second busy timeout.
            try:
                other.execute(
                    "INSERT INTO chat_sessions (thread_id, created_at, updated_at, title) "
                    "VALUES ('t1', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', 'x')"
                )
            except sqlite3.OperationalError as exc:
                locked.append(str(exc))
            return WriteResult(), 0, 0

        monkeypatch.setattr("chief_of_staff.briefing.collect.persist", probe_mid_pass)
        monkeypatch.setattr(
            "chief_of_staff.briefing.collect.fetch_all_sources",
            lambda *a, **k: ([FetchResult(source="outlook_mail", items=[an_item()])], {}),
        )
        collect(
            compute_window("UTC"),
            items_repo=ItemsRepo(db),
            scopes_repo=ScopesRepo(db),
            runs_repo=RunsRepo(db),
            tasks_repo=TasksRepo(db),
            run_id="r-lock",
            connectors=[QuietConnector()],
            with_chain=False,
        )
        assert not locked, f"a concurrent write was locked out mid-pass: {locked}"

    def test_the_old_shape_really_did_lock(self, db, tmp_path):
        """Pins that the test above can fail. Holding a transaction across the
        pass is what used to happen, and it must still lock a second
        connection out -- otherwise the assertion proves nothing."""
        other = connect(tmp_path / "cos.db")
        other.execute("PRAGMA busy_timeout = 100")
        with transaction(db):
            db.execute(
                "INSERT INTO runs (run_id, started_at, trigger, window_start, "
                "window_end, lookback_hours) VALUES ('r', '2026-01-01T00:00:00Z', "
                "'manual', '2026-01-01T00:00:00Z', '2026-01-02T00:00:00Z', 24)"
            )
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute(
                    "INSERT INTO chat_sessions (thread_id, created_at, updated_at, title) "
                    "VALUES ('t2', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', 'x')"
                )


class TestAContentlessPassIsNotABriefing:
    def _collect_with(self, db, results):
        import chief_of_staff.briefing.collect as mod

        orig = mod.fetch_all_sources
        mod.fetch_all_sources = lambda *a, **k: (results, {})
        try:
            return collect(
                compute_window("UTC"),
                items_repo=ItemsRepo(db),
                scopes_repo=ScopesRepo(db),
                runs_repo=RunsRepo(db),
                tasks_repo=TasksRepo(db),
                run_id="r-brief",
                with_chain=False,
                connectors=[QuietConnector()],
            )
        finally:
            mod.fetch_all_sources = orig

    def test_no_source_answering_writes_no_briefing(self, db):
        """The fresh-install case: nothing configured, nothing signed in. The
        pass must not mark today's briefing as done, or the wake-check stops
        retrying and the install sits empty until 7am tomorrow."""
        self._collect_with(db, [
            FetchResult(source="outlook_mail", outcome=Outcome.SKIPPED, error="not configured"),
            FetchResult(source="github", outcome=Outcome.FAILED, error="401"),
        ])
        assert db.execute("SELECT COUNT(*) FROM briefings").fetchone()[0] == 0

    def test_a_quiet_day_still_writes_one(self, db):
        """`ok`, not `contributed`. Every source answering cleanly with nothing
        new is a real briefing; keying on item count would suppress it and
        leave the wake-check retrying all day."""
        self._collect_with(db, [FetchResult(source="outlook_mail", items=[], outcome=Outcome.OK)])
        assert db.execute("SELECT COUNT(*) FROM briefings").fetchone()[0] == 1

    def test_one_source_surviving_is_enough(self, db):
        """A failed source never took the briefing down before and must not
        start now -- that is the whole point of `safe_fetch`."""
        self._collect_with(db, [
            FetchResult(source="outlook_mail", items=[an_item()], outcome=Outcome.OK),
            FetchResult(source="github", outcome=Outcome.FAILED, error="401"),
        ])
        assert db.execute("SELECT COUNT(*) FROM briefings").fetchone()[0] == 1

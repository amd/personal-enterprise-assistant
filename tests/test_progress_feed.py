# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The live sync log: what it says, how it travels, and that it never says "401".

Pinned here: the log exists from the moment a sync takes its lock, not from
its first stage -- the gap before that is what looked like a hung app. Lines
reach the UI twice (stream deltas and the poll's full copy) and carry a `seq`
so the two merge. And every error reaches the reader as a phrase.
"""

from __future__ import annotations

import threading

import pytest
from freezegun import freeze_time

from chief_of_staff.events import BUS, Event, emit
from chief_of_staff.integrations.graph.client import current_sync
from chief_of_staff.progress_feed import attached, describe, friendly_error, source_label
from chief_of_staff.storage import stage_log
from chief_of_staff.storage.stage_log import (
    LOG_EVENT,
    PROGRESS_EVENT,
    StageLog,
    log_line,
    start_progress,
)


@pytest.fixture(autouse=True)
def clean():
    stage_log.clear_progress()
    yield
    stage_log.clear_progress()


def texts() -> list[str]:
    snap = stage_log.latest_progress()
    assert snap is not None
    return [line["text"] for line in snap["log"]]


def drain(q) -> list[Event]:
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


class TestFriendlyErrors:
    @pytest.mark.parametrize(
        ("raw", "phrase"),
        [
            ("UpstreamError: jira 401 Unauthorized", "not connected"),
            ("HTTP 403 Forbidden", "not connected"),
            ("AADSTS700082: The refresh token has expired", "not connected"),
            ("Not signed in to Microsoft Graph.", "not connected"),
            ("UpstreamError: graph 429 Too Many Requests", "rate limited"),
            ("ReadTimeout: timed out", "timed out"),
            ("ConnectError: [WinError 10061] connection refused", "couldn't reach the service"),
            ("404 model_not_found", "model not available"),
            ("HTTP 502 Bad Gateway", "the service had an error"),
            (
                "graph HTTP 503: credential service unavailable",
                "unavailable. We'll try again next sync.",
            ),
            (
                "graph HTTP 504: unauthorized upstream",
                "unavailable. We'll try again next sync.",
            ),
            (
                "UpstreamError: graph HTTP 503: credential expired",
                "unavailable. We'll try again next sync.",
            ),
            ("graph HTTP 429: token expired", "rate limited"),
            ("Graph returned 500: credential unavailable", "the service had an error"),
            ("graph HTTP 404: credential expired", "not found"),
            ("Graph returned 418: token expired", "something went wrong"),
            ("AuthError: Graph returned 401: server error 503", "not connected"),
            ("OneNote discovery failed: Graph returned 401: error 503", "not connected"),
            (
                "OneNote discovery failed: graph HTTP 503: credential expired",
                "unavailable. We'll try again next sync.",
            ),
            ("ValueError: no JSON object", "something went wrong"),
            ("", "something went wrong"),
        ],
    )
    def test_raw_errors_become_phrases(self, raw, phrase):
        assert friendly_error(raw) == phrase

    def test_a_failed_source_stores_the_phrase_not_the_status_code(self):
        from chief_of_staff.briefing.collect import _source_detail
        from chief_of_staff.connectors.base import FetchResult, Outcome

        failed = FetchResult(
            source="jira", outcome=Outcome.FAILED, error="UpstreamError: jira 401 Unauthorized"
        )
        assert _source_detail(failed)["error"] == "not connected"
        assert "error" not in _source_detail(FetchResult(source="jira", outcome=Outcome.OK))

    def test_known_auth_status_remains_a_reconnect_error(self):
        assert friendly_error("graph HTTP 401: service unavailable") == "not connected"


class TestSourceLabels:
    def test_account_scoped_source_never_exposes_its_connection_or_hash(self):
        source = "account/work-connection/account-7/abcd1234/onenote"
        assert source_label(source) == "OneNote"
        assert "connection" not in source_label(source).lower()
        assert "abcd1234" not in source_label(source)

    def test_unknown_account_scoped_source_stays_safe(self):
        assert source_label("account/connection/account/hash/unknown") == "Connected source"


class TestTheLogOpensAtTheLock:
    def test_progress_exists_before_any_stage(self):
        assert stage_log.latest_progress() is None
        start_progress("run-early")
        snap = stage_log.latest_progress()
        assert snap is not None
        assert (snap["run_id"], snap["stages"], snap["log"]) == ("run-early", [], [])

    def test_the_first_stage_keeps_the_runs_start_time(self):
        start_progress("run-early")
        opened = stage_log.latest_progress()["started_at"]  # type: ignore[index]
        with StageLog(run_id="run-early").span("identity"):
            pass
        assert stage_log.latest_progress()["started_at"] == opened  # type: ignore[index]

    def test_the_api_serves_the_log(self):
        from chief_of_staff.api.schemas import SyncProgress

        start_progress("run-api")
        log_line("lemonade: found at 127.0.0.1:13305 (1.2s)")
        body = SyncProgress.model_validate(stage_log.latest_progress())
        assert body.log[0].text == "lemonade: found at 127.0.0.1:13305 (1.2s)"
        assert body.log[0].seq == 0

    def test_nothing_is_written_outside_a_sync(self):
        log_line("teams: fetching…")
        assert stage_log.latest_progress() is None


class TestTheLogTravels:
    def test_lines_are_numbered_and_timed(self):
        start_progress("run-seq")
        for i in range(3):
            log_line(f"line {i}")
        snap = stage_log.latest_progress()
        assert [line["seq"] for line in snap["log"]] == [0, 1, 2]  # type: ignore[index]
        assert all(line["ms"] >= 0 for line in snap["log"])  # type: ignore[index]

    def test_the_stream_gets_deltas_and_progress_frames_carry_no_log(self):
        start_progress("run-delta")
        with BUS.subscribe() as q:
            log_line("a", force=True)
            log_line("b", force=True)
            with StageLog(run_id="run-delta").span("fetch"):
                pass
            events = drain(q)
        deltas = [e for e in events if e.type == LOG_EVENT]
        assert [line["text"] for e in deltas for line in e.data["lines"]] == ["a", "b"]
        assert all(e.data["run_id"] == "run-delta" for e in deltas)
        progress = [e for e in events if e.type == PROGRESS_EVENT]
        assert progress and all("log" not in e.data for e in progress)

    def test_unforced_lines_are_batched_not_dropped(self, monkeypatch):
        clock = [100.0]
        monkeypatch.setattr(stage_log.time, "monotonic", lambda: clock[0])
        start_progress("run-batch")
        with BUS.subscribe() as q:
            log_line("first", force=True)
            log_line("second")  # inside the flush window: held back
            log_line("third")
            clock[0] += stage_log.LOG_FLUSH_S
            log_line("fourth")  # window elapsed: flushes everything held
            deltas = [e for e in drain(q) if e.type == LOG_EVENT]
        sent = [[line["text"] for line in e.data["lines"]] for e in deltas]
        assert sent == [["first"], ["second", "third", "fourth"]]

    def test_the_kept_log_is_capped_and_counts_what_it_dropped(self, monkeypatch):
        monkeypatch.setattr(stage_log, "LOG_MAX_LINES", 3)
        start_progress("run-cap")
        for i in range(5):
            log_line(f"line {i}")
        snap = stage_log.latest_progress()
        assert texts() == ["line 2", "line 3", "line 4"]
        assert snap["log_dropped"] == 2  # type: ignore[index]

    def test_a_skipped_stage_says_why(self):
        start_progress("run-skip")
        StageLog(run_id="run-skip").skipped("review", reason="turned off")
        assert texts() == ["code review: skipped, turned off"]

    def test_a_chat_turns_stage_log_never_writes_into_a_sync(self):
        start_progress("run-skip")
        StageLog().skipped("review", reason="turned off")
        assert texts() == []


class TestTheTap:
    def test_events_on_the_sync_thread_become_lines(self):
        start_progress("run-tap")
        with attached():
            emit("source.fetch.start", source="teams")  # the pipeline logs this itself
            emit("extract.failed", cluster="c1", error="ReadTimeout: timed out")
            emit("fetch.first_run", source="shared", lookback_hours=336, max_items=1000)
        assert texts() == [
            "extract: a thread failed (timed out), moving on",
            "shared files: first sync, looking back 14 days (max 1,000)",
        ]

    def test_a_repeated_failure_is_said_once(self):
        start_progress("run-tap")
        with attached():
            for _ in range(5):
                emit("extract.failed", cluster="c", error="ReadTimeout: timed out")
        assert texts() == ["extract: a thread failed (timed out), moving on"]

    def test_a_failed_project_batch_says_it_will_be_retried(self):
        start_progress("run-tap")
        with attached():
            emit("associate.failed", run_id="r", tasks=20, error="ReadTimeout: timed out")
        assert texts() == [
            "projects: a batch failed (timed out); those tasks are retried next sync"
        ]

    def test_another_threads_events_are_not_this_syncs(self):
        """A chat turn running alongside a sync must not leak into its log."""
        start_progress("run-tap")
        with attached():
            t = threading.Thread(target=lambda: emit("rank.failed", error="boom"))
            t.start()
            t.join()
        assert texts() == []

    def test_the_tap_is_removed_on_exit(self):
        start_progress("run-tap")
        with attached():
            pass
        emit("rank.failed", error="boom")
        assert texts() == []

    def test_a_throttle_during_fetch_names_that_source(self):
        event = Event(type="graph.throttled", at="", data={"status": 429, "delay_s": 4})
        assert describe(event, stage="fetch", source="teams") == (
            "warn", "teams: rate limited by Microsoft, retrying in 4s",
        )
        assert describe(event, stage="identity")[1].startswith("microsoft graph:")  # type: ignore[index]

    @pytest.mark.parametrize("status", [500, 502, 503, 504])
    def test_server_retry_does_not_claim_rate_limiting(self, status):
        event = Event(type="graph.throttled", at="", data={"status": status, "delay_s": 5})
        assert describe(event, stage="fetch", source="onenote") == (
            "warn", "OneNote: Microsoft had a temporary server error, retrying in 5s",
        )

    def test_server_deferral_names_the_source_without_internal_account_parts(self):
        event = Event(type="graph.deferred", at="", data={"status": 503})
        assert describe(
            event,
            stage="fetch",
            source="account/connection/account/hash/onenote",
        ) == ("warn", "OneNote: unavailable. We'll try again next sync.")

    def test_skipped_section_does_not_claim_it_is_permanently_unsyncable(self):
        event = Event(type="onenote.section.skipped", at="", data={"error": "graph 429"})
        assert describe(event) == ("warn", "onenote: skipped a section (rate limited)")

    def test_a_raising_tap_never_fails_the_emitter(self):
        def boom(_event: Event) -> None:
            raise RuntimeError("tap exploded")

        BUS.add_tap(boom)
        try:
            emit("anything")
        finally:
            BUS.remove_tap(boom)


class TestCollectNarrates:
    @freeze_time("2026-11-23T12:00:00.401000Z")
    def test_a_pass_reads_as_a_log(self, tmp_path, monkeypatch):
        from chief_of_staff.briefing import collect as mod
        from chief_of_staff.connectors.base import FetchResult, Outcome
        from chief_of_staff.storage.db import connect
        from chief_of_staff.storage.items_repo import ItemsRepo
        from chief_of_staff.storage.migrate import migrate
        from chief_of_staff.storage.runs_repo import RunsRepo
        from chief_of_staff.storage.scopes_repo import ScopesRepo
        from chief_of_staff.time_utils import compute_window

        conn = connect(tmp_path / "cos.db")
        migrate(conn)

        class Fake:
            def __init__(self, name: str, error: str = "") -> None:
                self.name = name
                self.error = error

            def fetch(self, ctx):
                if self.error:
                    return FetchResult(source=self.name, outcome=Outcome.FAILED, error=self.error)
                return FetchResult(source=self.name, items=[], outcome=Outcome.OK)

        peers = tuple((f"p{i}@example.com", f"Peer {i}", 2, "peer") for i in range(7))
        identity = mod.Identity(
            me="me@example.com",
            people=(
                ("boss@example.com", "Team Lead", 1, "manager"),
                ("b@example.com", "Direct B", 1, "direct"),
                ("a@example.com", "Direct A", 1, "direct"),
                *peers,
            ),
        )
        monkeypatch.setattr(
            mod, "for_collection",
            lambda _db, _target: [
                Fake("outlook_mail"), Fake("jira", "UpstreamError: jira 401 Unauthorized"),
            ],
        )
        monkeypatch.setattr(mod, "resolve_identity", lambda *a, **k: identity)
        monkeypatch.setattr(mod, "GraphClient", lambda: None)

        start_progress("run-feed")
        mod.collect(
            compute_window("UTC"),
            items_repo=ItemsRepo(conn),
            scopes_repo=ScopesRepo(conn),
            runs_repo=RunsRepo(conn),
            run_id="run-feed",
            with_chain=False,
        )

        lines = texts()
        assert lines[0] == "identity: looking up you and your org chain…"
        assert lines[1] == "identity: me@example.com"
        assert lines[2] == (
            "org chain: manager Team Lead · reports Direct A, Direct B · "
            "peers Peer 0, Peer 1, Peer 2, Peer 3, Peer 4 +2"
        )
        assert lines[3] == "fetch: 2 sources: outlook mail, jira"
        assert lines[4] == "outlook mail: fetching…"
        assert lines[5].startswith("outlook mail: 0 emails (")
        assert lines[6] == "jira: fetching…"
        assert lines[7].startswith("jira: not connected (")
        assert lines[8].startswith("fetch done: 0 items from 2 sources, 1 failed (")
        assert lines[9].startswith("grouped 0 items into 0 threads (")
        snap = stage_log.latest_progress()
        levels = {line["text"].split(":")[0]: line["level"] for line in snap["log"]}  # type: ignore[index]
        assert levels["jira"] == "error"
        # Check user-facing strings, not timestamps that can contain "401".
        assert all("401" not in text for text in lines)
        fetch_stage = next(s for s in snap["stages"] if s["stage"] == "fetch")
        assert fetch_stage["detail"]["sources"]["jira"]["error"] == "not connected"
        assert current_sync.get() is None

    def test_calendar_reconciliation_names_its_graph_deferral(self, tmp_path, monkeypatch):
        from chief_of_staff.briefing import collect as mod
        from chief_of_staff.connectors.base import FetchResult, Outcome
        from chief_of_staff.storage.db import connect
        from chief_of_staff.storage.items_repo import ItemsRepo
        from chief_of_staff.storage.migrate import migrate
        from chief_of_staff.storage.runs_repo import RunsRepo
        from chief_of_staff.storage.scopes_repo import ScopesRepo
        from chief_of_staff.time_utils import compute_window

        conn = connect(tmp_path / "cos.db")
        migrate(conn)

        class FakeCalendar:
            name = "outlook_calendar"

            def fetch(self, _ctx):
                return FetchResult(source=self.name, outcome=Outcome.OK)

        def reconcile(*_args):
            emit("graph.deferred", status=503)
            return [], [], 0

        monkeypatch.setattr(mod, "OutlookCalendarConnector", FakeCalendar)
        monkeypatch.setattr(mod, "_reconcile_calendar", reconcile)
        monkeypatch.setattr(
            mod, "resolve_identity", lambda *_args, **_kwargs: mod.Identity(me="me@example.com")
        )

        start_progress("run-calendar-feed")
        with attached():
            mod.collect(
                compute_window("UTC"),
                items_repo=ItemsRepo(conn),
                scopes_repo=ScopesRepo(conn),
                runs_repo=RunsRepo(conn),
                run_id="run-calendar-feed",
                connectors=[FakeCalendar()],
                with_chain=False,
                narrate=False,
                review=False,
            )
            assert current_sync.get() is None

        assert "outlook calendar: unavailable. We'll try again next sync." in texts()
        assert "microsoft graph: unavailable. We'll try again next sync." not in texts()

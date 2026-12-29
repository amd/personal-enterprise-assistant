# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The cost view, and the three questions it has to answer.

``GET /usage`` closes the PRD's last unmet line -- "record briefing latency and
cloud token usage per briefing" -- but a number per briefing is not a view. The
questions a person actually brings to this screen are *what did today cost*,
*which task types are expensive*, and *is anything anomalous*, and each of
those is a separate shape in the response rather than something the UI is left
to derive.

Two properties are worth more than the rest and have their own classes.

``TestItDoesNotMislead`` is about emphasis. On real traffic from this machine
one chat turn spent 260,046 input tokens to produce 616 output ones -- about
420 in per 1 out -- so a response that offered a single "tokens" total, or that
led with output, would be accurate and useless. The tests assert that input and
output stay separate and that a multi-round turn arrives as one comprehensible
unit rather than as seven events.

``TestTheCrossCheckIsNotAssumedToAgree`` is about the second source. Lemonade's
usage log is read as an independent check, and "we could not read it" must
render as exactly that -- never as zero and never as agreement. It is the same
discipline as ``installed_known`` on the model panel, for the same reason.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from chief_of_staff.api.app import create_app
from chief_of_staff.api.deps import db_dep, settings_dep
from chief_of_staff.config import Settings
from chief_of_staff.models.usage_log import LogReport, LogTotals
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.stage_log import StageLog
from chief_of_staff.storage.stages_repo import StagesRepo
from chief_of_staff.storage.token_usage_repo import TokenUsageRepo
from chief_of_staff.time_utils import isoformat, utc_now

TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def stored_token(monkeypatch):
    monkeypatch.setattr("chief_of_staff.api.security.current_token", lambda: TOKEN)


@pytest.fixture(autouse=True)
def no_usage_log(monkeypatch):
    """Default to an unreadable log, so no test in this file reads the real one.

    The route resolves ``read_since`` at call time from
    ``models.usage_log``, so patching it there is what the handler sees.
    """
    monkeypatch.setattr(
        "chief_of_staff.models.usage_log.read_since",
        lambda *a, **k: LogReport(available=False, detail="stubbed out"),
    )


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, api_port=8765, timezone="America/Los_Angeles")


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return conn


@pytest.fixture
def client(settings, db):
    app = create_app(settings, with_scheduler=False)
    app.dependency_overrides[db_dep] = lambda: db
    app.dependency_overrides[settings_dep] = lambda: settings
    with TestClient(app, base_url="http://127.0.0.1:8765") as test_client:
        yield test_client


def add_run(db, run_id: str = "run-1", *, outcome: str = "ok") -> str:
    now = isoformat(utc_now())
    db.execute(
        "INSERT INTO runs (run_id, trigger, started_at, finished_at, outcome,"
        " window_start, window_end, lookback_hours, latency_ms)"
        " VALUES (?, 'schedule', ?, ?, ?, ?, ?, 24, 200681)",
        (run_id, now, now, outcome, now, now),
    )
    return run_id


def by_tag(body) -> dict:
    return {row["tag"]: row for row in body["by_tag"]}


class TestShape:
    def test_requires_a_token(self, client):
        assert client.get("/usage").status_code == 401

    def test_an_empty_store_still_answers(self, client):
        """This screen is reachable on a fresh install, before any model has
        run. It has to render zeros rather than fail."""
        body = client.get("/usage", headers=AUTH).json()
        assert body["cloud"]["input_tokens"] == 0
        assert body["by_tag"] == []

    def test_the_window_is_whole_local_days_including_today(self, client, settings):
        """Seven days means seven calendar days, not a rolling 168 hours: the
        difference is however far into today it is, which is the difference
        between "this week" and "the last week" to a reader."""
        body = client.get("/usage?days=7", headers=AUTH).json()
        assert body["days"] == 7
        assert len(body["by_day"]) == 7
        assert body["timezone"] == settings.timezone

    def test_days_is_bounded(self, client):
        assert client.get("/usage?days=0", headers=AUTH).status_code == 422
        assert client.get("/usage?days=500", headers=AUTH).status_code == 422


class TestCallMetrics:
    def test_missing_or_invalid_measurements_are_not_zero(self, client, db):
        for seq, detail in enumerate(("{}", "invalid", '{"inference_calls": {"count": true}}')):
            db.execute(
                "INSERT INTO run_stages (run_id, seq, stage, started_at, detail_json) "
                "VALUES (?, ?, ?, ?, ?)",
                ("old-run", seq, "rank", isoformat(utc_now()), detail),
            )
        assert client.get("/usage", headers=AUTH).json()["call_metrics"] is None

    def test_measured_and_historical_stages_remain_distinct(self, client, db):
        db.execute(
            "INSERT INTO run_stages (run_id, seq, stage, started_at) VALUES (?, ?, ?, ?)",
            ("old-run", 0, "rank", isoformat(utc_now())),
        )
        log = StageLog()
        with log.span("fetch"):
            pass
        log.flush(StagesRepo(db), run_id="new-run")
        metrics = client.get("/usage", headers=AUTH).json()["call_metrics"]
        assert metrics["inference_calls"] == {"count": 0, "duration_ms": 0, "failed": 0}
        for seq in range(2):
            db.execute(
                "INSERT INTO run_stages (run_id, seq, stage, started_at, detail_json) "
                "VALUES (?, ?, ?, ?, ?)",
                ("chat-run", seq, "chat", isoformat(utc_now()),
                 '{"inference_calls":{"count":3,"duration_ms":1200,"failed":1},'
                 '"tool_calls":{"count":2,"duration_ms":400,"failed":0}}'),
            )
        assert client.get("/usage", headers=AUTH).json()["call_metrics"] == {
            "inference_calls": {"count": 6, "duration_ms": 2400, "failed": 2},
            "tool_calls": {"count": 4, "duration_ms": 800, "failed": 0},
        }


class TestItDoesNotMislead:
    def test_input_and_output_are_never_merged_into_one_total(self, client, db):
        """420 input tokens per output token on real traffic. A single
        "tokens" figure would be dominated by input while reading as though
        both mattered, and no consumer could recover the split."""
        TokenUsageRepo(db).record(
            "chat", "cloud", calls=7, input_tokens=260_046, output_tokens=616
        )
        cloud = client.get("/usage", headers=AUTH).json()["cloud"]
        assert cloud["input_tokens"] == 260_046
        assert cloud["output_tokens"] == 616
        assert "total_tokens" not in cloud

    def test_a_seven_round_turn_is_one_unit_with_its_round_count(self, client, db):
        """One question the user asked, not seven comparable events."""
        TokenUsageRepo(db).record(
            "chat", "cloud", calls=7, input_tokens=260_046, output_tokens=616
        )
        cloud = client.get("/usage", headers=AUTH).json()["cloud"]
        assert cloud["units"] == 1
        assert cloud["calls"] == 7

    def test_cached_input_is_reported_beside_input_not_deducted(self, client, db):
        """0 means "not reported" as often as it means "nothing cached", so
        the endpoint must not silently present input minus cache as cost."""
        TokenUsageRepo(db).record(
            "chat", "cloud", input_tokens=260_046, cached_input_tokens=153_996
        )
        cloud = client.get("/usage", headers=AUTH).json()["cloud"]
        assert cloud["input_tokens"] == 260_046
        assert cloud["cached_input_tokens"] == 153_996

    def test_local_and_cloud_are_not_added_together(self, client, db):
        """Local tokens cost nothing and leak nothing. Summing them with cloud
        would make a busy local extraction pass look like money."""
        repo = TokenUsageRepo(db)
        repo.record("extract", "local", input_tokens=30_839, output_tokens=2_422)
        repo.record("rank", "cloud", input_tokens=1_000, output_tokens=100)
        body = client.get("/usage", headers=AUTH).json()
        assert body["local"]["input_tokens"] == 30_839
        assert body["cloud"]["input_tokens"] == 1_000


class TestWhichTaskTypesAreExpensive:
    def test_spend_is_attributed_per_tag(self, client, db):
        """The whole reason the ledger exists rather than Lemonade's log:
        that log records the model, and three tags share `gpt-6-sol` here."""
        repo = TokenUsageRepo(db)
        repo.record("rank", "cloud", input_tokens=12_000)
        repo.record("chat", "cloud", calls=7, input_tokens=260_046)
        rows = by_tag(client.get("/usage", headers=AUTH).json())
        assert rows["rank"]["input_tokens"] == 12_000
        assert rows["chat"]["input_tokens"] == 260_046

    def test_cloud_sorts_above_local_regardless_of_size(self, client, db):
        """A chatty local model can out-token a cloud call and still be free.
        Ordering by raw tokens alone would rank it first."""
        repo = TokenUsageRepo(db)
        repo.record("extract", "local", input_tokens=500_000)
        repo.record("rank", "cloud", input_tokens=10)
        body = client.get("/usage", headers=AUTH).json()
        assert [row["tag"] for row in body["by_tag"]] == ["rank", "extract"]

    def test_the_same_tag_is_not_split_across_units(self, client, db):
        repo = TokenUsageRepo(db)
        repo.record("rank", "cloud", input_tokens=100)
        repo.record("rank", "cloud", input_tokens=200)
        rows = by_tag(client.get("/usage", headers=AUTH).json())
        assert rows["rank"]["units"] == 2
        assert rows["rank"]["input_tokens"] == 300


class TestPerBriefing:
    def test_a_runs_spend_is_reported_against_the_run(self, client, db):
        """The PRD's literal ask. These three numbers were zero on all 21 real
        runs before anything wrote them."""
        run_id = add_run(db)
        repo = TokenUsageRepo(db)
        repo.record("rank", "cloud", run_id=run_id, input_tokens=9_000, output_tokens=300)
        repo.record("extract", "local", run_id=run_id, input_tokens=600, output_tokens=60)

        [row] = client.get("/usage", headers=AUTH).json()["runs"]
        assert row["run_id"] == run_id
        assert row["cloud_input_tokens"] == 9_000
        assert row["cloud_output_tokens"] == 300
        assert row["local_tokens"] == 660
        assert row["latency_ms"] == 200681

    def test_a_run_that_recorded_nothing_still_appears_with_zeros(self, client, db):
        """Otherwise a broken recorder and an unreachable Lemonade are both
        rendered by *omitting* the run, which looks like it never happened."""
        add_run(db, "run-silent")
        [row] = client.get("/usage", headers=AUTH).json()["runs"]
        assert row["run_id"] == "run-silent"
        assert row["cloud_input_tokens"] == 0

    def test_chat_spend_is_not_attributed_to_any_run(self, client, db):
        """Chat writes no `runs` row at all, which is exactly why a per-run
        budget could not have caught the most expensive thing measured here."""
        add_run(db)
        TokenUsageRepo(db).record("chat", "cloud", thread_id="c1", input_tokens=260_046)
        [row] = client.get("/usage", headers=AUTH).json()["runs"]
        assert row["cloud_input_tokens"] == 0
        assert by_tag(client.get("/usage", headers=AUTH).json())["chat"]["units"] == 1



class TestTheCrossCheckIsNotAssumedToAgree:
    def test_an_unreadable_log_is_reported_as_unavailable_not_as_zero(self, client):
        check = client.get("/usage", headers=AUTH).json()["cross_check"]
        assert check["available"] is False
        assert check["detail"]

    def test_the_logs_totals_are_reported_alongside_the_ledgers(
        self, client, db, monkeypatch
    ):
        monkeypatch.setattr(
            "chief_of_staff.models.usage_log.read_since",
            lambda *a, **k: LogReport(
                available=True,
                detail="98 logged requests",
                files=1,
                cloud=LogTotals(
                    calls=9,
                    input_tokens=260_064,
                    cached_input_tokens=153_996,
                    output_tokens=616,
                    failed_calls=2,
                ),
                local=LogTotals(calls=84, input_tokens=30_839, output_tokens=2_422),
                embedding_input_tokens=20_275,
            ),
        )
        TokenUsageRepo(db).record("chat", "cloud", calls=7, input_tokens=260_046)
        check = client.get("/usage", headers=AUTH).json()["cross_check"]
        assert check["available"] is True
        assert check["cloud_input_tokens"] == 260_064
        # Reported as a difference, never judged: the log also counts
        # embeddings, failed calls and every other client of the same sidecar.
        assert check["cloud_input_token_delta"] == 18
        assert check["embedding_input_tokens"] == 20_275

    def test_failed_calls_the_ledger_cannot_hold_are_still_reported(
        self, client, monkeypatch
    ):
        """`ModelRouter._post` raises on a 4xx/5xx, so no Completion exists
        and nothing reaches the ledger. Two such rows in a real day here were
        the rank and summarize calls that quietly degraded a briefing -- so
        the log is the only place they appear, and the report must carry the
        count even though it no longer editorialises about it."""
        monkeypatch.setattr(
            "chief_of_staff.models.usage_log.read_since",
            lambda *a, **k: LogReport(
                available=True, detail="x", files=1,
                cloud=LogTotals(calls=2, failed_calls=2),
            ),
        )
        cross = client.get("/usage", headers=AUTH).json()["cross_check"]
        assert cross["cloud_failed_calls"] == 2


class TestOnPrem:
    def test_onprem_is_neither_cloud_nor_local(self, client, db, monkeypatch):
        repo = TokenUsageRepo(db)
        repo.record("chat", "cloud", input_tokens=100)
        repo.record("chat", "cloud", input_tokens=30, onprem=True)
        repo.record("chat", "local", input_tokens=7)
        monkeypatch.setattr(
            "chief_of_staff.models.usage_log.read_since",
            lambda *a, **k: LogReport(available=True, cloud=LogTotals(input_tokens=130)),
        )
        body = client.get("/usage", headers=AUTH).json()
        want = {"cloud": 100, "onprem": 30, "local": 7}
        for totals in (body, body["by_day"][0]):
            assert {name: totals[name]["input_tokens"] for name in want} == want
        assert [(r["placement"], r["location"], r["input_tokens"]) for r in body["by_tag"]] == [
            ("cloud", "cloud", 100), ("cloud", "onprem", 30), ("local", "local", 7),
        ]
        # Lemonade's own log cannot tell the two gateways apart.
        assert body["cross_check"]["cloud_input_token_delta"] == 0


class TestByDay:
    def test_days_with_no_spend_are_present_rather_than_missing(self, client):
        """A day with no spend is a fact. Dropping the row makes it look like
        a day that did not happen, and leaves a chart with invisible gaps."""
        body = client.get("/usage?days=3", headers=AUTH).json()
        assert [row["cloud"]["input_tokens"] for row in body["by_day"]] == [0, 0, 0]

    def test_today_is_first_and_carries_todays_spend(self, client, db):
        TokenUsageRepo(db).record("rank", "cloud", input_tokens=1_234)
        body = client.get("/usage?days=3", headers=AUTH).json()
        assert body["by_day"][0]["cloud"]["input_tokens"] == 1_234

    def test_older_spend_lands_on_an_older_day(self, client, db):
        TokenUsageRepo(db).record(
            "rank", "cloud", at=utc_now() - timedelta(days=2), input_tokens=99
        )
        body = client.get("/usage?days=5", headers=AUTH).json()
        assert body["by_day"][0]["cloud"]["input_tokens"] == 0
        assert sum(row["cloud"]["input_tokens"] for row in body["by_day"]) == 99

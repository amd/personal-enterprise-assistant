# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The stage-timing endpoints.

``GET /runs/{id}/stages`` answers "where did this run's four minutes go", which
nothing could answer before: ``runs.latency_ms`` gave the total and
``source_status.duration_ms`` gave the fetch, and everything the models did sat
between the two, untimed.

Two properties are worth more than the rest.

``TestEmptyIsNotZero`` is the same discipline as ``installed_known`` on the
model panel and the cross-check in ``/usage``: a run with no stage rows -- one
from before migration 009, or one still in flight -- must render as *not
measured*, never as a run that took no time. The honest answer is a run header
with an empty list, not a 404 and not a row of zeroes.

``TestChatIsRecordedButNotListed`` pins a deliberate asymmetry. Chat turns are
written to ``run_stages`` -- each turn's duration, round count and tool list
exist nowhere else -- and are not returned by ``/activity``. A turn is one
stage, so the row read "chat, 9.6s" and stopped, which is not an answer to
"where did the time go". Storing without showing is the point, so both halves
are tested.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from chief_of_staff.api.app import create_app
from chief_of_staff.api.deps import db_dep, settings_dep
from chief_of_staff.config import Settings
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.stage_log import StageLog
from chief_of_staff.storage.stages_repo import StagesRepo
from chief_of_staff.time_utils import isoformat, utc_now

TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def stored_token(monkeypatch):
    monkeypatch.setattr("chief_of_staff.api.security.current_token", lambda: TOKEN)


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


def add_run(db, run_id: str = "run-1") -> str:
    now = isoformat(utc_now())
    db.execute(
        "INSERT INTO runs (run_id, trigger, started_at, finished_at, outcome,"
        " window_start, window_end, lookback_hours, latency_ms)"
        " VALUES (?, 'schedule', ?, ?, 'ok', ?, ?, 24, 160700)",
        (run_id, now, now, now, now),
    )
    return run_id


def add_stages(db, run_id="run-1"):
    log = StageLog()
    with log.span("fetch") as fetch:
        fetch.items_in, fetch.items_out = 6, 1240
        fetch.detail["sources"] = {"outlook_mail": {"items": 10, "ms": 1200}}
    with log.span("classify") as classify:
        classify.items_in, classify.items_out = 312, 47
        classify.calls, classify.input_tokens = 312, 48200
        classify.models["Qwen3-8B-GGUF"] = 312
        classify.tag, classify.placement = "classify", "local"
    log.flush(StagesRepo(db), run_id=run_id)


class TestShape:
    def test_requires_a_token(self, client, db):
        add_run(db)
        assert client.get("/runs/run-1/stages").status_code == 401
        assert client.get("/activity").status_code == 401

    def test_it_returns_the_run_and_its_stages(self, client, db):
        add_run(db)
        add_stages(db)

        body = client.get("/runs/run-1/stages", headers=AUTH).json()
        assert body["run"]["run_id"] == "run-1"
        assert [s["stage"] for s in body["stages"]] == ["fetch", "classify"]

    def test_a_stage_carries_what_the_ui_renders(self, client, db):
        add_run(db)
        add_stages(db)

        stage = client.get("/runs/run-1/stages", headers=AUTH).json()["stages"][1]
        assert stage["stage"] == "classify"
        assert (stage["items_in"], stage["items_out"]) == (312, 47)
        assert stage["model"] == "Qwen3-8B-GGUF"
        assert stage["placement"] == "local"
        assert stage["calls"] == 312
        assert stage["input_tokens"] == 48200

    def test_a_stage_with_no_model_says_so_rather_than_guessing(self, client, db):
        """fetch and cluster spend wall-clock without spending tokens."""
        add_run(db)
        add_stages(db)

        fetch = client.get("/runs/run-1/stages", headers=AUTH).json()["stages"][0]
        assert fetch["model"] == ""
        assert fetch["tag"] == ""
        assert fetch["calls"] == 0

    def test_detail_reaches_the_client(self, client, db):
        add_run(db)
        add_stages(db)

        fetch = client.get("/runs/run-1/stages", headers=AUTH).json()["stages"][0]
        assert fetch["detail"]["sources"]["outlook_mail"]["items"] == 10

    def test_totals_are_rolled_up_for_the_header(self, client, db):
        add_run(db)
        add_stages(db)

        totals = client.get("/runs/run-1/stages", headers=AUTH).json()["totals"]
        assert totals["calls"] == 312
        assert totals["input_tokens"] == 48200


class TestEmptyIsNotZero:
    def test_a_run_with_no_stages_still_returns_its_header(self, client, db):
        """Before migration 009, or still in flight. Not an error."""
        add_run(db)

        response = client.get("/runs/run-1/stages", headers=AUTH)
        assert response.status_code == 200
        assert response.json()["stages"] == []
        assert response.json()["run"]["latency_ms"] == 160700

    def test_an_unknown_run_is_a_404(self, client, db):
        """Distinct from a known run with nothing measured."""
        assert client.get("/runs/nope/stages", headers=AUTH).status_code == 404


class TestChatIsRecordedButNotListed:
    def test_a_sync_run_is_one_activity(self, client, db):
        add_run(db)
        add_stages(db)

        body = client.get("/activity", headers=AUTH).json()
        assert len(body) == 1
        assert body[0]["kind"] == "sync"
        assert body[0]["id"] == "run-1"
        assert len(body[0]["stages"]) == 2

    def test_chat_turns_are_not_listed(self, client, db):
        """A turn is a single stage, so the row says "chat, 9.6s" and stops --
        nothing a view built to answer "where did the time go" can use."""
        for _ in range(3):
            log = StageLog()
            with log.span("chat") as chat:
                chat.detail["tools"] = ["search_items"]
            log.flush(StagesRepo(db), thread_id="chat-abc")

        assert client.get("/activity", headers=AUTH).json() == []

    def test_chat_turns_are_still_recorded(self, client, db):
        """Not shown is not the same as not kept. Duration, round count and
        tool list live here and nowhere else."""
        log = StageLog()
        with log.span("chat") as chat:
            chat.detail["tools"] = ["search_items"]
        log.flush(StagesRepo(db), thread_id="chat-abc")

        stored = StagesRepo(db).for_thread("chat-abc")
        assert len(stored) == 1
        assert stored[0].detail["tools"] == ["search_items"]

    def test_a_sync_is_listed_even_beside_chat_turns(self, client, db):
        add_run(db)
        add_stages(db)
        log = StageLog()
        with log.span("chat"):
            pass
        log.flush(StagesRepo(db), thread_id="chat-abc")

        body = client.get("/activity", headers=AUTH).json()
        assert [a["kind"] for a in body] == ["sync"]

    def test_nothing_recorded_yet_is_an_empty_list(self, client, db):
        assert client.get("/activity", headers=AUTH).json() == []

# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A sync without an eligible source ends before any model-related work."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from chief_of_staff.config import Settings
from chief_of_staff.connectors.base import FetchResult
from chief_of_staff.scheduler import jobs
from chief_of_staff.scheduler.jobs import run_sync, sync_in_progress
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, timezone="UTC", code_review_on_sync=False)


@pytest.mark.parametrize("extract", [False, True])
def test_existing_task_with_no_sources_skips_model_work_and_keeps_prior_data(
    monkeypatch, settings, extract
):
    """No source means no useful briefing, even when tasks already exist."""
    from chief_of_staff.briefing import collect as collect_mod
    from chief_of_staff.briefing.extract import Candidate, Intent
    from chief_of_staff.connectors import account_collection
    from chief_of_staff.storage.runs_repo import RunsRepo
    from chief_of_staff.storage.stage_log import latest_progress
    from chief_of_staff.storage.tasks_repo import TasksRepo, task_key
    from chief_of_staff.time_utils import compute_window

    settings.ensure_dirs()
    conn = connect(settings.db_path)
    migrate(conn)
    runs = RunsRepo(conn)
    window = compute_window(settings.timezone)
    runs.start("previous", window)
    runs.save_briefing(
        "previous", narrative="Previous briefing", task_keys=[], local_date="2026-09-24"
    )
    candidate = Candidate("existing-thread", Intent.DO, "Keep this task")
    tasks = TasksRepo(conn)
    tasks.upsert_many([candidate], run_id="previous")
    key = task_key(candidate.cluster_key, candidate.intent)
    task_before = dict(tasks.get(key))
    briefing_before = dict(runs.latest_briefing())
    briefings_before = conn.execute("SELECT COUNT(*) FROM briefings").fetchone()[0]

    model_work: list[str] = []
    monkeypatch.setattr(account_collection, "for_collection", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(collect_mod, "for_collection", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(collect_mod, "_collection_identities", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(
        "chief_of_staff.briefing.associate.associate_tasks", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(jobs, "get_connection", lambda _path: conn)
    monkeypatch.setattr(jobs, "_lemonade_url", lambda _settings: model_work.append("probe") or "")
    monkeypatch.setattr(jobs, "_router", lambda *_args: model_work.append("router") or object())
    monkeypatch.setattr(jobs, "index_pass", lambda *_args: model_work.append("index") or 0)

    def rank_and_compose(*_args, **_kwargs):
        model_work.append("rank")
        return 1, "discarded narrative", False

    monkeypatch.setattr(collect_mod, "rank_and_compose", rank_and_compose)

    finished_with_lock: list[bool] = []
    original_emit = jobs.emit

    def record_finished(event: str, /, **data):
        if event == "sync.finished":
            finished_with_lock.append(sync_in_progress())
        return original_emit(event, **data)

    monkeypatch.setattr(jobs, "emit", record_finished)

    result = run_sync(settings=settings, extract=extract, review=False)

    assert result.outcome == "failed"
    assert model_work == []
    assert dict(tasks.get(key)) == task_before
    assert dict(runs.latest_briefing()) == briefing_before
    assert conn.execute("SELECT COUNT(*) FROM briefings").fetchone()[0] == briefings_before
    assert sync_in_progress() is False
    assert latest_progress() is None
    assert finished_with_lock == [False]


def test_sync_recovers_when_a_connected_source_fetches_nothing(monkeypatch, settings):
    """An empty successful fetch is a quiet day, distinct from no eligible source."""
    from chief_of_staff.briefing import collect as collect_mod

    class QuietSource:
        name = "quiet"

        def fetch(self, _ctx):
            return FetchResult(source=self.name)

    settings.ensure_dirs()
    conn = connect(settings.db_path)
    migrate(conn)
    selected: list[QuietSource] = []
    work: list[str] = []
    source = QuietSource()
    monkeypatch.setattr(
        "chief_of_staff.connectors.account_collection.for_collection",
        lambda *_args, **_kwargs: selected,
    )
    monkeypatch.setattr(collect_mod, "for_collection", lambda *_args, **_kwargs: selected)
    monkeypatch.setattr(collect_mod, "_collection_identities", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(jobs, "get_connection", lambda _path: conn)
    monkeypatch.setattr(jobs, "_lemonade_url", lambda _settings: work.append("probe") or "")
    monkeypatch.setattr(jobs, "_router", lambda *_args: work.append("router") or object())
    monkeypatch.setattr(jobs, "index_pass", lambda *_args, **_kwargs: work.append("index") or 0)

    missing = run_sync(settings=settings, extract=True, review=False)
    selected.append(source)
    result = run_sync(settings=settings, extract=True, review=False)

    assert missing.outcome == "failed"
    assert result.outcome == "ok"
    assert result.briefing
    assert work == ["probe", "router", "index"]
    assert conn.execute("SELECT COUNT(*) FROM briefings").fetchone()[0] == 1


def test_cli_sync_with_no_sources_skips_model_work(monkeypatch, settings):
    """The CLI uses the same early source selection as the scheduler."""
    from chief_of_staff import cli
    from chief_of_staff.briefing.collect import NO_SOURCES_MESSAGE

    settings.ensure_dirs()
    conn = connect(settings.db_path)
    migrate(conn)
    model_work: list[str] = []
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr("chief_of_staff.storage.db.get_connection", lambda _path: conn)
    monkeypatch.setattr(
        "chief_of_staff.connectors.account_collection.for_collection",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(cli, "_router", lambda *_args: model_work.append("router") or object())
    monkeypatch.setattr(jobs, "index_pass", lambda *_args: model_work.append("index") or 0)

    result = CliRunner().invoke(cli.app, ["sync"])

    assert result.exit_code == 0, result.output
    assert " ".join(NO_SOURCES_MESSAGE.split()) in " ".join(result.output.split())
    assert model_work == []

# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A seven-day workbook is a portable usage report."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

import chief_of_staff.usage_export as usage_export
from chief_of_staff.api.app import create_app
from chief_of_staff.api.deps import db_dep, settings_dep
from chief_of_staff.config import Settings
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.settings_repo import SettingsRepo
from chief_of_staff.storage.token_usage_repo import TokenUsageRepo
from chief_of_staff.usage_export import FIELDNAMES, export_usage, usage_window

TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}
NOW = datetime(2026, 12, 16, 14, 30, tzinfo=UTC)


@pytest.fixture(autouse=True)
def stored_token(monkeypatch):
    monkeypatch.setattr("chief_of_staff.api.security.current_token", lambda: TOKEN)


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, api_port=8765, timezone="America/New_York")


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return conn


@pytest.fixture
def downloads(tmp_path):
    path = tmp_path / "Downloads"
    path.mkdir()
    return path


@pytest.fixture
def client(settings, db):
    app = create_app(settings, with_scheduler=False)
    app.dependency_overrides[db_dep] = lambda: db
    app.dependency_overrides[settings_dep] = lambda: settings
    with TestClient(app, base_url="http://127.0.0.1:8765") as test_client:
        yield test_client


def sheet_rows(path: Path, sheet="By task"):
    book = load_workbook(path)
    assert book.sheetnames == ["By task", "Timed calls"]
    ws = book[sheet]
    assert ws.freeze_panes == "A2"
    [table] = ws.tables.values()
    assert table.displayName == {"By task": "ByTask", "Timed calls": "TimedCalls"}[sheet]
    assert table.ref == f"A1:{ws.cell(max(2, ws.max_row), ws.max_column).coordinate}"
    assert table.autoFilter.ref == table.ref
    assert table.tableStyleInfo.name.startswith("TableStyle")
    assert ws.auto_filter.ref is None
    assert all(cell.data_type != "f" for row in ws for cell in row)
    headers, *rows = ws.values
    return [
        dict(zip(headers, row, strict=True))
        for row in rows
        if any(value is not None for value in row)
    ]


def rows_by_task_and_location(path: Path):
    return {(row["Task"], row["Location"]): row for row in sheet_rows(path)}


def test_window_includes_today_and_six_previous_local_days():
    week = usage_window(NOW, "UTC")
    assert week.start.isoformat() == "2026-12-10"
    assert week.end.isoformat() == "2026-12-17"


def test_window_uses_the_configured_zone_across_dst():
    instant = datetime(2026, 3, 9, 0, 30, tzinfo=UTC)
    week = usage_window(instant.astimezone(ZoneInfo("Asia/Tokyo")), "America/New_York")
    assert week.start_at == datetime(2026, 3, 2, 5, tzinfo=UTC)
    assert week.end_at == datetime(2026, 3, 9, 4, tzinfo=UTC)
    assert week == usage_window(instant, "America/New_York")


def test_export_uses_the_half_open_local_week_and_exact_additive_totals(db, downloads):
    week = usage_window(NOW, "UTC")
    repo = TokenUsageRepo(db)
    repo.record("before", "local", at=week.start_at - timedelta(microseconds=1))
    repo.record("rank", "cloud", calls=2, input_tokens=10, output_tokens=1, at=week.start_at)
    repo.record(
        "rank",
        "cloud",
        calls=3,
        input_tokens=20,
        cached_input_tokens=5,
        output_tokens=2,
        at=week.start_at + timedelta(hours=1),
    )
    repo.record(
        "rank",
        "local",
        calls=4,
        input_tokens=30,
        output_tokens=3,
        at=week.end_at - timedelta(microseconds=1),
    )
    repo.record("end", "cloud", at=week.end_at)

    exported = export_usage(db, downloads, now=NOW)

    assert exported.week_start == week.start
    assert exported.week_end == week.end
    assert set(rows_by_task_and_location(exported.path)) == {
        ("Ranking sources", "Cloud"),
        ("Ranking sources", "Local"),
    }
    cloud = rows_by_task_and_location(exported.path)[("Ranking sources", "Cloud")]
    assert "Units" not in cloud
    assert cloud["Model calls"] == 5
    assert cloud["Input"] == 30
    assert cloud["Cached input"] == 5
    assert cloud["Output"] == 3
    assert cloud["Tokens"] == 33


def test_onprem_usage_has_its_own_row(db, downloads):
    week = usage_window(NOW, "UTC")
    repo = TokenUsageRepo(db)
    repo.record("rank", "cloud", input_tokens=10, at=week.start_at)
    repo.record("rank", "cloud", input_tokens=20, onprem=True, at=week.start_at)
    rows = rows_by_task_and_location(export_usage(db, downloads, now=NOW).path)
    assert {key: row["Input"] for key, row in rows.items()} == {
        ("Ranking sources", "Cloud"): 10,
        ("Ranking sources", "On-prem"): 20,
    }


def test_reexports_share_one_report_identity_and_keep_the_latest_snapshot(db, downloads):
    week = usage_window(NOW, "UTC")
    repo = TokenUsageRepo(db)
    repo.record("rank", "cloud", input_tokens=5, at=week.start_at)
    first = export_usage(db, downloads, now=NOW)
    repo.record("rank", "cloud", input_tokens=7, at=week.start_at + timedelta(hours=1))
    second = export_usage(db, downloads, now=NOW + timedelta(minutes=1))

    assert first.path != second.path
    assert first.report_id == second.report_id
    first_row = rows_by_task_and_location(first.path)[("Ranking sources", "Cloud")]
    second_row = rows_by_task_and_location(second.path)[("Ranking sources", "Cloud")]
    assert "Source ID" not in first_row and "Report ID" not in first_row
    assert first.report_id[:12] in first.path.name and first.report_id[:12] in second.path.name
    assert first_row["Input"] == 5
    assert second_row["Input"] == 12


def test_export_aggregates_every_ledger_row_beyond_the_usage_view_limit(db, downloads):
    week = usage_window(NOW, "UTC")
    count = 20_001
    db.executemany(
        """
        INSERT INTO token_usage (
            at, tag, run_id, thread_id, placement, route_to, calls,
            input_tokens, cached_input_tokens, output_tokens, default_used
        ) VALUES (?, 'rank', '', '', 'cloud', '', 1, 2, 1, 3, 0)
        """,
        [(week.start_at.isoformat().replace("+00:00", "Z"),)] * count,
    )

    row = rows_by_task_and_location(export_usage(db, downloads, now=NOW).path)[
        ("Ranking sources", "Cloud")
    ]

    assert row["Model calls"] == count
    assert row["Input"] == count * 2
    assert row["Cached input"] == count
    assert row["Output"] == count * 3
    assert row["Tokens"] == count * 5


def test_source_identity_is_stable_across_connections_and_distinct_per_database(
    db, downloads, tmp_path
):
    other = connect(tmp_path / "cos.db")
    separate = connect(tmp_path / "other.db")
    migrate(separate)

    def source_id(index: int) -> str:
        return SettingsRepo(db if index % 2 else other).usage_export_source_id()

    try:
        with ThreadPoolExecutor(max_workers=8) as executor:
            identifiers = list(executor.map(source_id, range(16)))
        first = export_usage(db, downloads, now=NOW)
        second = export_usage(separate, downloads, now=NOW)
    finally:
        other.close()
        separate.close()

    assert len(set(identifiers)) == 1
    assert first.report_id[:12] in first.path.name
    assert second.report_id[:12] in second.path.name
    assert first.report_id != second.report_id


def test_empty_week_is_one_zero_row_and_tags_cannot_be_excel_formulas(db, downloads):
    empty = export_usage(db, downloads, now=NOW)
    assert list(sheet_rows(empty.path)[0]) == list(FIELDNAMES)
    [empty_row] = sheet_rows(empty.path)
    assert empty_row["Task"] == "No token records"
    assert sheet_rows(empty.path, "Timed calls") == []
    assert empty_row["Location"] is None
    measures = (
        "Model calls",
        "Input",
        "Cached input",
        "Output",
        "Tokens",
    )
    assert all(empty_row[name] == 0 for name in measures)

    TokenUsageRepo(db).record("=SUM(1,1)", "local", at=usage_window(NOW, "UTC").start_at)
    [row] = sheet_rows(export_usage(db, downloads, now=NOW).path)
    assert row["Task"] == "=SUM(1,1)"


def test_failed_workbook_write_removes_only_its_partial_file(db, downloads, monkeypatch):
    created: list[Path] = []

    def fail_save(_book, exported):
        created.append(Path(exported.name))
        exported.write(b"partial")
        raise OSError("disk full")

    monkeypatch.setattr(Workbook, "save", fail_save)

    with pytest.raises(usage_export.UsageExportWriteError):
        export_usage(db, downloads, now=NOW)

    assert created
    assert not created[0].exists()


def test_query_failure_does_not_create_a_partial_workbook(db, downloads, monkeypatch):
    def fail_aggregation(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(usage_export, "_aggregate", fail_aggregation)

    with pytest.raises(sqlite3.OperationalError):
        export_usage(db, downloads, now=NOW)

    assert list(downloads.iterdir()) == []


def test_usage_export_route_requires_authentication_and_writes_one_workbook(
    client, downloads, monkeypatch
):
    assert client.post("/usage/export").status_code == 401
    monkeypatch.setattr("chief_of_staff.api.routes.usage._downloads", lambda: downloads)

    response = client.post("/usage/export", headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["week_start"] < body["week_end"]
    assert Path(body["path"]).parent == downloads
    path = Path(body["path"])
    assert list(downloads.iterdir()) == [path]
    assert path.suffix == ".xlsx"
    assert "timing_path" not in body
    sheet_rows(path)


def test_usage_export_route_sanitizes_download_failures(client, tmp_path, monkeypatch):
    monkeypatch.setattr("chief_of_staff.api.routes.usage._downloads", lambda: tmp_path / "missing")

    response = client.post("/usage/export", headers=AUTH)

    assert response.status_code == 500
    assert response.json()["detail"] == "Could not save usage export to Downloads."


def test_export_matches_panel_including_today_and_separates_timing(
    client, db, downloads, monkeypatch
):
    from chief_of_staff.time_utils import isoformat, utc_now

    monkeypatch.setattr("chief_of_staff.api.routes.usage._downloads", lambda: downloads)
    now = utc_now()
    repo = TokenUsageRepo(db)
    repo.record("chat", "local", calls=2, input_tokens=50, output_tokens=8, at=now)
    repo.record("chat", "cloud", calls=3, input_tokens=20, output_tokens=3, at=now)
    repo.record("old", "local", calls=10, at=now - timedelta(days=8))
    stamp = isoformat(now)
    db.execute(
        "INSERT INTO runs (run_id, trigger, started_at, finished_at, outcome,"
        " window_start, window_end, lookback_hours, latency_ms)"
        " VALUES ('run', 'schedule', ?, ?, 'ok', ?, ?, 24, 2000)",
        (stamp, stamp, stamp, stamp),
    )
    db.execute(
        "INSERT INTO run_stages (run_id, seq, stage, started_at, detail_json) "
        "VALUES ('run', 1, 'chat', ?, ?)",
        (
            stamp,
            '{"inference_calls":{"count":3,"duration_ms":1200,"failed":1},'
            '"tool_calls":{"count":2,"duration_ms":400,"failed":0}}',
        ),
    )
    panel = client.get("/usage", headers=AUTH).json()
    result = client.post("/usage/export", headers=AUTH).json()
    rows = sheet_rows(Path(result["path"]))
    assert list(rows[0]) == [
        "Task",
        "Location",
        "Model calls",
        "Tokens",
        "Input",
        "Cached input",
        "Output",
        "Start date",
        "End date",
        "Exported at (UTC)",
    ]
    assert [(r["Task"], r["Location"], int(r["Model calls"])) for r in rows] == [
        ("Chat", r["placement"].capitalize(), r["calls"]) for r in panel["by_tag"]
    ]
    assert sum(int(r["Tokens"]) for r in rows) == 81
    assert list(downloads.iterdir()) == [Path(result["path"])]
    timed = sheet_rows(Path(result["path"]), "Timed calls")
    assert [(r["Kind"], r["Count"], r["Failed calls"], r["Total time (ms)"]) for r in timed] == [
        ("Inference", 3, 1, 1200),
        ("Tools", 2, 0, 400),
    ]
    for row in rows + timed:
        assert row["Start date"].date().isoformat() == result["week_start"]
        assert (row["End date"].date() + timedelta(days=1)).isoformat() == result["week_end"]
        assert isinstance(row["Exported at (UTC)"], datetime)
        assert row["Exported at (UTC)"] == rows[0]["Exported at (UTC)"]


def test_task_labels_and_order_match_the_panel(db, downloads):
    repo = TokenUsageRepo(db)
    for tag in ("associate", "dictate", "classify", "extract", "code_review", "summarize"):
        repo.record(tag, "local", at=NOW)
    rows = sheet_rows(export_usage(db, downloads, now=NOW).path)
    assert [r["Task"] for r in rows] == [
        "Data ingestion",
        "Searching",
        "Summarizing",
        "Code review",
        "Assigning projects",
        "Dictate",
    ]

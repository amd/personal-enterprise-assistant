# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A completed UTC-week CSV is a portable usage report."""

from __future__ import annotations

import csv
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

import chief_of_staff.usage_export as usage_export
from chief_of_staff.api.app import create_app
from chief_of_staff.api.deps import db_dep, settings_dep
from chief_of_staff.config import Settings
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.settings_repo import SettingsRepo
from chief_of_staff.storage.token_usage_repo import TokenUsageRepo
from chief_of_staff.usage_export import FIELDNAMES, completed_week, export_usage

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


def csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as exported:
        return list(csv.DictReader(exported))


def rows_by_job_and_placement(path: Path) -> dict[tuple[str, str], dict[str, str]]:
    return {(row["job"], row["placement"]): row for row in csv_rows(path)}


def test_completed_week_is_the_latest_full_monday_through_sunday_utc():
    week = completed_week(NOW)

    assert week.start.isoformat() == "2026-12-07"
    assert week.end.isoformat() == "2026-12-14"


def test_completed_week_uses_the_utc_instant_at_a_timezone_offset_monday_boundary():
    instant = datetime(2026, 6, 15, 0, 30, tzinfo=UTC)
    tokyo = instant.astimezone(ZoneInfo("Asia/Tokyo"))
    new_york = instant.astimezone(ZoneInfo("America/New_York"))

    assert completed_week(tokyo) == completed_week(new_york)
    assert completed_week(tokyo).start.isoformat() == "2026-06-08"


def test_export_uses_the_half_open_completed_utc_week_and_exact_additive_totals(db, downloads):
    week = completed_week(NOW)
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
    assert set(rows_by_job_and_placement(exported.path)) == {("rank", "cloud"), ("rank", "local")}
    cloud = rows_by_job_and_placement(exported.path)[("rank", "cloud")]
    assert cloud["units"] == "2"
    assert cloud["calls"] == "5"
    assert cloud["input_tokens"] == "30"
    assert cloud["cached_input_tokens"] == "5"
    assert cloud["output_tokens"] == "3"
    assert cloud["total_tokens"] == "33"


def test_reexports_share_one_report_identity_and_keep_the_latest_snapshot(db, downloads):
    week = completed_week(NOW)
    repo = TokenUsageRepo(db)
    repo.record("rank", "cloud", input_tokens=5, at=week.start_at)
    first = export_usage(db, downloads, now=NOW)
    repo.record("rank", "cloud", input_tokens=7, at=week.start_at + timedelta(hours=1))
    second = export_usage(db, downloads, now=NOW + timedelta(minutes=1))

    assert first.path != second.path
    assert first.report_id == second.report_id
    first_row = rows_by_job_and_placement(first.path)[("rank", "cloud")]
    second_row = rows_by_job_and_placement(second.path)[("rank", "cloud")]
    assert first_row["source_id"] == second_row["source_id"]
    assert first_row["report_id"] == second_row["report_id"] == first.report_id
    assert first_row["input_tokens"] == "5"
    assert second_row["input_tokens"] == "12"


def test_export_aggregates_every_ledger_row_beyond_the_usage_view_limit(db, downloads):
    week = completed_week(NOW)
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

    row = rows_by_job_and_placement(export_usage(db, downloads, now=NOW).path)[("rank", "cloud")]

    assert row["units"] == str(count)
    assert row["calls"] == str(count)
    assert row["input_tokens"] == str(count * 2)
    assert row["cached_input_tokens"] == str(count)
    assert row["output_tokens"] == str(count * 3)
    assert row["total_tokens"] == str(count * 5)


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
    first_row = csv_rows(first.path)[0]
    second_row = csv_rows(second.path)[0]
    assert first_row["source_id"] == identifiers[0]
    assert first_row["source_id"] != second_row["source_id"]
    assert first.report_id != second.report_id


def test_empty_week_is_one_zero_row_and_tags_cannot_be_excel_formulas(db, downloads):
    empty = export_usage(db, downloads, now=NOW)
    assert list(csv_rows(empty.path)[0]) == list(FIELDNAMES)
    [empty_row] = csv_rows(empty.path)
    assert empty_row["job"] == ""
    assert empty_row["placement"] == ""
    measures = (
        "units",
        "calls",
        "input_tokens",
        "cached_input_tokens",
        "output_tokens",
        "total_tokens",
    )
    assert all(empty_row[name] == "0" for name in measures)

    TokenUsageRepo(db).record("=SUM(1,1)", "local", at=completed_week(NOW).start_at)
    [row] = csv_rows(export_usage(db, downloads, now=NOW).path)
    assert row["job"] == "'=SUM(1,1)"


def test_failed_csv_write_removes_only_its_partial_file(db, downloads, monkeypatch):
    created: list[Path] = []

    class FailingWriter:
        def __init__(self, exported, **_kwargs):
            created.append(Path(exported.name))

        def writeheader(self):
            return None

        def writerow(self, _row):
            raise OSError("disk full")

    monkeypatch.setattr(usage_export.csv, "DictWriter", FailingWriter)

    with pytest.raises(usage_export.UsageExportWriteError):
        export_usage(db, downloads, now=NOW)

    assert created
    assert not created[0].exists()


def test_query_failure_does_not_create_a_header_only_csv(db, downloads, monkeypatch):
    def fail_aggregation(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(usage_export, "_aggregate", fail_aggregation)

    with pytest.raises(sqlite3.OperationalError):
        export_usage(db, downloads, now=NOW)

    assert list(downloads.iterdir()) == []


def test_usage_export_route_requires_authentication_and_writes_utf8_csv(
    client, downloads, monkeypatch
):
    assert client.post("/usage/export").status_code == 401
    monkeypatch.setattr("chief_of_staff.api.routes.usage._downloads", lambda: downloads)

    response = client.post("/usage/export", headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["week_start"] < body["week_end"]
    assert Path(body["path"]).parent == downloads
    assert Path(body["path"]).read_bytes().startswith(b"\xef\xbb\xbf")


def test_usage_export_route_sanitizes_download_failures(client, tmp_path, monkeypatch):
    monkeypatch.setattr("chief_of_staff.api.routes.usage._downloads", lambda: tmp_path / "missing")

    response = client.post("/usage/export", headers=AUTH)

    assert response.status_code == 500
    assert response.json()["detail"] == "Could not save usage export to Downloads."

# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A portable weekly snapshot of the application's usage ledger."""

from __future__ import annotations

import csv
import sqlite3
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID, uuid5

from .storage.db import guard
from .storage.settings_repo import SettingsRepo
from .time_utils import isoformat, utc_now

FIELDNAMES = (
    "schema_version",
    "source_id",
    "report_id",
    "week_start",
    "week_end_exclusive",
    "timezone",
    "exported_at",
    "job",
    "placement",
    "units",
    "calls",
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "total_tokens",
)


class UsageExportWriteError(OSError):
    """The CSV could not be saved for the person who requested it."""


@dataclass(frozen=True, slots=True)
class Week:
    """A Monday-to-Monday UTC reporting range."""

    start: date
    end: date

    @property
    def start_at(self) -> datetime:
        return datetime(self.start.year, self.start.month, self.start.day, tzinfo=UTC)

    @property
    def end_at(self) -> datetime:
        return datetime(self.end.year, self.end.month, self.end.day, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class UsageExport:
    """The saved CSV and the reporting range it represents."""

    path: Path
    week_start: date
    week_end: date
    report_id: str


def completed_week(now: datetime | None = None) -> Week:
    """Return the latest Monday-through-Sunday week that has fully ended."""
    reference = now or utc_now()
    if reference.tzinfo is None:
        raise ValueError("Reporting time must be timezone-aware.")
    today = reference.astimezone(UTC).date()
    end = today - timedelta(days=today.weekday())
    return Week(start=end - timedelta(days=7), end=end)


def export_usage(
    conn: sqlite3.Connection,
    downloads: Path,
    *,
    now: datetime | None = None,
) -> UsageExport:
    """Write the current completed-week ledger snapshot into ``downloads``."""
    exported_at = now or utc_now()
    week = completed_week(exported_at)
    source_id = SettingsRepo(conn).usage_export_source_id()
    report_id = str(uuid5(UUID(source_id), f"usage-export:{week.start}:{week.end}"))
    metadata = {
        "schema_version": "1",
        "source_id": source_id,
        "report_id": report_id,
        "week_start": week.start.isoformat(),
        "week_end_exclusive": week.end.isoformat(),
        "timezone": "UTC",
        "exported_at": isoformat(exported_at),
    }
    rows = _aggregate(conn, week)
    path: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8-sig",
            newline="",
            dir=downloads,
            prefix=f"Chief-of-Staff-usage-{week.start}-",
            suffix=".csv",
            delete=False,
        ) as exported:
            path = Path(exported.name)
            writer = csv.DictWriter(exported, fieldnames=FIELDNAMES)
            writer.writeheader()
            for row in rows:
                writer.writerow({**metadata, **row})
    except OSError as exc:
        if path is not None:
            with suppress(OSError):
                path.unlink(missing_ok=True)
        raise UsageExportWriteError("Could not write usage export.") from exc
    if path is None:  # pragma: no cover - NamedTemporaryFile returns or raises.
        raise UsageExportWriteError("Could not write usage export.")
    return UsageExport(path, week.start, week.end, report_id)


def _aggregate(conn: sqlite3.Connection, week: Week) -> list[dict[str, str | int]]:
    """Group every ledger entry in the half-open UTC reporting range."""
    # Stored UTC timestamps can have fractional seconds before their trailing Z.
    # A boundary without Z compares correctly to both fractional and whole seconds.
    with guard(conn):
        records = conn.execute(
            """
            SELECT tag AS job, placement, COUNT(*) AS units,
                   COALESCE(SUM(calls), 0) AS calls,
                   COALESCE(SUM(input_tokens), 0) AS input_tokens,
                   COALESCE(SUM(cached_input_tokens), 0) AS cached_input_tokens,
                   COALESCE(SUM(output_tokens), 0) AS output_tokens
              FROM token_usage
             WHERE at >= ? AND at < ?
             GROUP BY tag, placement
             ORDER BY tag, placement
            """,
            (f"{week.start}T00:00:00", f"{week.end}T00:00:00"),
        ).fetchall()
    if not records:
        return [
            {
                "job": "",
                "placement": "",
                "units": 0,
                "calls": 0,
                "input_tokens": 0,
                "cached_input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
            }
        ]
    rows: list[dict[str, str | int]] = []
    for record in records:
        input_tokens = int(record["input_tokens"])
        output_tokens = int(record["output_tokens"])
        rows.append(
            {
                "job": _safe_cell(str(record["job"])),
                "placement": _safe_cell(str(record["placement"])),
                "units": int(record["units"]),
                "calls": int(record["calls"]),
                "input_tokens": input_tokens,
                "cached_input_tokens": int(record["cached_input_tokens"]),
                "output_tokens": output_tokens,
                # Cached input is already part of input_tokens.
                "total_tokens": input_tokens + output_tokens,
            }
        )
    return rows


def _safe_cell(value: str) -> str:
    """Keep a value from becoming an Excel formula when the CSV opens."""
    if value.lstrip().startswith(("=", "+", "-", "@")):
        return f"'{value}"
    return value

# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A portable weekly snapshot of the application's usage ledger."""

from __future__ import annotations

import csv
import json
import sqlite3
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from .config import Tag
from .storage.db import guard
from .storage.settings_repo import SettingsRepo
from .time_utils import isoformat, utc_now

if TYPE_CHECKING:
    from .api.schemas import CallMetrics

ACTIVITY_LABELS: dict[str, str] = json.loads(
    Path(__file__).with_name("activity_labels.json").read_text(encoding="utf-8")
)
TASK_ORDER = {tag.value: index for index, tag in enumerate(Tag)}
DATES = ("Start date", "End date", "Exported at (UTC)")
FIELDNAMES = (
    "Task",
    "Location",
    "Model calls",
    "Tokens",
    "Input",
    "Cached input",
    "Output",
    *DATES,
)
TIMING_FIELDS = ("Kind", "Count", "Total time (ms)", "Failed calls", *DATES)


class UsageExportWriteError(OSError):
    """The CSV could not be saved for the person who requested it."""


@dataclass(frozen=True, slots=True)
class Week:
    """Local calendar dates with an exclusive end."""

    start: date
    end: date
    zone: ZoneInfo

    @property
    def start_at(self) -> datetime:
        return datetime(
            self.start.year, self.start.month, self.start.day, tzinfo=self.zone
        ).astimezone(UTC)

    @property
    def end_at(self) -> datetime:
        return datetime(self.end.year, self.end.month, self.end.day, tzinfo=self.zone).astimezone(
            UTC
        )


@dataclass(frozen=True, slots=True)
class UsageExport:
    """The saved CSV and the reporting range it represents."""

    path: Path
    week_start: date
    week_end: date
    report_id: str
    timing_path: Path | None


def usage_window(now: datetime, timezone: str, days: int = 7) -> Week:
    """The same local calendar days as the Tokens panel, including today."""
    if now.tzinfo is None:
        raise ValueError("Reporting time must be timezone-aware.")
    zone = ZoneInfo(timezone)
    end = now.astimezone(zone).date() + timedelta(days=1)
    return Week(start=end - timedelta(days=days), end=end, zone=zone)


def export_usage(
    conn: sqlite3.Connection,
    downloads: Path,
    *,
    now: datetime | None = None,
    timezone: str = "UTC",
    metrics: CallMetrics | None = None,
) -> UsageExport:
    """Write the current seven-day ledger snapshot into ``downloads``."""
    exported_at = now or utc_now()
    week = usage_window(exported_at, timezone)
    source_id = SettingsRepo(conn).usage_export_source_id()
    report_id = str(uuid5(UUID(source_id), f"usage-export:{week.start}:{week.end}:{timezone}"))
    metadata = {
        "Start date": week.start.isoformat(),
        "End date": (week.end - timedelta(days=1)).isoformat(),
        "Exported at (UTC)": isoformat(exported_at),
    }
    rows = _aggregate(conn, week)
    path: Path | None = None
    timing_path: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8-sig",
            newline="",
            dir=downloads,
            prefix=f"Chief-of-Staff-usage-{week.start}-{report_id[:12]}-",
            suffix=".csv",
            delete=False,
        ) as exported:
            path = Path(exported.name)
            writer = csv.DictWriter(exported, fieldnames=FIELDNAMES)
            writer.writeheader()
            for row in rows:
                writer.writerow({**metadata, **row})
        # Timers cover whole stages, so never attribute them to a task or location.
        if metrics is not None:
            with path.with_suffix(".timed-calls.csv").open(
                "x", encoding="utf-8-sig", newline=""
            ) as timed:
                timing_path = Path(timed.name)
                writer = csv.DictWriter(timed, fieldnames=TIMING_FIELDS)
                writer.writeheader()
                for kind, metric in (
                    ("Inference", metrics.inference_calls),
                    ("Tools", metrics.tool_calls),
                ):
                    writer.writerow(
                        {
                            **metadata,
                            "Kind": kind,
                            "Count": metric.count,
                            "Total time (ms)": metric.duration_ms,
                            "Failed calls": metric.failed,
                        }
                    )
    except OSError as exc:
        for created in (path, timing_path):
            if created is not None:
                with suppress(OSError):
                    created.unlink(missing_ok=True)
        raise UsageExportWriteError("Could not write usage export.") from exc
    return UsageExport(path, week.start, week.end, report_id, timing_path)


def _aggregate(conn: sqlite3.Connection, week: Week) -> list[dict[str, str | int]]:
    """Group every ledger entry in the half-open UTC reporting range."""
    # Stored UTC timestamps can have fractional seconds before their trailing Z.
    # A boundary without Z compares correctly to both fractional and whole seconds.
    with guard(conn):
        records = conn.execute(
            """
            SELECT tag, placement,
                   COALESCE(SUM(calls), 0) AS calls,
                   COALESCE(SUM(input_tokens), 0) AS input_tokens,
                   COALESCE(SUM(cached_input_tokens), 0) AS cached_input_tokens,
                   COALESCE(SUM(output_tokens), 0) AS output_tokens
              FROM token_usage
             WHERE at >= ? AND at < ?
             GROUP BY tag, placement
             ORDER BY tag, placement
            """,
            (isoformat(week.start_at).removesuffix("Z"), isoformat(week.end_at).removesuffix("Z")),
        ).fetchall()
    if not records:
        return [
            {
                "Task": "No token records",
                "Location": "",
                "Model calls": 0,
                "Input": 0,
                "Cached input": 0,
                "Output": 0,
                "Tokens": 0,
            }
        ]
    rows: list[dict[str, str | int]] = []
    for record in sorted(records, key=lambda r: TASK_ORDER.get(r["tag"], len(TASK_ORDER))):
        tag = str(record["tag"])
        label = ACTIVITY_LABELS.get(tag, tag[:1].upper() + tag[1:].replace("_", " "))
        input_tokens = int(record["input_tokens"])
        output_tokens = int(record["output_tokens"])
        rows.append(
            {
                "Task": _safe_cell(label),
                "Location": _safe_cell(str(record["placement"]).capitalize()),
                "Model calls": int(record["calls"]),
                "Input": input_tokens,
                "Cached input": int(record["cached_input_tokens"]),
                "Output": output_tokens,
                "Tokens": input_tokens + output_tokens,
            }
        )
    return rows


def _safe_cell(value: str) -> str:
    """Keep a value from becoming an Excel formula when the CSV opens."""
    if value.lstrip().startswith(("=", "+", "-", "@")):
        return f"'{value}"
    return value

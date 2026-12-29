# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A portable weekly snapshot of the application's usage ledger."""

from __future__ import annotations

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
    from openpyxl.worksheet.worksheet import Worksheet

    from .api.schemas import CallMetrics

ACTIVITY_LABELS: dict[str, str] = json.loads(
    Path(__file__).with_name("activity_labels.json").read_text(encoding="utf-8")
)
# Match useModels: historical dictation appears after the active assignments.
TASK_ORDER = {tag.value: index for index, tag in enumerate(Tag) if tag != Tag.DICTATE}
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
    """The workbook could not be saved for the person who requested it."""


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
    """The saved workbook and the reporting range it represents."""

    path: Path
    week_start: date
    week_end: date
    report_id: str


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
    from openpyxl import Workbook

    exported_at = now or utc_now()
    week = usage_window(exported_at, timezone)
    source_id = SettingsRepo(conn).usage_export_source_id()
    report_id = str(uuid5(UUID(source_id), f"usage-export:{week.start}:{week.end}:{timezone}"))
    # Excel dates have no time zone. Convert the instant to UTC before dropping the offset.
    dates = (
        week.start,
        week.end - timedelta(days=1),
        exported_at.astimezone(UTC).replace(tzinfo=None),
    )
    rows = _aggregate(conn, week)
    book = Workbook()
    tasks = book.active
    tasks.title = "By task"
    tasks.append(FIELDNAMES)
    for row in rows:
        tasks.append([row[key] for key in FIELDNAMES[: -len(DATES)]] + list(dates))
    # Timers cover whole stages and cannot be attributed to one task or location.
    timed = book.create_sheet("Timed calls")
    timed.append(TIMING_FIELDS)
    if metrics is not None:
        for kind, metric in (("Inference", metrics.inference_calls), ("Tools", metrics.tool_calls)):
            timed.append((kind, metric.count, metric.duration_ms, metric.failed, *dates))
    _add_table(tasks, "ByTask")
    _add_table(timed, "TimedCalls")

    path: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w+b",
            dir=downloads,
            prefix=f"Chief-of-Staff-usage-{week.start}-{report_id[:12]}-",
            suffix=".xlsx",
            delete=False,
        ) as exported:
            path = Path(exported.name)
            book.save(exported)
    except OSError as exc:
        if path is not None:
            with suppress(OSError):
                path.unlink(missing_ok=True)
        raise UsageExportWriteError("Could not write usage export.") from exc
    return UsageExport(path, week.start, week.end, report_id)


def _add_table(sheet: Worksheet, name: str) -> None:
    from openpyxl.worksheet.table import Table, TableStyleInfo

    # An empty Excel table has one blank data row, not a zero measurement.
    last = sheet.cell(max(sheet.max_row, 2), sheet.max_column)
    table = Table(displayName=name, ref=f"A1:{last.coordinate}")
    table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
    sheet.add_table(table)
    sheet.freeze_panes = "A2"
    for header, *cells in sheet.columns:
        width = max(15, len(header.value) + 6)
        for cell in cells:
            if isinstance(cell.value, str):
                # Treat task labels as literal text even if they start with '='.
                cell.data_type = "s"
                width = max(width, len(cell.value) + 3)
            elif isinstance(cell.value, datetime):
                cell.number_format = "yyyy-mm-dd hh:mm:ss.000"
                width = 29
            elif isinstance(cell.value, date):
                cell.number_format = "yyyy-mm-dd"
            elif isinstance(cell.value, int):
                cell.number_format = "#,##0"
                width = max(width, len(f"{cell.value:,}") + 3)
        sheet.column_dimensions[header.column_letter].width = min(width, 60)


def _aggregate(conn: sqlite3.Connection, week: Week) -> list[dict[str, str | int]]:
    """Group every ledger entry in the half-open UTC reporting range."""
    # Stored UTC timestamps can have fractional seconds before their trailing Z.
    # A boundary without Z compares correctly to both fractional and whole seconds.
    with guard(conn):
        records = conn.execute(
            """
            SELECT tag, CASE WHEN onprem THEN 'On-prem' WHEN placement = 'cloud'
                             THEN 'Cloud' ELSE 'Local' END AS location,
                   COALESCE(SUM(calls), 0) AS calls,
                   COALESCE(SUM(input_tokens), 0) AS input_tokens,
                   COALESCE(SUM(cached_input_tokens), 0) AS cached_input_tokens,
                   COALESCE(SUM(output_tokens), 0) AS output_tokens
              FROM token_usage
             WHERE at >= ? AND at < ?
             GROUP BY tag, placement, onprem
             ORDER BY tag, placement, onprem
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
                "Task": label,
                "Location": str(record["location"]),
                "Model calls": int(record["calls"]),
                "Input": input_tokens,
                "Cached input": int(record["cached_input_tokens"]),
                "Output": output_tokens,
                "Tokens": input_tokens + output_tokens,
            }
        )
    return rows

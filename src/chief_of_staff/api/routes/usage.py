# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What the models cost, aggregated so a person can act on it.

The PRD's last unmet line is "Record briefing latency and cloud token usage per
briefing". Latency has been in ``runs.latency_ms`` since the first migration;
the three token columns beside it read zero on all 21 real runs because nothing
wrote them. ``storage/token_usage_repo.py`` is now the writer. This is the
read.

**Which source, and why.** Two exist. Lemonade appends a per-request usage log
to ``~/.config/lemonade/usage/``, and the router already hands every completion
to an ``on_complete`` callback. The log is the tempting one -- it is free and
already running -- and it is the wrong one to build on:

* it records ``model`` and ``backend`` but never the calling tag, and on this
  install ``amdoai.gpt-6-sol`` serves ``rank``, ``code_review`` and ``chat``
  while ``Qwen3-8B-GGUF`` serves ``classify`` and ``extract``, so every
  ``chat.completions`` row in a real day is ambiguous between at least two
  tags. "Which task types are expensive" cannot be answered from it.
* it carries no run id, and ``session_id`` was null on all 98 rows of a real
  day, so "per briefing" cannot be answered from it either.

The callback knows both, so the ledger is authoritative and the log is a
cross-check for what the ledger structurally cannot see -- failed calls,
embeddings, and other clients of the same sidecar. ``models/usage_log.py``
carries that argument in full.

**Aggregated, not dumped.** A chat turn is seven tool-calling rounds whose
input grows 1,587 -> 53,211 as the transcript compounds. Returning those as
seven events would make one question the user asked look like seven ordinary
ones, so a turn is one unit carrying a ``calls`` count. And nothing here leads
with output tokens: the same measured turn produced 616 of them against
260,046 input, about 420 in per 1 out. Context is the cost, and a view that
totalled "tokens" or emphasised output would actively mislead.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query
from pydantic import ValidationError

from ...config import Settings
from ...downloads import downloads_dir as _downloads
from ...models.usage_log import LogReport
from ...storage.token_usage_repo import UsageUnit
from ...time_utils import isoformat, utc_now
from ...usage_export import export_usage
from ..deps import Config, Db
from ..schemas import CallMetrics, UsageExport, UsageReport

router = APIRouter(tags=["usage"])

# The default window. A week, because "is today unusual" needs something to be
# unusual against, and a day on its own cannot say.
DEFAULT_DAYS = 7
MAX_DAYS = 90

# A chat turn above this many rounds is worth surfacing. Set from measurement
# rather than taste: the one real multi-round turn on this machine took seven,
# and each extra round re-sends the whole transcript -- the seventh round alone
# cost 53,211 input tokens against the first round's 1,587.
LONG_TURN_CALLS = 5

# Runs to report individually. Four a day is generous for a product whose
# scheduled pass is once a morning, and it keeps one payload bounded.
RUNS_PER_DAY = 4


@dataclass
class _Bucket:
    """A mutable accumulator. Only its rendered form leaves this module."""

    units: int = 0
    calls: int = 0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    fell_through: int = 0

    def add(self, unit: UsageUnit) -> None:
        self.units += 1
        self.calls += unit.calls
        self.input_tokens += unit.input_tokens
        self.cached_input_tokens += unit.cached_input_tokens
        self.output_tokens += unit.output_tokens
        self.fell_through += int(unit.default_used)

    def totals(self) -> dict[str, int]:
        return {
            "units": self.units,
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "output_tokens": self.output_tokens,
        }


def _call_metrics(conn: sqlite3.Connection, since: datetime) -> CallMetrics | None:
    """Return None until a stage has measurements, keeping zero distinct from missing."""
    totals = None
    rows = conn.execute(
        "SELECT detail_json FROM run_stages WHERE started_at >= ?", (isoformat(since),)
    )
    for row in rows:
        try:
            metrics = CallMetrics.model_validate_json(row["detail_json"], strict=True)
        except ValidationError:
            # Older stages have no call counters. Never infer them from token records.
            continue
        if totals is None:
            totals = metrics
        else:
            totals.inference_calls.add(metrics.inference_calls)
            totals.tool_calls.add(metrics.tool_calls)
    return totals


def window_start(settings: Settings, days: int) -> datetime:
    """The UTC moment a ``days``-long *local* window begins.

    Local midnight ``days - 1`` ago, so "7 days" means seven calendar days
    including today rather than a rolling 168 hours ending now. The two differ
    by however far into today it is, which is exactly the difference between
    "this week" and "the last week" to a person reading it.
    """
    zone = ZoneInfo(settings.timezone)
    midnight = datetime.now(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    return (midnight - timedelta(days=days - 1)).astimezone(UTC)


def _by_day(units: list[UsageUnit], tz: str, days: int) -> list[dict[str, Any]]:
    """One row per local day, newest first, including days with no spend.

    Bucketed in the user's timezone rather than UTC: a 7am briefing in Los
    Angeles is 14:00Z, which lands on the right UTC day by luck here and on
    the wrong one for anyone east of Greenwich. Empty days are emitted rather
    than skipped, because a day with no spend is a fact and dropping the row
    makes it look like a day that did not happen.
    """
    zone = ZoneInfo(tz)
    buckets: dict[str, dict[str, _Bucket]] = defaultdict(
        lambda: {"cloud": _Bucket(), "local": _Bucket()}
    )
    for unit in units:
        key = unit.at.astimezone(zone).strftime("%Y-%m-%d")
        buckets[key][unit.placement].add(unit)

    today = datetime.now(zone).date()
    rows: list[dict[str, Any]] = []
    for offset in range(days):
        day = (today - timedelta(days=offset)).strftime("%Y-%m-%d")
        rows.append(
            {
                "date": day,
                "cloud": buckets[day]["cloud"].totals(),
                "local": buckets[day]["local"].totals(),
            }
        )
    return rows


@dataclass
class _RunSpend:
    """One run's spend, split the way the `runs` columns split it.

    Cloud input and output stay apart because they are priced differently;
    local is one number because the column it mirrors is one column, and
    claiming a split the schema never had would be precision we do not have.
    """

    cloud_input: int = 0
    cloud_cached: int = 0
    cloud_output: int = 0
    local_total: int = 0

    def add(self, unit: UsageUnit) -> None:
        if unit.placement == "cloud":
            self.cloud_input += unit.input_tokens
            self.cloud_cached += unit.cached_input_tokens
            self.cloud_output += unit.output_tokens
        else:
            self.local_total += unit.total_tokens


def _spend_by_run(units: list[UsageUnit]) -> dict[str, _RunSpend]:
    """Per-run totals, from the ledger rather than from the ``runs`` columns.

    Those columns are a roll-up written at the end of a pass, so a run that
    crashed after spending, or one older than the migration that introduced
    the ledger, reports zero from them and the truth from here.
    """
    spend: dict[str, _RunSpend] = defaultdict(_RunSpend)
    for unit in units:
        if unit.run_id:
            spend[unit.run_id].add(unit)
    return spend


def _runs(
    conn: sqlite3.Connection,
    spend: dict[str, _RunSpend],
    *,
    since: datetime,
    limit: int,
) -> list[dict[str, Any]]:
    """Every run in the window, with what the ledger says it spent.

    Driven by the window rather than by the ledger, so a briefing that
    recorded nothing still appears -- with zeros, which is the honest
    rendering of "no model spend was recorded for this pass" and the shape in
    which a broken recorder or an unreachable Lemonade becomes visible. The
    alternative, listing only runs with ledger rows, would make a run that
    spent nothing and a run that failed to record indistinguishable by
    omitting both.
    """
    rows = conn.execute(
        "SELECT run_id, trigger, started_at, outcome, latency_ms FROM runs "
        "WHERE started_at >= ? ORDER BY started_at DESC LIMIT ?",
        (isoformat(since), limit),
    ).fetchall()

    out: list[dict[str, Any]] = []
    for row in rows:
        run_id = str(row["run_id"])
        totals = spend.get(run_id, _RunSpend())
        out.append(
            {
                "run_id": run_id,
                "trigger": str(row["trigger"]),
                "started_at": str(row["started_at"]),
                "outcome": row["outcome"],
                "latency_ms": row["latency_ms"],
                "cloud_input_tokens": totals.cloud_input,
                "cloud_cached_input_tokens": totals.cloud_cached,
                "cloud_output_tokens": totals.cloud_output,
                "local_tokens": totals.local_total,
            }
        )
    return out



def _by_model(log: LogReport) -> list[dict[str, Any]]:
    """Per-model spend and speed, straight from the log.

    Empty when the log is unavailable rather than fabricated from the ledger:
    the ledger has no timings at all, and a latency table silently sourced
    from something that never measured latency would be worse than no table.
    """
    return [
        {
            "model": row.model,
            "backend": row.backend,
            "calls": row.calls,
            "failed_calls": row.failed_calls,
            "input_tokens": row.input_tokens,
            "cached_input_tokens": row.cached_input_tokens,
            "output_tokens": row.output_tokens,
            "duration_ms_median": row.duration_ms_median,
            "duration_ms_max": row.duration_ms_max,
            "ttft_ms_median": row.ttft_ms_median,
            "ttft_ms_samples": row.ttft_ms_samples,
            "tokens_per_second_median": row.tokens_per_second_median,
            "tokens_per_second_samples": row.tokens_per_second_samples,
        }
        for row in log.by_model
    ]


def _cross_check(log: LogReport, ledger_cloud_input: int) -> dict[str, Any]:
    """The log's independent totals, or why they are unavailable."""
    if not log.available:
        return {
            "available": False,
            "detail": log.detail,
            "cloud_calls": 0,
            "cloud_failed_calls": 0,
            "cloud_input_tokens": 0,
            "cloud_cached_input_tokens": 0,
            "cloud_output_tokens": 0,
            "local_input_tokens": 0,
            "embedding_input_tokens": 0,
            "cloud_input_token_delta": 0,
        }
    return {
        "available": True,
        "detail": log.detail,
        "cloud_calls": log.cloud.calls,
        "cloud_failed_calls": log.cloud.failed_calls,
        "cloud_input_tokens": log.cloud.input_tokens,
        "cloud_cached_input_tokens": log.cloud.cached_input_tokens,
        "cloud_output_tokens": log.cloud.output_tokens,
        "local_input_tokens": log.local.input_tokens,
        "embedding_input_tokens": log.embedding_input_tokens,
        # Reported as a difference rather than judged. The two are *expected*
        # to disagree -- the log also counts embeddings, failed calls and any
        # other client of the same Lemonade -- so calling one of them wrong
        # would assert an equality that was never true.
        "cloud_input_token_delta": log.cloud.input_tokens - ledger_cloud_input,
    }


@router.post("/usage/export", response_model=UsageExport)
def export_weekly_usage(conn: Db) -> UsageExport:
    """Save the most recently completed UTC-week ledger snapshot as CSV."""
    try:
        exported = export_usage(conn, _downloads())
    except OSError as exc:
        raise HTTPException(500, "Could not save usage export to Downloads.") from exc
    return UsageExport(
        path=str(exported.path),
        week_start=exported.week_start,
        week_end=exported.week_end,
        report_id=exported.report_id,
    )


@router.get("/usage", response_model=UsageReport)
def usage(
    conn: Db,
    settings: Config,
    days: int = Query(DEFAULT_DAYS, ge=1, le=MAX_DAYS),
) -> dict[str, Any]:
    """Token spend over the last ``days`` local days."""
    from ...models.usage_log import read_since
    from ...storage.token_usage_repo import TokenUsageRepo

    since = window_start(settings, days)
    units = TokenUsageRepo(conn).units_since(since)

    cloud, local = _Bucket(), _Bucket()
    per_tag: dict[tuple[str, str], _Bucket] = defaultdict(_Bucket)
    for unit in units:
        (cloud if unit.placement == "cloud" else local).add(unit)
        per_tag[(unit.tag, unit.placement)].add(unit)

    tag_rows: list[dict[str, Any]] = [
        {
            "tag": tag,
            "placement": placement,
            **bucket.totals(),
            "fell_through": bucket.fell_through,
        }
        for (tag, placement), bucket in per_tag.items()
    ]
    by_tag = sorted(
        tag_rows,
        # Cloud first, then by input tokens. One list sorted by raw tokens
        # would rank a chatty local model above the cloud call that actually
        # cost money, which is the opposite of the ordering this answers.
        key=lambda row: (row["placement"] != "cloud", -int(row["input_tokens"])),
    )

    spend = _spend_by_run(units)
    log = read_since(since)

    return {
        "days": days,
        "since": isoformat(since),
        "until": isoformat(utc_now()),
        "timezone": settings.timezone,
        "cloud": cloud.totals(),
        "local": local.totals(),
        "by_tag": by_tag,
        "by_day": _by_day(units, settings.timezone, days),
        "runs": _runs(
            conn,
            spend,
            since=since,
            limit=days * RUNS_PER_DAY,
        ),
        "by_model": _by_model(log),
        "cross_check": _cross_check(log, cloud.input_tokens),
        "call_metrics": _call_metrics(conn, since),
    }

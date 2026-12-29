# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What each unit of model work cost, attributed to the tag that spent it.

The PRD asks for "cloud token usage per briefing". The three columns that were
meant to hold it -- ``runs.cloud_input_tokens``, ``runs.cloud_output_tokens``,
``runs.local_tokens`` -- have existed since migration 001 and read zero on
every one of the 21 real runs in the store, because no code ever wrote them.

This is the writer, and it deliberately keeps a *ledger* rather than only
those three totals. Three columns on ``runs`` cannot answer "which task types
are expensive", cannot see a chat turn at all (chat writes no run row), and
cannot distinguish spend that landed on the assigned model from spend that
fell through to the default. The ledger answers all three, and ``runs`` is
then a rolled-up cache of it -- see ``roll_up_into_run``.

Why the ledger and not Lemonade's usage log: the log records ``model`` and
``backend``, never the calling tag, and four of the six tags share two models
here. ``models/usage_log.py`` carries the rest of that comparison.

**A unit is not an HTTP request.** A briefing stage is one call and one row.
One chat turn is one row whose ``calls`` says how many tool-calling rounds it
took. That is the shape the UI needs: a seven-round turn is one thing the user
asked for, and its cost is the compounding transcript rather than seven
comparable events.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from ..time_utils import isoformat, parse_iso, utc_now
from .db import guard


@dataclass(frozen=True, slots=True)
class UsageUnit:
    """One unit of model work, as stored."""

    at: datetime
    tag: str
    placement: str
    run_id: str = ""
    thread_id: str = ""
    route_to: str = ""
    calls: int = 1
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    default_used: bool = False
    onprem: bool = False

    @property
    def location(self) -> str:
        """``placement``, with on-prem servers told apart from the cloud."""
        return "onprem" if self.onprem else self.placement

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True, slots=True)
class RunTokens:
    """The three numbers ``runs`` carries, for one run."""

    cloud_input_tokens: int = 0
    cloud_cached_input_tokens: int = 0
    cloud_output_tokens: int = 0
    local_tokens: int = 0


class TokenUsageRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    # -- writing ----------------------------------------------------------

    def record(
        self,
        tag: str,
        placement: str,
        *,
        run_id: str = "",
        thread_id: str = "",
        route_to: str = "",
        calls: int = 1,
        input_tokens: int = 0,
        cached_input_tokens: int = 0,
        output_tokens: int = 0,
        default_used: bool = False,
        onprem: bool = False,
        at: datetime | None = None,
    ) -> None:
        """Append one unit of work.

        Takes the connection lock for the same reason ``ModelRoutesRepo.record``
        does: the chat path shares one connection with the agent's read tools,
        and LangGraph runs a turn's tool calls concurrently.
        """
        with guard(self._conn):
            self._conn.execute(
                """
                INSERT INTO token_usage (
                    at, tag, run_id, thread_id, placement, route_to, calls,
                    input_tokens, cached_input_tokens, output_tokens, default_used, onprem
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    isoformat(at or utc_now()),
                    tag,
                    run_id,
                    thread_id,
                    placement,
                    route_to,
                    max(1, calls),
                    input_tokens,
                    cached_input_tokens,
                    output_tokens,
                    int(default_used),
                    int(onprem),
                ),
            )

    def roll_up_into_run(self, run_id: str) -> RunTokens:
        """Fold this run's ledger rows into the ``runs`` columns.

        The columns are a denormalised cache, written once at the end of a run,
        so that ``GET /runs`` and the run history stay a single cheap read and
        do not have to aggregate the ledger per row. The ledger stays the
        source of truth; this is derived and can be recomputed.

        ``local_tokens`` is a single column, so it necessarily carries input
        *and* output together -- there is nowhere to split it, and inventing a
        migration to widen it would claim a precision the column never had.
        The cloud pair keeps them apart because that is the pair that costs
        money and the two sides of it are priced differently.

        Idempotent: it recomputes from the ledger rather than adding to what is
        already there, so calling it twice cannot double a run's spend.
        """
        totals = self.totals_for_run(run_id)
        with guard(self._conn):
            self._conn.execute(
                """
                UPDATE runs
                   SET cloud_input_tokens  = ?,
                       cloud_output_tokens = ?,
                       local_tokens        = ?
                 WHERE run_id = ?
                """,
                (
                    totals.cloud_input_tokens,
                    totals.cloud_output_tokens,
                    totals.local_tokens,
                    run_id,
                ),
            )
        return totals

    # -- reading ----------------------------------------------------------

    def totals_for_run(self, run_id: str) -> RunTokens:
        """What one run spent, straight from the ledger."""
        with guard(self._conn):
            row = self._conn.execute(
                """
                SELECT
                  COALESCE(SUM(CASE WHEN placement = 'cloud'
                                    THEN input_tokens END), 0)        AS cloud_in,
                  COALESCE(SUM(CASE WHEN placement = 'cloud'
                                    THEN cached_input_tokens END), 0) AS cloud_cached,
                  COALESCE(SUM(CASE WHEN placement = 'cloud'
                                    THEN output_tokens END), 0)       AS cloud_out,
                  COALESCE(SUM(CASE WHEN placement = 'local'
                                    THEN input_tokens + output_tokens END), 0) AS local_all
                  FROM token_usage
                 WHERE run_id = ?
                """,
                (run_id,),
            ).fetchone()
        return RunTokens(
            cloud_input_tokens=int(row["cloud_in"]),
            cloud_cached_input_tokens=int(row["cloud_cached"]),
            cloud_output_tokens=int(row["cloud_out"]),
            local_tokens=int(row["local_all"]),
        )

    def units_since(self, since: datetime, *, limit: int = 20_000) -> list[UsageUnit]:
        """Every unit of work at or after ``since``, newest first.

        Rows rather than SQL aggregates on purpose. The aggregation the UI
        wants is by *local* day, and SQLite has no timezone database -- bucketing
        in SQL would mean passing a fixed UTC offset, which is wrong across a
        DST boundary, in exactly the direction this project already banned
        naive datetimes for. The volume makes that affordable: a unit is a
        briefing stage or a whole chat turn, so a busy week is low thousands of
        rows, and ``limit`` bounds it regardless.
        """
        with guard(self._conn):
            rows = self._conn.execute(
                """
                SELECT at, tag, run_id, thread_id, placement, route_to, calls,
                       input_tokens, cached_input_tokens, output_tokens, default_used,
                       onprem
                  FROM token_usage
                 WHERE at >= ?
                 ORDER BY at DESC
                 LIMIT ?
                """,
                (isoformat(since), limit),
            ).fetchall()
        return [_unit(row) for row in rows]


def _unit(row: sqlite3.Row) -> UsageUnit:
    return UsageUnit(
        at=parse_iso(str(row["at"])),
        tag=str(row["tag"]),
        placement=str(row["placement"]),
        run_id=str(row["run_id"] or ""),
        thread_id=str(row["thread_id"] or ""),
        route_to=str(row["route_to"] or ""),
        calls=int(row["calls"]),
        input_tokens=int(row["input_tokens"]),
        cached_input_tokens=int(row["cached_input_tokens"]),
        output_tokens=int(row["output_tokens"]),
        default_used=bool(row["default_used"]),
        onprem=bool(row["onprem"]),
    )

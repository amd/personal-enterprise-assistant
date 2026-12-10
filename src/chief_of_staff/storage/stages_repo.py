# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Reading and writing ``run_stages``.

The write side takes ``guard(conn)`` for the same reason ``TokenUsageRepo.record``
does (constraint #19): the chat path shares one connection with the agent's read
tools, and LangGraph runs a turn's tool calls concurrently.

**What counts as one activity.** A sync run is grouped by ``run_id`` -- seven
rows, one per stage. A chat turn is a *single* row, so each row is its own
activity and they are grouped by primary key, not by ``thread_id``: a
conversation has many turns and lumping them together would report a week of
chat as one twelve-hour activity. If chat ever grows sub-stages (per
tool-calling round, say) this stops being true and the table needs a turn id --
a one-column migration, and ``recent()`` is the only reader that would change.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..time_utils import isoformat, parse_iso
from .db import guard

if TYPE_CHECKING:
    from .stage_log import Span

SYNC = "sync"
CHAT = "chat"


@dataclass(frozen=True, slots=True)
class StageRow:
    """One stage, as stored."""

    stage: str
    seq: int
    started_at: datetime
    duration_ms: int = 0
    items_in: int = 0
    items_out: int = 0
    tag: str = ""
    model: str = ""
    placement: str = ""
    calls: int = 0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    default_used: bool = False
    outcome: str = "ok"
    error: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def as_dict(self) -> dict[str, Any]:
        """The API shape. ``started_at`` back to the ISO string it was stored as."""
        return {
            "stage": self.stage,
            "seq": self.seq,
            "started_at": isoformat(self.started_at),
            "duration_ms": self.duration_ms,
            "items_in": self.items_in,
            "items_out": self.items_out,
            "tag": self.tag,
            "model": self.model,
            "placement": self.placement,
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "output_tokens": self.output_tokens,
            "default_used": self.default_used,
            "outcome": self.outcome,
            "error": self.error,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class Activity:
    """One sync run or one chat turn, with its stages."""

    kind: str
    id: str
    started_at: datetime
    duration_ms: int
    stages: tuple[StageRow, ...] = ()
    #: Set for chat; empty for sync. The conversation a turn belongs to.
    thread_id: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "id": self.id,
            "thread_id": self.thread_id,
            "started_at": isoformat(self.started_at),
            "duration_ms": self.duration_ms,
            "stages": [s.as_dict() for s in self.stages],
        }


class StagesRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    # -- writing ----------------------------------------------------------

    def record(self, span: Span, *, run_id: str = "", thread_id: str = "") -> None:
        """Append one stage. Normally called through ``StageLog.flush``."""
        detail = dict(span.detail)
        # The full per-model split, kept only when it would say something the
        # `model` column does not.
        if len(span.models) > 1:
            detail["models"] = dict(span.models)

        with guard(self._conn):
            self._conn.execute(
                """
                INSERT INTO run_stages (
                    run_id, thread_id, seq, stage, started_at, duration_ms,
                    items_in, items_out, tag, model, placement, calls,
                    input_tokens, cached_input_tokens, output_tokens,
                    default_used, outcome, error, detail_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    thread_id,
                    span.seq,
                    span.name,
                    isoformat(span.started_at),
                    span.duration_ms,
                    span.items_in,
                    span.items_out,
                    span.tag,
                    span.model,
                    span.placement,
                    span.calls,
                    span.input_tokens,
                    span.cached_input_tokens,
                    span.output_tokens,
                    int(span.default_used),
                    span.outcome,
                    span.error,
                    json.dumps(detail, default=str),
                ),
            )

    # -- reading ----------------------------------------------------------

    def for_run(self, run_id: str) -> list[StageRow]:
        return [
            _row(r)
            for r in self._conn.execute(
                "SELECT * FROM run_stages WHERE run_id = ? ORDER BY seq", (run_id,)
            )
        ]

    def for_thread(self, thread_id: str, *, limit: int = 50) -> list[StageRow]:
        """Every turn of one conversation, newest first."""
        return [
            _row(r)
            for r in self._conn.execute(
                "SELECT * FROM run_stages WHERE thread_id = ? "
                "ORDER BY started_at DESC LIMIT ?",
                (thread_id, max(1, limit)),
            )
        ]

    def recent(self, *, limit: int = 50, kinds: Sequence[str] = (SYNC,)) -> list[Activity]:
        """Recent activities, newest first. Sync runs only by default.

        Chat turns are still *recorded* -- one row per turn, with its duration,
        round count and tool list, which exists nowhere else -- but they are no
        longer shown. A chat turn is a single stage, so it has no breakdown to
        read: the row said "chat, 9.6s" and nothing more, while the view exists
        to answer "where did the time go". Pass ``kinds`` to get them back.

        Two queries rather than one UNION because the two group differently --
        a run by ``run_id``, a turn by its own primary key -- and expressing
        that as one statement reads worse than merging two small lists.
        """
        limit = max(1, min(limit, 200))
        activities: list[Activity] = []
        if SYNC not in kinds and CHAT not in kinds:
            return activities

        runs = (
            self._conn.execute(
                """
                SELECT run_id, MIN(started_at) AS started_at, SUM(duration_ms) AS duration_ms
                FROM run_stages WHERE run_id <> ''
                GROUP BY run_id ORDER BY MIN(started_at) DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
            if SYNC in kinds
            else []
        )
        for run in runs:
            activities.append(
                Activity(
                    kind=SYNC,
                    id=str(run["run_id"]),
                    started_at=parse_iso(str(run["started_at"])),
                    duration_ms=int(run["duration_ms"] or 0),
                    stages=tuple(self.for_run(str(run["run_id"]))),
                )
            )

        turns = (
            self._conn.execute(
                "SELECT * FROM run_stages WHERE thread_id <> '' "
                "ORDER BY started_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            if CHAT in kinds
            else []
        )
        for turn in turns:
            row = _row(turn)
            activities.append(
                Activity(
                    kind=CHAT,
                    # The row's own id: one turn is one row, and a thread has
                    # many turns.
                    id=f"turn-{turn['id']}",
                    thread_id=str(turn["thread_id"]),
                    started_at=row.started_at,
                    duration_ms=row.duration_ms,
                    stages=(row,),
                )
            )

        activities.sort(key=lambda a: a.started_at, reverse=True)
        return activities[:limit]


def _row(row: sqlite3.Row) -> StageRow:
    try:
        detail = json.loads(str(row["detail_json"]))
    except (ValueError, TypeError):
        # A corrupt blob must not take the whole stage list with it; the
        # timings are the point and they are in columns.
        detail = {}
    return StageRow(
        stage=str(row["stage"]),
        seq=int(row["seq"]),
        started_at=parse_iso(str(row["started_at"])),
        duration_ms=int(row["duration_ms"] or 0),
        items_in=int(row["items_in"] or 0),
        items_out=int(row["items_out"] or 0),
        tag=str(row["tag"] or ""),
        model=str(row["model"] or ""),
        placement=str(row["placement"] or ""),
        calls=int(row["calls"] or 0),
        input_tokens=int(row["input_tokens"] or 0),
        cached_input_tokens=int(row["cached_input_tokens"] or 0),
        output_tokens=int(row["output_tokens"] or 0),
        default_used=bool(row["default_used"]),
        outcome=str(row["outcome"] or "ok"),
        error=str(row["error"] or ""),
        detail=detail if isinstance(detail, dict) else {},
    )


def totals(stages: Sequence[StageRow]) -> dict[str, int]:
    """Roll a stage list up, for a header line."""
    return {
        "duration_ms": sum(s.duration_ms for s in stages),
        "calls": sum(s.calls for s in stages),
        "input_tokens": sum(s.input_tokens for s in stages),
        "cached_input_tokens": sum(s.cached_input_tokens for s in stages),
        "output_tokens": sum(s.output_tokens for s in stages),
    }

# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Run history, per-source outcomes, and the high-water marks catch-up needs.

Three tables, three distinct jobs:

``runs`` is one row per pass -- when, how triggered, what window, what it cost.
It is what makes "why was this morning's briefing thin?" answerable a week
later, and where token spend is attributed.

``source_status`` is per run, per source. It is the audit trail behind the
"Teams failed" badge, and keeping it per run rather than overwriting is what
turns "Teams is flaky" from a feeling into a count.

``source_state`` is the *current* state of each source, and the only one the
next run reads. ``last_successful_run_at`` is the important column: without it
a laptop closed over a long weekend fetches its usual 24 hours on Monday and
silently loses Friday through Sunday. That failure is invisible -- the briefing
looks normal, it is just missing three days.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from ..connectors.base import FetchResult, Outcome
from ..time_utils import Window, isoformat, parse_iso, utc_now

# runs.trigger is constrained by the schema; these are the only legal values.
TRIGGER_SCHEDULE = "schedule"
TRIGGER_MANUAL = "manual"
TRIGGER_CHAT = "chat"


#: Stage-skip reasons that mean something is **missing**, not that there was
#: nothing to do.
#:
#: The distinction is the whole point. "no open tasks", "nothing fetched",
#: "not on this cadence" and "turned off" are a stage correctly declining to
#: run; a run full of those is a healthy quiet morning. These two are the
#: model infrastructure being absent -- no Lemonade to call, or no store to
#: write to -- and a run full of *those* called nothing, produced nothing, and
#: used to report `ok` anyway.
INFRASTRUCTURE_SKIPS = frozenset({"no router", "no review store"})


def run_outcome(
    results: Iterable[FetchResult], stages: Iterable[Any] = (),
) -> str:
    """Whole-run outcome, from its sources **and** its model stages.

    ``degraded`` is the important middle state: some part of the run did not
    happen and a briefing was still produced. Collapsing it into ``ok`` hides
    a source that has been broken for a week; collapsing it into ``failed``
    cries wolf about a briefing the user is reading right now.

    **The stages are not optional garnish, and leaving them out was a real
    defect.** This used to read the fetch results alone, so a run where every
    source answered perfectly and then *every model stage skipped for want of
    a Lemonade* was recorded as `ok` -- observed live: classify, extract,
    review, rank and narrate all `skipped` with `{"reason": "no router"}`,
    zero model calls, `outcome: ok`. Fetching is the cheap half; a run that
    fetched 137 items and ranked, summarised and narrated none of them has
    not done the thing it exists to do, and saying `ok` is how that stays
    invisible until someone reads the stage table by hand.

    Fetch still decides the floor: a stage problem can only ever pull `ok`
    down to `degraded`, never rescue a `failed` fetch or deepen it.
    """
    materialised = list(results)
    if not materialised:
        return "failed"

    # A skipped source is neutral: the user has not configured it, which is a
    # choice rather than a fault. Counting it as a failure -- which
    # FetchResult.ok does, correctly, for its own purposes -- would report a
    # fresh install with nothing set up as a failed run.
    attempted = [r for r in materialised if r.outcome is not Outcome.SKIPPED]
    if not attempted:
        from_sources = "ok"
    elif all(r.ok for r in attempted):
        from_sources = "ok"
    elif any(r.ok for r in attempted):
        from_sources = "degraded"
    else:
        return "failed"

    if from_sources == "ok" and any(_is_missing(span) for span in stages):
        return "degraded"
    return from_sources


def _is_missing(span: Any) -> bool:
    """Whether one stage skipped because its infrastructure was absent.

    Duck-typed on purpose: `storage.stage_log.Span` is the only producer, but
    this module is `storage`, `stage_log` imports from the model layer, and a
    repo reaching up into that to type one predicate would be the wrong
    direction of dependency for a one-field read.
    """
    if getattr(span, "outcome", "") != "skipped":
        return False
    detail = getattr(span, "detail", None) or {}
    return detail.get("reason") in INFRASTRUCTURE_SKIPS


class RunsRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    # -- runs -------------------------------------------------------------

    def start(self, run_id: str, window: Window, *, trigger: str = TRIGGER_MANUAL) -> None:
        """Open a run. Must precede source_status, which references it."""
        self._conn.execute(
            """
            INSERT INTO runs (
                run_id, trigger, started_at, window_start, window_end,
                window_reason, lookback_hours
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                trigger,
                isoformat(utc_now()),
                isoformat(window.start),
                isoformat(window.end),
                window.reason,
                window.lookback_hours,
            ),
        )

    def finish(self, run_id: str, *, outcome: str, latency_ms: int) -> None:
        self._conn.execute(
            "UPDATE runs SET finished_at = ?, outcome = ?, latency_ms = ? WHERE run_id = ?",
            (isoformat(utc_now()), outcome, latency_ms, run_id),
        )

    def recent(self, limit: int = 20) -> list[sqlite3.Row]:
        return list(
            self._conn.execute(
                "SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,)
            )
        )

    def get(self, run_id: str) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self._conn.execute(
            "SELECT * FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        return row

    def last_completed_refresh_at(self) -> datetime | None:
        """Latest completed run that reached at least one source."""
        row = self._conn.execute(
            """
            SELECT MAX(r.finished_at)
              FROM runs r
             WHERE r.outcome IN ('ok', 'degraded')
               AND EXISTS (
                    SELECT 1 FROM source_status s
                     WHERE s.run_id = r.run_id AND s.outcome IN ('ok', 'partial')
               )
            """
        ).fetchone()
        return parse_iso(row[0]) if row[0] else None

    # -- per-source -------------------------------------------------------

    def record_source(self, run_id: str, result: FetchResult) -> None:
        import json

        self._conn.execute(
            """
            INSERT INTO source_status (
                run_id, source, outcome, item_count, duration_ms, error, stats_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (run_id, source) DO UPDATE SET
                outcome = excluded.outcome,
                item_count = excluded.item_count,
                duration_ms = excluded.duration_ms,
                error = excluded.error,
                stats_json = excluded.stats_json
            """,
            (
                run_id,
                result.source,
                result.outcome.value,
                len(result.items),
                result.duration_ms,
                result.error or None,
                json.dumps(result.stats, default=str),
            ),
        )
        self._advance_state(run_id, result)

    def statuses_for(self, run_id: str) -> list[sqlite3.Row]:
        return list(
            self._conn.execute(
                "SELECT * FROM source_status WHERE run_id = ? ORDER BY source", (run_id,)
            )
        )

    # -- source state -----------------------------------------------------

    def _advance_state(self, run_id: str, result: FetchResult) -> None:
        """Update what the *next* run needs to know about this source.

        A skipped source is not a failure -- the user simply has not configured
        it -- so it neither advances the success mark nor counts against the
        failure streak. Treating "not set up" as "broken" would nag forever.
        """
        now = isoformat(utc_now())
        if result.outcome is Outcome.SKIPPED:
            self._conn.execute(
                """
                INSERT INTO source_state (source, last_attempt_at)
                VALUES (?, ?)
                ON CONFLICT (source) DO UPDATE SET last_attempt_at = excluded.last_attempt_at
                """,
                (result.source, now),
            )
            return

        if result.ok:
            self._conn.execute(
                """
                INSERT INTO source_state (
                    source, last_attempt_at, last_successful_run_at,
                    last_successful_run_id, consecutive_failures, last_error
                ) VALUES (?, ?, ?, ?, 0, NULL)
                ON CONFLICT (source) DO UPDATE SET
                    last_attempt_at = excluded.last_attempt_at,
                    last_successful_run_at = excluded.last_successful_run_at,
                    last_successful_run_id = excluded.last_successful_run_id,
                    consecutive_failures = 0,
                    last_error = NULL
                """,
                (result.source, now, now, run_id),
            )
            return

        self._conn.execute(
            """
            INSERT INTO source_state (
                source, last_attempt_at, consecutive_failures, last_error
            ) VALUES (?, ?, 1, ?)
            ON CONFLICT (source) DO UPDATE SET
                last_attempt_at = excluded.last_attempt_at,
                consecutive_failures = source_state.consecutive_failures + 1,
                last_error = excluded.last_error
            """,
            (result.source, now, result.error[:500] or None),
        )

    def last_success_for(self, source: str) -> datetime | None:
        """When this source last succeeded, for extending its catch-up window."""
        row = self._conn.execute(
            "SELECT last_successful_run_at FROM source_state WHERE source = ?", (source,)
        ).fetchone()
        if row is None or not row["last_successful_run_at"]:
            return None
        try:
            return parse_iso(str(row["last_successful_run_at"]))
        except ValueError:
            # A corrupt timestamp must not stop the run; the nominal window is
            # a safe fallback, only ever narrower than the catch-up one.
            return None

    # -- briefings --------------------------------------------------------

    def save_briefing(
        self,
        run_id: str,
        *,
        narrative: str,
        task_keys: list[str],
        local_date: str,
        headline: str = "",
        status: dict[str, object] | None = None,
    ) -> str:
        """Store one day's narrative, keyed by run.

        One row per run rather than per day: two runs on the same date are two
        briefings, and overwriting would lose the earlier one along with the
        record of what the user was actually shown that morning.
        """
        import json
        import uuid

        briefing_id = f"brief-{uuid.uuid4().hex[:12]}"
        self._conn.execute(
            """
            INSERT INTO briefings (
                briefing_id, run_id, created_at, local_date, headline,
                narrative_md, task_keys_json, status_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                briefing_id,
                run_id,
                isoformat(utc_now()),
                local_date,
                headline or narrative.strip().split(chr(10))[0][:120],
                narrative,
                json.dumps(task_keys),
                json.dumps(status or {}, default=str),
            ),
        )
        return briefing_id

    def latest_briefing(self) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self._conn.execute(
            "SELECT * FROM briefings ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        return row

    def states(self) -> list[sqlite3.Row]:
        return list(self._conn.execute("SELECT * FROM source_state ORDER BY source"))

# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Ordering the to-do list.

Two layers, and the deterministic one is not a fallback bolted on afterwards --
it is the foundation.

``baseline_score`` is a pure function of facts already established: who
addressed you, how close they are in the reporting chain, whether anything is
due. It needs no model, runs in microseconds, is exhaustively testable, and is
what the briefing degrades to when the cloud is unreachable or the token budget
is spent. A worse ordering that still arrives beats no briefing.

The model's job is narrower than it first appears: explaining *why*, and
adjusting within a band. It is not asked to sort from scratch, because it
cannot see anything the baseline cannot and it would reorder differently every
morning -- and a to-do list that reshuffles for no visible reason is one the
user stops trusting.

The intent weights encode a finding from real data: 21 of the first 42 tasks
were ``attend`` on meetings already accepted. Knowing about your own calendar
is not a task, so an invitation that needs no response starts near the bottom.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..briefing.extract import Intent
from ..time_utils import parse_iso, utc_now

# Everything starts here and moves. A mid-range default means a task with no
# strong signal neither leads the list nor vanishes from it.
BASE = 40

# Someone addressed this to you specifically. The strongest single fact
# available, and the only one that survived measurement on a real inbox.
AWAITING_ME = 30

# Distance in the reporting chain. A request from your manager outranks the
# same request from someone two steps away; beyond that the chain says little.
CHAIN_WEIGHTS = {0: 0, 1: 20, 2: 8}

DEADLINE = 15
OVERDUE = 25
DUE_TODAY = 18
DUE_SOON = 8
DUE_SOON_DAYS = 3

# What the task asks of you. `attend` is deliberately negative: a meeting you
# have already accepted is on your calendar, and repeating it as a to-do item
# is how a list fills with things the user already knows.
INTENT_WEIGHTS = {
    Intent.DECIDE: 14,
    Intent.REVIEW: 12,
    Intent.REPLY: 10,
    Intent.DO: 8,
    Intent.FOLLOW_UP: 2,
    Intent.ATTEND: -12,
}

# A task nobody has touched for a long time is either forgotten or finished.
# A small nudge surfaces it once; a large one would let stale work crowd out
# whatever arrived this morning.
STALE_DAYS = 7
STALE_BONUS = 6

FLOOR, CEILING = 1, 99


@dataclass(frozen=True, slots=True)
class Ranked:
    task_key: str
    priority: int
    rationale: str = ""
    baseline: int = 0

    @property
    def model_adjusted(self) -> bool:
        return self.priority != self.baseline


def _due_bonus(due_at: str | None, now: datetime) -> int:
    if not due_at:
        return 0
    try:
        due = parse_iso(due_at)
    except ValueError:
        return 0
    days = (due - now).total_seconds() / 86400
    if days < 0:
        return OVERDUE
    if days < 1:
        return DUE_TODAY
    return DUE_SOON if days <= DUE_SOON_DAYS else 0


def baseline_score(
    task: dict[str, Any] | Any,
    signals: dict[str, Any] | None = None,
    *,
    now: datetime | None = None,
) -> int:
    """A priority from facts alone. Deterministic, model-free, always computed."""
    now = now or utc_now()
    signals = signals or {}
    score = BASE

    if signals.get("awaiting_me"):
        score += AWAITING_ME

    distance = signals.get("chain_distance")
    if isinstance(distance, int):
        score += CHAIN_WEIGHTS.get(distance, 0)

    if signals.get("has_deadline"):
        score += DEADLINE

    score += _due_bonus(task["due_at"] if "due_at" in _keys(task) else None, now)

    try:
        score += INTENT_WEIGHTS.get(Intent(str(task["intent"])), 0)
    except ValueError:
        pass

    last_evidence = task["last_evidence_at"] if "last_evidence_at" in _keys(task) else None
    if last_evidence:
        try:
            age_days = (now - parse_iso(str(last_evidence))).total_seconds() / 86400
            if age_days >= STALE_DAYS:
                score += STALE_BONUS
        except ValueError:
            pass

    return max(FLOOR, min(CEILING, score))


def _keys(row: Any) -> set[str]:
    """Column names, for a sqlite3.Row or a plain dict."""
    if isinstance(row, dict):
        return set(row)
    return {str(k) for k in row.keys()}


SYSTEM = (
    "You explain why a task matters to a busy engineering leader. "
    "Answer with JSON only. Be specific and cite what in the task implies "
    "urgency; never invent a fact that is not given."
)

# The model may move a task by this much and no further. Wide enough to fix a
# genuine misordering, narrow enough that the list does not reshuffle nightly
# on a model's whim.
ADJUST_BAND = 15


def build_rank_prompt(rows: list[dict[str, Any]]) -> str:
    """Ask for a rationale and a bounded adjustment, not a fresh sort."""
    lines = [
        "Each task below has a computed priority from 1-99. For each, write one "
        "sentence explaining why it matters, and optionally adjust the priority.",
        "",
        f"You may adjust by at most {ADJUST_BAND} points in either direction.",
        "Adjust only when the computed value is clearly wrong; most need none.",
        "",
        'Reply with a JSON array: [{"key": "...", "priority": 55, "why": "..."}]',
        "",
    ]
    for row in rows:
        lines.append(
            f"- key={row['task_key'][:8]} priority={row['priority']} "
            f"intent={row['intent']} title={row['title']!r}"
        )
        if row.get("detail"):
            lines.append(f"  context: {str(row['detail'])[:200]}")
    return "\n".join(lines)


def apply_model_ranking(
    baseline: dict[str, int], payload: Any
) -> dict[str, Ranked]:
    """Merge the model's answer onto the baseline, clamped to the band.

    Anything unrecognised is dropped and the baseline stands. The model is
    advisory here: it cannot reorder the list by returning nonsense, and a
    malformed reply costs a rationale rather than an ordering.
    """
    ranked = {
        key: Ranked(task_key=key, priority=score, baseline=score)
        for key, score in baseline.items()
    }
    if not isinstance(payload, list):
        return ranked

    # The prompt shows 8-character prefixes, so answers come back that way.
    by_prefix = {key[:8]: key for key in baseline}

    for element in payload:
        if not isinstance(element, dict):
            continue
        raw_key = str(element.get("key") or "")
        key = by_prefix.get(raw_key[:8])
        if key is None:
            continue

        base = baseline[key]
        priority = base
        proposed = element.get("priority")
        if isinstance(proposed, int | float) and not isinstance(proposed, bool):
            clamped = max(base - ADJUST_BAND, min(base + ADJUST_BAND, int(proposed)))
            priority = max(FLOOR, min(CEILING, clamped))

        ranked[key] = Ranked(
            task_key=key,
            priority=priority,
            rationale=str(element.get("why") or "").strip()[:300],
            baseline=base,
        )
    return ranked

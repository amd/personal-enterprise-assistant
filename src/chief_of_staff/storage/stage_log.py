# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Timing and counting the stages of one activity.

The awkward shape this exists to handle: **a stage is not a contiguous block of
time.** ``briefing.collect.extract_tasks`` loops over clusters and, inside each
iteration, calls ``Tag.CLASSIFY`` and then ``Tag.EXTRACT``. So classify and
extract interleave 312 times over a real sync, and a plain start-timer /
stop-timer wrapper cannot produce the two separate lines the UI wants -- it can
only produce one block containing both.

So a span is *re-enterable*. Entering ``"classify"`` 312 times yields one
accumulator, whose ``duration_ms`` is the sum of the 312 visits and whose
``calls`` is 312. ``duration_ms`` is therefore time *spent in* the stage, not
wall-clock elapsed across it; for an interleaved stage those differ, and spent
is the useful one, because it is what the stage would cost if it ran alone.

Ordering is by first entry, which is what makes ``seq`` stable despite the
interleaving: classify is always 3 and extract always 4, regardless of which
cluster happened to be gated out first.

Model work attaches through a ``ContextVar`` rather than a parameter.
``models.provenance.completion_recorder`` is already the single callback every
routed completion passes through; having it call ``note_completion()`` means no
call site inside the pipeline has to know this module exists, and
``extract_tasks`` does not grow a token-counting argument. A ``ContextVar``
rather than a module global because the API process serves requests
concurrently and a sync can run while a chat turn does.

Nothing here may fail an activity. A briefing that completes and loses its
timing is a small loss; a briefing that fails *because of* its timing is an
absurd one. Flush swallows and reports, the same rule
``Conversation._record_usage`` already follows.
"""

from __future__ import annotations

import json
import threading
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..diagnostics import failure, record
from ..events import BUS, emit
from ..time_utils import isoformat, utc_now

if TYPE_CHECKING:
    from ..models.router import Completion
    from .stages_repo import StagesRepo

# Stage names. Constants rather than literals at the call sites so the CLI, the
# API and the UI can order and label them without re-deriving the list.
IDENTITY = "identity"
FETCH = "fetch"
CLUSTER = "cluster"
CLASSIFY = "classify"
EXTRACT = "extract"
ASSOCIATE = "associate"
REVIEW = "review"
RANK = "rank"
NARRATE = "narrate"
CHAT = "chat"

#: Pipeline order, for anything that needs to render a run that is still in
#: flight and therefore has rows for only some of these.
SYNC_STAGES = (
    IDENTITY, FETCH, CLUSTER, CLASSIFY, EXTRACT, ASSOCIATE, REVIEW, RANK, NARRATE
)

#: How each stage is named at the start of a log line.
STAGE_WORDS = {
    IDENTITY: "identity",
    FETCH: "fetch",
    CLUSTER: "group",
    CLASSIFY: "triage",
    EXTRACT: "extract",
    ASSOCIATE: "projects",
    REVIEW: "code review",
    RANK: "rank",
    NARRATE: "briefing",
    "index": "search index",
}

PROGRESS_EVENT = "sync.progress"
PUBLISH_INTERVAL_S = 1.0

LOG_EVENT = "sync.log"
#: How often new log lines are pushed over the stream. Lines in between are
#: batched into one frame rather than dropped.
LOG_FLUSH_S = 0.5
#: Lines kept for a window that connects mid-run. Oldest are dropped first and
#: counted, so the UI can say how many it is not showing.
LOG_MAX_LINES = 500
#: How often a long-running loop writes a "38/176" progress line. A heartbeat,
#: not a counter: 312 triage calls produce a few dozen lines, not 312.
PROGRESS_LINE_S = 4.0

# Kept because SSE has no replay: a window that connects mid-run must be able to ask.
_latest: dict[str, Any] | None = None
_log: _Log | None = None
_latest_lock = threading.Lock()


class _Log:
    """A live sync's log: short plain lines, append-only, never persisted.

    Each line carries a ``seq`` so the UI can merge the stream's deltas with a
    poll's full copy without duplicating or losing any -- the two arrive in
    either order. ``ms`` is time since the run started, which is what the
    reader wants beside a line ("0:41"), not a wall-clock time.
    """

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.lines: list[dict[str, Any]] = []
        self.dropped = 0
        self.next_seq = 0
        self.unsent: list[dict[str, Any]] = []
        self.last_flush = 0.0

    def add(self, text: str, level: str) -> None:
        line = {
            "seq": self.next_seq,
            "ms": int((time.monotonic() - self.started) * 1000),
            "level": level,
            "text": text,
        }
        self.next_seq += 1
        self.lines.append(line)
        self.unsent.append(line)
        if len(self.lines) > LOG_MAX_LINES:
            self.lines.pop(0)
            self.dropped += 1

    def take_unsent(self, force: bool) -> list[dict[str, Any]]:
        now = time.monotonic()
        if not self.unsent or (not force and now - self.last_flush < LOG_FLUSH_S):
            return []
        self.last_flush = now
        out, self.unsent = self.unsent, []
        return out


def _composed() -> dict[str, Any] | None:
    """The kept snapshot with the whole log folded in. Caller holds `_latest_lock`."""
    if _latest is None:
        return None
    return {
        **_latest,
        "log": list(_log.lines) if _log is not None else [],
        "log_dropped": _log.dropped if _log is not None else 0,
    }


def _emit_stages(data: dict[str, Any] | None) -> None:
    # The stream carries stages here and log lines as `sync.log` deltas, so a
    # 500-line log is not resent every second. The poll carries both.
    if data is not None and BUS.active:
        emit(PROGRESS_EVENT, **{k: v for k, v in data.items() if not k.startswith("log")})


def latest_progress() -> dict[str, Any] | None:
    """The in-flight sync's most recent snapshot, or None between syncs."""
    with _latest_lock:
        return _composed()


def clear_progress() -> None:
    global _latest, _log
    with _latest_lock:
        _latest = None
        _log = None


def start_progress(run_id: str) -> None:
    """Open a live snapshot for `run_id` before any stage has started.

    Without this, `/sync/progress` answers null for everything a sync does
    before `collect` enters its first stage -- finding the model server,
    reading model assignments -- which is exactly the stretch where the UI
    looked stuck. Never raises.
    """
    global _latest, _log
    try:
        with _latest_lock:
            _latest = {"run_id": run_id, "started_at": isoformat(utc_now()), "stages": []}
            _log = _Log()
            data = _composed()
        _emit_stages(data)
    except Exception:  # bookkeeping must never fail an activity
        return


def log_line(text: str, *, level: str = "info", force: bool = False) -> None:
    """Append one line to the live sync's log. A no-op with no sync open. Never raises.

    ``level`` is ``info``, ``warn`` or ``error`` -- the only styling a line
    gets. Write it the way the log reads: ``"teams: 61 messages (9.4s)"``.
    """
    try:
        with _latest_lock:
            if _log is None or _latest is None:
                return
            _log.add(text, level)
            lines = _log.take_unsent(force)
            run_id = _latest["run_id"]
        if lines and BUS.active:
            emit(LOG_EVENT, run_id=run_id, lines=lines)
    except Exception:  # bookkeeping must never fail an activity
        return


def log_elapsed_ms() -> int:
    """Milliseconds since the live sync started, or 0 with none open."""
    with _latest_lock:
        return 0 if _log is None else int((time.monotonic() - _log.started) * 1000)


def current_stage() -> str:
    """The innermost open stage on this thread, or ``""``."""
    span = _CURRENT.get()
    return span.name if span is not None else ""


def publish_extra_stage(row: dict[str, Any]) -> None:
    """Add or replace one stage in the in-flight snapshot, for work after `collect`'s StageLog.

    A no-op outside a sync (the CLI runs indexing with no snapshot). Never raises.
    """
    global _latest
    try:
        with _latest_lock:
            if _latest is None:
                return
            stages = [s for s in _latest["stages"] if s["stage"] != row["stage"]]
            seq = next(
                (s["seq"] for s in _latest["stages"] if s["stage"] == row["stage"]),
                max((s["seq"] for s in stages), default=-1) + 1,
            )
            _latest = {**_latest, "stages": [*stages, {**row, "seq": seq}]}
            data = _composed()
        _emit_stages(data)
    except Exception:  # bookkeeping must never fail an activity
        return


@dataclass
class Span:
    """One stage's accumulator. Mutable on purpose -- callers set counts on it."""

    name: str
    seq: int
    started_at: datetime
    tag: str = ""
    items_in: int = 0
    items_out: int = 0
    duration_ms: int = 0
    # Kept outside `detail` because the persisted shape stays integral
    # milliseconds. Several short calls still need to add up before rounding.
    inference_duration_ms: float = 0.0
    calls: int = 0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    default_used: bool = False
    placement: str = ""
    outcome: str = "ok"
    error: str = ""
    #: route_to -> how many calls it served. The breakdown behind ``model``.
    models: Counter[str] = field(default_factory=Counter)
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def model(self) -> str:
        """Whichever model served the most calls in this stage.

        A stage normally uses exactly one. It uses two when a tag falls through
        to ``default_model`` partway (constraint #16), and that is the case
        worth not flattening -- ``detail['models']`` keeps the full split, and
        ``default_used`` on the same row is what makes the fall-through
        visible rather than merely implied.
        """
        if not self.models:
            return ""
        return self.models.most_common(1)[0][0]

    def note(self, completion: Completion, placement: str = "") -> None:
        """Fold one completion into this stage."""
        self.calls += 1
        self.input_tokens += completion.input_tokens
        self.cached_input_tokens += completion.cached_input_tokens
        self.output_tokens += completion.output_tokens
        if completion.route_to:
            self.models[completion.route_to] += 1
        if completion.default_used:
            self.default_used = True
        # The tag is learned from the work rather than declared up front, so a
        # stage cannot claim a tag it never actually called.
        if not self.tag:
            self.tag = completion.tag.value
        if placement and not self.placement:
            self.placement = placement


_CURRENT: ContextVar[Span | None] = ContextVar("cos_current_span", default=None)


def call_metrics_detail() -> dict[str, dict[str, int]]:
    """A present-but-zero measurement for every newly written stage row.

    Older rows have neither key, which lets reports distinguish telemetry that
    was unavailable from a measured stage with no model or tool work.
    """
    return {
        "inference_calls": {"count": 0, "duration_ms": 0, "failed": 0},
        "tool_calls": {"count": 0, "duration_ms": 0, "failed": 0},
    }


def note_inference_call(duration_ms: float, *, failed: bool = False) -> None:
    """Attribute one routed model invocation to the open stage, if any."""
    span = _CURRENT.get()
    if span is None:
        return
    metrics = span.detail.setdefault("inference_calls", {})
    metrics["count"] = int(metrics.get("count", 0)) + 1
    span.inference_duration_ms += max(0.0, duration_ms)
    metrics["duration_ms"] = round(span.inference_duration_ms)
    metrics["failed"] = int(metrics.get("failed", 0)) + int(failed)


def note_completion(completion: Completion, placement: str = "") -> None:
    """Attribute a completion to the innermost open span, if any.

    A no-op outside a span, which is the common case: ``cos models ping`` and
    every one-off CLI call spend real tokens and belong to no stage.
    """
    span = _CURRENT.get()
    if span is not None:
        span.note(completion, placement)


class StageLog:
    """The stages of one activity -- one sync run, or one chat turn."""

    def __init__(self, run_id: str = "") -> None:
        self._spans: dict[str, Span] = {}
        self.run_id = run_id
        self.started_at = utc_now()
        self._last_publish: float | None = None

    def __len__(self) -> int:
        return len(self._spans)

    @property
    def spans(self) -> list[Span]:
        """Every stage recorded so far, in first-entry order."""
        return sorted(self._spans.values(), key=lambda s: s.seq)

    @contextmanager
    def span(self, name: str, *, tag: str = "", items_in: int = 0) -> Iterator[Span]:
        """Enter a stage. Re-entering the same name accumulates into one row."""
        span = self._spans.get(name)
        is_new = span is None
        if span is None:
            span = Span(
                name=name,
                seq=len(self._spans),
                started_at=utc_now(),
                tag=tag,
                detail=call_metrics_detail(),
            )
            self._spans[name] = span
        span.items_in += items_in
        if is_new:
            self.publish(force=True)

        token = _CURRENT.set(span)
        started = time.monotonic()
        record("stage.start", run_id=self.run_id, stage=name, tag=tag, items_in=items_in)
        try:
            yield span
        except BaseException as exc:
            failure("stage.failed", exc, run_id=self.run_id, stage=name)
            # Recorded, then re-raised. Whether the caller treats a failed stage
            # as fatal is the caller's decision -- `extract_tasks` skips the
            # cluster and continues, `collect` lets a fetch failure through --
            # and this must not quietly change it either way.
            span.outcome = "failed"
            span.error = str(exc)[:500] or exc.__class__.__name__
            raise
        finally:
            record(
                "stage.end", run_id=self.run_id, stage=name, outcome=span.outcome,
                duration_ms=int((time.monotonic() - started) * 1000),
                items_out=span.items_out, calls=span.calls,
                input_tokens=span.input_tokens, output_tokens=span.output_tokens,
            )
            span.duration_ms += int((time.monotonic() - started) * 1000)
            _CURRENT.reset(token)
            self.publish()

    def snapshot(self) -> dict[str, Any]:
        """Every span so far, in the `StageRow.as_dict` shape, as plain JSON types."""
        return {
            "run_id": self.run_id,
            "started_at": isoformat(self.started_at),
            "stages": [_span_dict(s) for s in self.spans],
        }

    def publish(self, *, force: bool = False) -> None:
        """Store and emit a throttled `sync.progress` snapshot. Never raises."""
        global _latest
        if not self.run_id:
            return
        try:
            now = time.monotonic()
            if (
                not force
                and self._last_publish is not None
                and now - self._last_publish < PUBLISH_INTERVAL_S
            ):
                return
            data = self.snapshot()
            self._last_publish = now
            with _latest_lock:
                # Keep the run's own start time when `start_progress` opened it
                # earlier, so the live entry does not jump in the stream.
                if _latest is not None and _latest.get("run_id") == self.run_id:
                    data["started_at"] = _latest["started_at"]
                _latest = data
                composed = _composed()
            _emit_stages(composed)
        except Exception:  # bookkeeping must never fail an activity
            return

    def span_detail(self, name: str) -> dict[str, Any] | None:
        """The ``detail`` of an already-entered stage, for a caller that only
        knows its totals once the loop is over.

        ``span()`` hands out the accumulator while the stage is running, which
        is enough for a stage that counts as it goes. It is not enough for one
        whose summary is a ratio across the whole pass -- "ten pull requests,
        none of them changed" cannot be written on the first iteration.
        ``None`` when the stage never ran, so a caller cannot resurrect a row
        for work that did not happen.
        """
        span = self._spans.get(name)
        return None if span is None else span.detail

    def degrade(self, name: str, *, error: str = "") -> None:
        """Downgrade a stage from ``failed`` to ``degraded``, and count it.

        For a stage that runs once, an exception leaving the span is the whole
        stage failing, and ``span()`` marks it so. For a stage that loops --
        classify and extract visit 312 clusters and skip the ones that raise --
        it is not: one broken cluster out of 312 produced a thinner briefing,
        not a failed stage, and leaving the row ``failed`` would make every
        sync look broken. The loop's own ``except`` says which it is, because
        only the caller knows whether it swallowed the error.

        The count matters more than the state. ``failures: 1`` and
        ``failures: 290`` are both ``degraded`` and mean very different things.
        """
        span = self._spans.get(name)
        if span is None:
            return
        if span.outcome != "skipped":
            span.outcome = "degraded"
        span.detail["failures"] = int(span.detail.get("failures", 0)) + 1
        # The first error, not the last: in a loop that fails repeatedly they
        # are usually the same error, and the first is the one with context
        # that has not yet been overwritten.
        if error and "first_error" not in span.detail:
            span.detail["first_error"] = error[:200]

    def skipped(self, name: str, *, reason: str = "", items_in: int = 0) -> Span:
        """Record a stage that did not run, as a zero-duration row.

        Worth a row rather than an absence: extraction does not run without a
        router, and "skipped, no router" reads correctly where a gap in the
        list reads as "never happened" or, worse, "instant".
        """
        span = self._spans.get(name)
        if span is None:
            span = Span(
                name=name,
                seq=len(self._spans),
                started_at=utc_now(),
                detail=call_metrics_detail(),
            )
            self._spans[name] = span
        span.outcome = "skipped"
        span.items_in += items_in
        if reason:
            span.detail["reason"] = reason
        if self.run_id:
            word = STAGE_WORDS.get(name, name)
            log_line(f"{word}: skipped, {reason}" if reason else f"{word}: skipped")
        return span

    def flush(
        self, repo: StagesRepo, *, run_id: str = "", thread_id: str = ""
    ) -> None:
        """Write every stage, then forget them. Never raises."""
        for span in self.spans:
            try:
                repo.record(span, run_id=run_id, thread_id=thread_id)
            except Exception as exc:  # bookkeeping must never fail an activity
                emit("stage.unrecorded", stage=span.name, error=str(exc)[:200])
                continue
            emit(
                "stage.finished",
                stage=span.name,
                duration_ms=span.duration_ms,
                items_in=span.items_in,
                items_out=span.items_out,
                model=span.model,
                calls=span.calls,
                outcome=span.outcome,
            )
        self._spans.clear()


def _span_dict(span: Span) -> dict[str, Any]:
    # Same detail as `StagesRepo.record` stores, round-tripped so it is plain JSON.
    detail = dict(span.detail)
    if len(span.models) > 1:
        detail["models"] = dict(span.models)
    return {
        "stage": span.name,
        "seq": span.seq,
        "started_at": isoformat(span.started_at),
        "duration_ms": span.duration_ms,
        "items_in": span.items_in,
        "items_out": span.items_out,
        "tag": span.tag,
        "model": span.model,
        "placement": span.placement,
        "calls": span.calls,
        "input_tokens": span.input_tokens,
        "cached_input_tokens": span.cached_input_tokens,
        "output_tokens": span.output_tokens,
        "default_used": span.default_used,
        "outcome": span.outcome,
        "error": span.error,
        "detail": json.loads(json.dumps(detail, default=str)),
    }

# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Lemonade's own usage log, read as a cross-check and never as the record.

Lemonade appends one JSON line per request to
``~/.config/lemonade/usage/usage-YYYY-MM-DD.jsonl``. It is tempting to make it
*the* source of token accounting -- it is already there, it needs no wiring,
and it counts requests our code never sees. It cannot be, for reasons that are
structural rather than incidental:

* **It does not record the calling tag.** It has ``model`` and ``backend``. On
  this machine ``amdoai.gpt-6-sol`` serves ``rank``, ``code_review`` *and*
  ``chat``, and ``Qwen3-8B-GGUF`` serves ``classify`` and ``extract``, so every
  one of the 92 ``chat.completions`` rows in a real day is ambiguous between at
  least two tags. "Which task types are expensive" is unanswerable from it.
* **It does not record the run.** No run id, and ``session_id`` was null on all
  98 rows of a real day, so "cloud token usage *per briefing*" -- the PRD's
  actual words -- is unanswerable from it too.
* **It is not ours.** It lives outside the repo, it is an optional build
  feature that can be off, it rotates daily, it is absent in tests and CI, and
  it counts every client of that Lemonade rather than only this application.

So ``storage.token_usage_repo`` is the record and this is the check. What it
sees that the ledger structurally cannot is worth the module:

1. **Calls that failed before returning a body.** ``ModelRouter._post`` raises
   on a 4xx/5xx, so no ``Completion`` exists and nothing reaches the ledger. A
   real day here held two such rows, both cloud -- and they are exactly the
   ranking and summarising calls that silently degraded the most recent
   briefing to its deterministic baseline.
2. **Cache reads.** ``prompt_tokens_details.cached_tokens`` is an optional
   OpenAI-wire field and whether Lemonade echoes it to the client is unproven
   here, whereas the log demonstrably carries it: 153,996 of 260,046 input
   tokens on one seven-round chat turn.
3. **Embeddings, and anything else that is not us.** ``ModelRouter.embed``
   reports no ``Completion`` by design -- there is no route to trace -- so the
   20,275 input tokens the indexer spent in a real day appear only here.

Every failure mode collapses to ``available=False`` with a reason. A missing,
disabled, unreadable or truncated log must cost the cost view its footnote,
never its body.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median

from ..time_utils import parse_iso

# Lemonade's own default location. Not configurable by us -- this is where the
# sidecar writes, and pointing elsewhere would only ever read nothing.
DEFAULT_USAGE_DIR = Path.home() / ".config" / "lemonade" / "usage"

# One line per request; a wide window over a busy machine is still small, but
# an unbounded read of a log we do not own is not something to do on a route.
MAX_LINES = 50_000


@dataclass(frozen=True, slots=True)
class LogTotals:
    calls: int = 0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    # Requests that returned an error. The ledger cannot hold these at all.
    failed_calls: int = 0


@dataclass(frozen=True, slots=True)
class ModelStats:
    """One model's spend and speed, as Lemonade measured it.

    The ledger cannot produce this. It records the *tag* a call was made for,
    and several tags share a model, so it can say what `rank` cost but never
    how `amdoai.gpt-6-sol` compares with `instinct-coder.glm-5.2`. Only the
    log carries the model and the timings side by side.

    **Durations include failed calls, deliberately.** A call that timed out
    after 30s is the single most informative latency sample in the set --
    excluding it would hide exactly the failure this view exists to make
    visible. ``failed_calls`` is reported beside the timings so the numbers
    can be read correctly rather than averaged blindly.

    The two ``*_samples`` counts are not decoration. ``ttft_ms`` is null for
    non-streaming cloud requests and ``tokens_per_second`` is null whenever
    the backend does not report it, so a median over a handful of rows would
    otherwise look as authoritative as one over hundreds.
    """

    model: str
    backend: str
    calls: int = 0
    failed_calls: int = 0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    duration_ms_median: int = 0
    duration_ms_max: int = 0
    ttft_ms_median: int | None = None
    ttft_ms_samples: int = 0
    tokens_per_second_median: float | None = None
    tokens_per_second_samples: int = 0


@dataclass(frozen=True, slots=True)
class LogReport:
    """What the log says, or why it could not say anything.

    ``available=False`` is a first-class answer with the same discipline as
    ``ModelStatus.installed_known``: not being able to ask is not agreement.
    """

    available: bool
    detail: str = ""
    files: int = 0
    cloud: LogTotals = LogTotals()
    local: LogTotals = LogTotals()
    # Broken out because it is the one category the ledger can never hold:
    # an embedding call has no route to trace, so it reports no Completion.
    embedding_input_tokens: int = 0
    by_model: tuple[ModelStats, ...] = ()


def _in_range(path: Path, earliest: date) -> bool:
    """Whether a ``usage-YYYY-MM-DD.jsonl`` file can hold a record we want.

    The name is a date, so a year of accumulated logs need not be read to
    answer a question about this week. A file whose name does not parse is
    kept rather than skipped: the filter is an optimisation, and guessing
    wrong about a name must never silently drop data.
    """
    try:
        return date.fromisoformat(path.stem.removeprefix("usage-")) >= earliest
    except ValueError:
        return True


def _rows(directory: Path, earliest: date) -> Iterator[dict[str, object]]:
    """Every parseable record, oldest file first.

    A malformed line is skipped rather than fatal. The file is appended to by
    another process while we read it, so a torn final line is an ordinary
    event, not corruption.
    """
    seen = 0
    for path in sorted(directory.glob("usage-*.jsonl")):
        if not _in_range(path, earliest):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            if seen >= MAX_LINES:
                return
            stripped = line.strip()
            if not stripped:
                continue
            seen += 1
            try:
                record = json.loads(stripped)
            except ValueError:
                continue
            if isinstance(record, dict):
                yield record


def _int(record: dict[str, object], key: str) -> int:
    value = record.get(key)
    return int(value) if isinstance(value, int) else 0


def _number(record: dict[str, object], key: str) -> float | None:
    """A nullable numeric field. Null is kept as null rather than coerced to 0.

    ``ttft_ms`` and ``tokens_per_second`` are genuinely absent on many rows --
    non-streaming cloud calls have no time-to-first-token to report -- and a 0
    would drag a median toward a value no call ever achieved.
    """
    value = record.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


@dataclass
class _ModelAcc:
    """Mutable accumulator. Samples are kept so medians can be taken at the end."""

    backend: str = ""
    calls: int = 0
    failed_calls: int = 0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    durations: list[float] = field(default_factory=list)
    ttfts: list[float] = field(default_factory=list)
    rates: list[float] = field(default_factory=list)

    def freeze(self, model: str) -> ModelStats:
        return ModelStats(
            model=model,
            backend=self.backend,
            calls=self.calls,
            failed_calls=self.failed_calls,
            input_tokens=self.input_tokens,
            cached_input_tokens=self.cached_input_tokens,
            output_tokens=self.output_tokens,
            duration_ms_median=int(median(self.durations)) if self.durations else 0,
            duration_ms_max=int(max(self.durations)) if self.durations else 0,
            ttft_ms_median=int(median(self.ttfts)) if self.ttfts else None,
            ttft_ms_samples=len(self.ttfts),
            tokens_per_second_median=round(median(self.rates), 1) if self.rates else None,
            tokens_per_second_samples=len(self.rates),
        )


def _add(totals: LogTotals, record: dict[str, object], *, failed: bool) -> LogTotals:
    return LogTotals(
        calls=totals.calls + 1,
        input_tokens=totals.input_tokens + _int(record, "input_tokens"),
        cached_input_tokens=totals.cached_input_tokens + _int(record, "cached_tokens"),
        output_tokens=totals.output_tokens + _int(record, "output_tokens"),
        failed_calls=totals.failed_calls + int(failed),
    )


def read_since(since: datetime, *, directory: Path | None = None) -> LogReport:
    """Totals from every logged request at or after ``since``."""
    folder = directory or DEFAULT_USAGE_DIR
    if not folder.is_dir():
        return LogReport(
            available=False,
            detail=(
                f"No Lemonade usage log at {folder}. It is an optional feature of the "
                "sidecar; the ledger is unaffected."
            ),
        )

    files = len(list(folder.glob("usage-*.jsonl")))
    cloud, local = LogTotals(), LogTotals()
    per_model: dict[str, _ModelAcc] = {}
    embedding_input = 0
    matched = 0

    # A day of slack: the file name is Lemonade's local date and `since` is
    # UTC, so the window's first record can legitimately sit in the file named
    # for the day before.
    earliest = (since - timedelta(days=1)).date()
    for record in _rows(folder, earliest):
        stamp = record.get("ts")
        if not isinstance(stamp, str):
            continue
        try:
            when = parse_iso(stamp)
        except ValueError:
            continue
        if when < since:
            continue
        matched += 1

        failed = record.get("status") != "ok"
        if record.get("request") == "embeddings":
            embedding_input += _int(record, "input_tokens")
        if record.get("backend") == "cloud":
            cloud = _add(cloud, record, failed=failed)
        else:
            local = _add(local, record, failed=failed)

        name = record.get("model")
        if isinstance(name, str) and name:
            acc = per_model.setdefault(name, _ModelAcc())
            acc.backend = str(record.get("backend") or "")
            acc.calls += 1
            acc.failed_calls += int(failed)
            acc.input_tokens += _int(record, "input_tokens")
            acc.cached_input_tokens += _int(record, "cached_tokens")
            acc.output_tokens += _int(record, "output_tokens")
            # Duration is recorded for failures too -- see ModelStats.
            for key, bucket in (
                ("duration_ms", acc.durations),
                ("ttft_ms", acc.ttfts),
                ("tokens_per_second", acc.rates),
            ):
                value = _number(record, key)
                if value is not None:
                    bucket.append(value)

    if not files:
        return LogReport(
            available=False,
            detail=f"{folder} holds no usage-*.jsonl files.",
            files=0,
        )

    return LogReport(
        available=True,
        detail=f"{matched} logged requests in window, from {files} file(s).",
        files=files,
        cloud=cloud,
        local=local,
        embedding_input_tokens=embedding_input,
        # Most input tokens first: the ordering that answers "what is this
        # costing", with cloud naturally rising above a chatty local model.
        by_model=tuple(
            sorted(
                (acc.freeze(name) for name, acc in per_model.items()),
                key=lambda row: (row.backend != "cloud", -row.input_tokens),
            )
        ),
    )

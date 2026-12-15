# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Turn a sync's events into the plain lines its live log shows.

The pipeline is already instrumented through ``events.emit``; this module is a
*tap* on that bus for the duration of one sync, so no connector or stage has to
know the live log exists. It writes warnings and side notes -- a throttled
Graph call, a file that would not download, a cluster that failed. The main
narrative (what started, what finished, how many) is written by the pipeline
directly with ``stage_log.log_line``, because it holds the counts and a tap
would have to reverse-engineer them from strings.

Two rules shape the wording.

**Nobody reading the chat knows what a 401 is.** Every error is reduced to a
short phrase by ``friendly_error`` -- "not connected", "timed out" -- and the
raw text never reaches the log.

**Only the sync's own thread counts.** A chat turn can run during a sync, and
its Graph throttling or model failures are not this sync's. The sync pipeline
is single-threaded, so the thread that attached the tap is the whole filter.

Nothing here is persisted: the log lives as long as the sync does.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from .events import BUS, Event
from .storage.stage_log import FETCH, current_stage, log_line

SOURCE_LABELS = {
    "gmail": "Gmail",
    "outlook_mail": "outlook mail",
    "outlook_calendar": "outlook calendar",
    "teams": "teams",
    "jira": "jira",
    "github": "github",
    "hackernews": "hacker news",
    "files": "local files",
    "shared": "shared files",
    "onenote": "OneNote",
}


def source_label(source: str) -> str:
    """How a source is named at the start of a log line."""
    kind = source.rsplit("/", 1)[-1] if source.startswith("account/") else source
    if source.startswith("account/") and kind not in SOURCE_LABELS:
        return "Connected source"
    return SOURCE_LABELS.get(kind, kind.replace("_", " "))


def short_model(model: str, placement: str) -> str:
    """`amdoai.gpt-6-sol` -> `gpt-6-sol`; the placement already says cloud."""
    if placement == "cloud" and "." in model:
        return model.split(".", 1)[1]
    return model


# Order matters: an auth failure is often *also* a 4xx with "error" in it, and
# "not connected" is the one that tells the reader what to do.
_GRAPH_STATUS = re.compile(
    r"\bgraph\s+(?:http|returned)\s+(?P<status>\d{3})\b", re.IGNORECASE
)


_FRIENDLY: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), phrase)
    for pattern, phrase in (
        (
            r"\b40[13]\b|unauthori[sz]ed|forbidden|not signed in|sign[- ]?in|"
            r"expired|AADSTS|credential|no token|invalid[_ ](token|grant|key)|"
            r"not connected|needs_sign_in",
            "not connected",
        ),
        (r"\b429\b|throttl|rate.?limit", "rate limited"),
        (r"timed? ?out|timeout", "timed out"),
        (
            r"connect(ion)?[ _]?(error|refused|reset|aborted)|unreachable|"
            r"name resolution|getaddrinfo|max retries|no connection",
            "couldn't reach the service",
        ),
        (r"context size|context length|too many tokens", "too long for the model"),
        (r"model_not_found|model not found", "model not available"),
        (r"\b404\b|not found", "not found"),
        (r"\b5\d\d\b|server error|internal error", "the service had an error"),
        (r"Incomplete OneNote sync", "some notes couldn't be refreshed"),
    )
)


def friendly_error(text: str) -> str:
    """A short phrase a non-engineer can act on. Never the raw error."""
    graph_status = _GRAPH_STATUS.search(text or "")
    if graph_status is not None:
        status = int(graph_status["status"])
        if status in {401, 403}:
            return "not connected"
        if status in {503, 504}:
            return "unavailable. We'll try again next sync."
        if status == 429:
            return "rate limited"
        if status == 404:
            return "not found"
        if 500 <= status < 600:
            return "the service had an error"
        return "something went wrong"
    for pattern, phrase in _FRIENDLY:
        if pattern.search(text or ""):
            return phrase
    return "something went wrong"


_CHAIN_LOOKUPS = {
    "org_chain.me.failed": "your profile",
    "org_chain.manager.failed": "your manager",
    "org_chain.direct_reports.failed": "your direct reports",
    "org_chain.skip_manager.failed": "your skip manager",
    "org_chain.peers.failed": "your peers",
    "collect.identity.failed": "your profile",
    "collect.chain.failed": "your reporting chain",
}

# Events whose line depends on nothing but the error phrase. `{why}` is that
# phrase; a template without it ignores the error.
_STATIC: dict[str, tuple[str, str]] = {
    "connector.is_configured.failed": (
        "warn", "{source}: couldn't check whether it's connected"
    ),
    "onenote.site.skipped": ("warn", "onenote: skipped a shared notebook site ({why})"),
    "onenote.notebooks.failed": ("warn", "onenote: skipped a notebook site ({why})"),
    "onenote.section.skipped": ("warn", "onenote: skipped a section ({why})"),
    "onenote.page.failed": ("warn", "onenote: skipped a page ({why}); will retry next sync"),
    "extract.gate.failed": ("warn", "triage: a thread failed ({why}), moving on"),
    "extract.failed": ("warn", "extract: a thread failed ({why}), moving on"),
    "associate.failed": (
        "warn", "projects: a batch failed ({why}); those tasks are retried next sync"
    ),
    "rank.failed": ("warn", "rank: kept the default order ({why})"),
    "compose.failed": ("warn", "briefing: used the plain summary ({why})"),
    "briefing.not_saved": ("warn", "briefing: not saved, no source returned anything"),
    "index.vectors_current": ("info", "search index: already up to date"),
    "index.batch_retrying": ("info", "search index: retrying a batch with shorter text"),
    "index.batch_failed": ("warn", "search index: a batch failed ({why})"),
    "index.images_failed": (
        "warn", "search index: couldn't index the pictures in one item"
    ),
}

Line = tuple[str, str]


def describe(event: Event, *, stage: str = "", source: str = "") -> Line | None:
    """The ``(level, text)`` line an event deserves, or None for most events."""
    d = event.data
    t = event.type
    why = friendly_error(str(d.get("error", "")))

    if t in _CHAIN_LOOKUPS:
        if why == "not connected":
            why = "directory access unavailable"
        return "warn", f"identity: couldn't look up {_CHAIN_LOOKUPS[t]} ({why})"
    if t in _STATIC:
        level, template = _STATIC[t]
        name = source_label(str(d.get("source", "")))
        return level, template.format(why=why, source=name)
    if t == "fetch.first_run":
        days = max(1, round(int(d.get("lookback_hours", 0)) / 24))
        limit = int(d.get("max_items", 0))
        name = source_label(str(d.get("source", "")))
        return "info", f"{name}: first sync, looking back {days} days (max {limit:,})"
    if t == "files.hydrate_failed":
        return "warn", f"local files: couldn't download \"{d.get('name', '')}\" ({why})"
    if t == "onenote.sections.failed":
        return "warn", f"onenote: skipped notebook \"{d.get('notebook', '')}\" ({why})"
    if t == "graph.throttled":
        subject = source_label(source) if stage == FETCH and source else "microsoft graph"
        delay = d.get("delay_s")
        wait = f", retrying in {float(delay):.0f}s" if isinstance(delay, int | float) else ""
        reason = (
            "rate limited by Microsoft"
            if d.get("status") == 429
            else "Microsoft had a temporary server error"
        )
        return "warn", f"{subject}: {reason}{wait}"
    if t == "graph.deferred":
        subject = source_label(source) if stage == FETCH and source else "microsoft graph"
        return "warn", f"{subject}: unavailable. We'll try again next sync."
    if t == "review.failed":
        return "warn", f"code review: {d.get('pr', 'a pull request')} failed ({why})"
    if t == "index.skipped":
        reason = friendly_error(str(d.get("reason", "")))
        return "warn", f"search index: skipped ({reason})"
    if t == "index.vectors_started":
        return "info", f"search index: embedding {int(d.get('pending', 0)):,} items"
    if t == "index.vectors_finished":
        failed = int(d.get("failed", 0))
        tail = f", {failed:,} failed" if failed else ""
        level = "warn" if failed else "info"
        return level, f"search index: {int(d.get('embedded', 0)):,} items embedded{tail}"
    return None


_source: str = ""


def set_current_source(source: str) -> None:
    """Which source the fetch loop is in, so a Graph throttle names it."""
    global _source
    _source = source


@contextmanager
def attached() -> Iterator[None]:
    """Feed this thread's events into the live log until the block exits."""
    owner = threading.get_ident()
    # One line per distinct message: a loop that fails the same way 290 times
    # says so once, and the stage's own "done" line carries the count.
    seen: set[str] = set()

    def tap(event: Event) -> None:
        if threading.get_ident() != owner:
            return
        line = describe(event, stage=current_stage(), source=_source)
        if line is None or line[1] in seen:
            return
        seen.add(line[1])
        log_line(line[1], level=line[0])

    hook: Callable[[Event], None] = tap
    BUS.add_tap(hook)
    try:
        yield
    finally:
        BUS.remove_tap(hook)
        set_current_source("")

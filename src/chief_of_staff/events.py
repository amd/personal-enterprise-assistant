# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""In-process event bus for pipeline progress.

Borrowed from the actboard prior art, which got this right: instrument the
pipeline exactly once, then let any consumer attach. ``emit()`` is a no-op until
a subscriber exists, so the CLI path costs nothing and the pipeline never
imports anything UI-shaped.

The FastAPI layer drains a subscriber queue into SSE; the CLI attaches a Rich
renderer; tests attach a list.

A *tap* is the synchronous sibling of a subscriber: a callback run on the
emitting thread, inline. ``progress_feed`` uses one to turn a sync's events
into the lines its live view shows, and needs the emitting thread to tell a
sync's events from a chat turn's. A tap does not make ``active`` true --
``active`` means "someone will read a frame", which a tap never does.
"""

from __future__ import annotations

import queue
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from .diagnostics import record_event
from .time_utils import isoformat, utc_now


@dataclass(frozen=True, slots=True)
class Event:
    type: str
    at: str
    data: dict[str, Any] = field(default_factory=dict)


class EventBus:
    """Fan-out to zero or more subscriber queues. Thread-safe, never blocks."""

    def __init__(self, maxsize: int = 1000) -> None:
        self._subscribers: list[queue.Queue[Event]] = []
        self._taps: list[Callable[[Event], None]] = []
        self._lock = threading.Lock()
        self._maxsize = maxsize

    @property
    def active(self) -> bool:
        with self._lock:
            return bool(self._subscribers)

    def emit(self, type_: str, /, **data: Any) -> None:
        record_event(type_, data)
        # Cheap exit when nobody is listening -- this is what makes it free to
        # instrument the pipeline densely.
        with self._lock:
            if not self._subscribers and not self._taps:
                return
            subscribers = list(self._subscribers)
            taps = list(self._taps)

        event = Event(type=type_, at=isoformat(utc_now()), data=data)
        for q in subscribers:
            try:
                q.put_nowait(event)
            except queue.Full:
                # A slow consumer must never stall the briefing. Dropping is the
                # correct trade for progress events.
                pass
        for tap in taps:
            try:
                tap(event)
            except Exception:  # noqa: S112 -- a tap is bookkeeping; it must never fail the emitter
                continue

    def add_tap(self, tap: Callable[[Event], None]) -> None:
        with self._lock:
            self._taps.append(tap)

    def remove_tap(self, tap: Callable[[Event], None]) -> None:
        with self._lock:
            if tap in self._taps:
                self._taps.remove(tap)

    @contextmanager
    def subscribe(self) -> Iterator[queue.Queue[Event]]:
        q: queue.Queue[Event] = queue.Queue(maxsize=self._maxsize)
        with self._lock:
            self._subscribers.append(q)
        try:
            yield q
        finally:
            with self._lock:
                self._subscribers.remove(q)


BUS = EventBus()


def emit(type_: str, /, **data: Any) -> None:
    BUS.emit(type_, **data)

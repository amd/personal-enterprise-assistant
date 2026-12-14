# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Measure model and tool invocations made during one stage.

The agent can execute tools concurrently, so the counters use a lock and the
durations are summed invocation time.  That is intentionally different from a
turn's wall-clock duration: two tools that overlap for one second contribute
two seconds of tool work.  The middleware surrounds the handler once, so an
SDK retry inside that handler remains one logical invocation.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, TypeVar

CallKind = Literal["inference_calls", "tool_calls"]
T = TypeVar("T")


@dataclass
class _CallCounter:
    count: int = 0
    duration_ms: float = 0.0
    failed: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "count": self.count,
            "duration_ms": round(self.duration_ms),
            "failed": self.failed,
        }


class CallTimings:
    """Thread-safe metrics for one stage, including parallel tool calls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._inference = _CallCounter()
        self._tools = _CallCounter()

    def measure(self, kind: CallKind, action: Callable[[], T]) -> T:
        """Run one invocation, recording its elapsed time even when it raises."""
        # Python 3.12 on Windows uses GetTickCount64 for monotonic(), with
        # 15.625 ms resolution. perf_counter uses QueryPerformanceCounter so
        # short tool calls retain their measured duration.
        started = time.perf_counter()
        failed = True
        try:
            result = action()
            # A tool handler can represent a handled failure as a ToolMessage
            # instead of raising it.  Count that as failed too, because the
            # model received an error result and may spend another round on it.
            failed = kind == "tool_calls" and getattr(result, "status", "") == "error"
            return result
        finally:
            elapsed = (time.perf_counter() - started) * 1000
            with self._lock:
                counter = self._inference if kind == "inference_calls" else self._tools
                counter.count += 1
                counter.duration_ms += elapsed
                counter.failed += int(failed)

    def detail(self) -> dict[str, dict[str, int]]:
        """The stable, JSON-ready shape stored on a stage row."""
        with self._lock:
            return {
                "inference_calls": self._inference.as_dict(),
                "tool_calls": self._tools.as_dict(),
            }

# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Pipeline progress, streamed to the UI.

``events.BUS`` is already instrumented across the whole pipeline and costs
nothing when nobody is listening, so this module is only a transport: subscribe
a queue, drain it, write each event as an SSE frame.

Two details are load-bearing rather than incidental.

**The queue is drained with a timeout, not a blocking get.** A blocking read
would hold a worker thread until the next event, which on a quiet afternoon is
hours; worse, the client disconnecting would not be noticed until then, so the
subscriber would never be removed and the bus would fan out to a queue nobody
reads until it filled. The timeout is what makes disconnection observable.

**Heartbeats go out on every idle tick.** A proxy, a sleeping laptop or a
closed lid all kill an idle connection silently, and the UI's first clue would
be a briefing that never appeared to start. A comment frame costs two bytes and
turns that into a reconnect.
"""

from __future__ import annotations

import json
import queue
from collections.abc import AsyncIterator
from typing import Any

import anyio
from fastapi import Request

from ..events import BUS, Event

# Long enough to be cheap, short enough that a closed tab is noticed promptly.
IDLE_TICK_S = 15.0

# How long a drain waits before checking whether the client is still there.
POLL_S = 0.5


def frame(event: Event) -> dict[str, Any]:
    return {
        "event": event.type,
        "data": json.dumps({"at": event.at, **event.data}, default=str),
    }


async def event_stream(request: Request) -> AsyncIterator[dict[str, Any]]:
    """Yield SSE frames until the client goes away."""
    with BUS.subscribe() as inbox:
        idle = 0.0
        while True:
            if await request.is_disconnected():
                return
            try:
                event = inbox.get_nowait()
            except queue.Empty:
                await anyio.sleep(POLL_S)
                idle += POLL_S
                if idle >= IDLE_TICK_S:
                    idle = 0.0
                    yield {"event": "ping", "data": "{}"}
                continue
            idle = 0.0
            yield frame(event)

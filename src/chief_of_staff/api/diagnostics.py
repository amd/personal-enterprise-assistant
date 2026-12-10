# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""ASGI-level timing without headers, request bodies, query strings or IDs."""

from __future__ import annotations

import time
from uuid import uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..diagnostics import detail, failure


class DiagnosticsMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        started = time.monotonic()
        request_id = uuid4().hex
        kind = scope["type"]
        detail("asgi.start", kind=kind, request_id=request_id)

        async def traced_send(message: Message) -> None:
            if message["type"] in {
                "http.response.start",
                "lifespan.startup.complete",
                "lifespan.shutdown.complete",
                "lifespan.startup.failed",
                "lifespan.shutdown.failed",
            }:
                detail(
                    "asgi.response",
                    request_id=request_id,
                    kind=message["type"],
                    status=message.get("status"),
                    route=getattr(scope.get("route"), "path", None),
                    duration_ms=round((time.monotonic() - started) * 1000),
                )
            await send(message)

        try:
            await self.app(scope, receive, traced_send)
        except BaseException as exc:
            failure("asgi.failed", exc, request_id=request_id)
            raise
        finally:
            route = scope.get("route")
            detail(
                "asgi.end",
                request_id=request_id,
                kind=kind,
                route=getattr(route, "path", None),
                duration_ms=round((time.monotonic() - started) * 1000),
            )

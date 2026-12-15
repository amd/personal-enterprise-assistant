# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Turning a crashed route into a response the browser will actually deliver.

Starlette installs ``ServerErrorMiddleware`` as the **outermost** layer of
every app -- above all user middleware, ``CORSMiddleware`` included. An
exception that escapes a route therefore propagates *past* ``CORSMiddleware``,
whose header-adding ``send`` wrapper never runs because no response was ever
sent through it, and is turned into a bare 500 written to the original
``send``. The result is a 500 with no ``Access-Control-Allow-Origin``.

A browser will not hand a cross-origin response lacking that header to
JavaScript at all, so the webview sees a rejected ``fetch`` and reports
"backend unreachable" -- while the route was answering 500 the whole time. The
incident this was found by was ``sqlite3.OperationalError: no such table:
run_stages``, which appeared nowhere except the backend log.

**``add_exception_handler`` is not the fix, measured.** Starlette consumes a
handler registered for ``Exception`` (or for ``500``) *into*
``ServerErrorMiddleware``, so it runs in that same outermost position and its
response still bypasses CORS: it tidies the body and leaves the header absent.
Ordering is the entire mechanism, not the catching -- this identical catcher
registered *after* the ``add_middleware`` calls reproduces the bug exactly.

**Pure ASGI, not ``BaseHTTPMiddleware``.** ``BaseHTTPMiddleware`` wraps
responses through an anyio task group and is long documented to break
streaming responses, background tasks and exception propagation. This process
holds the SSE stream (``sse-starlette``), so that would trade a visible bug for
an intermittent one.

**The traceback is logged here, deliberately.** Today ``ServerErrorMiddleware``
re-raises after responding, and that re-raise is what uvicorn logs -- so the
backend log is the only place the real error appears. Swallowing the exception
to return a tidy 500 produces no propagation at all, which would gain a status
code for the client and lose server-side diagnosis entirely. The body sent
back carries no exception text: it can hold SQL, filesystem paths and, on
``/auth/*``, credential material, which is the same reason
``_validation_without_the_input`` exists on the 422 path.
"""

from __future__ import annotations

import logging
import time

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..diagnostics import failure

logger = logging.getLogger(__name__)

# `{"reason", "message", "remedy"}` under FastAPI's own `detail` wrapper, the
# shape `routes/auth.py` and `routes/voice.py` already use and the one
# `desktop/src/lib/api.ts` parses: `reason` to branch on, `message` to show.
# Starlette's default 500 is the plain string `Internal Server Error`, which
# is not JSON, so `api.ts` falls back to `response.statusText` and the user is
# told "Internal Server Error" and nothing else.
_BODY = {
    "detail": {
        "reason": "server_error",
        "message": "The Chief of Staff service hit an unexpected error.",
        "remedy": "Check the service log for the traceback.",
    }
}


class UnhandledErrorMiddleware:
    """Answer 500 from *inside* the CORS layer, so the headers get attached."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # First branch, and load-bearing: user ASGI middleware is traversed by
        # the `lifespan` scope too, and this app starts the scheduler there.
        # Catching that would leave `cos serve` up and healthy-looking with the
        # 7am run silently dead. `tests/test_api_security.py`
        # ::TestStartupStillFailsLoudly is the only thing that notices if this
        # line goes away -- verified by deleting it and watching that test fail.
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = False
        start_time = time.monotonic()

        async def _send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                status = message["status"]
                method = scope["method"]
                route = getattr(scope.get("route"), "path", "unmatched")
                if status >= 400 or (
                    method in {"POST", "PUT", "PATCH", "DELETE"}
                    and route != "/internal/desktop-action"
                ):
                    # Route templates omit account IDs, task keys and query strings.
                    severity = logging.WARNING if status >= 400 else logging.INFO
                    logger.log(
                        logging.ERROR if status >= 500 else severity,
                        "%s %s status=%d duration_ms=%d",
                        method, route, status,
                        round((time.monotonic() - start_time) * 1000),
                    )
            await send(message)

        try:
            await self.app(scope, receive, _send)
        except Exception as exc:
            failure("api.unhandled", exc)
            logger.exception(
                "unhandled error serving %s", getattr(scope.get("route"), "path", "unmatched")
            )
            # Once `http.response.start` has gone out there is no second
            # response to send -- a mid-stream failure on the SSE endpoint
            # reaches here with headers already on the wire. Re-raise and let
            # `ServerErrorMiddleware` deal with it rather than corrupting the
            # stream with a second set of headers.
            if started:
                raise
            await JSONResponse(status_code=500, content=_BODY)(scope, receive, send)

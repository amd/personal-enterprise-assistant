# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The local service.

One process holds the API, the scheduler and the SSE stream, and binds to the
loopback interface only. Everything about who may talk to it is in
``api.security``; this module's job is to make sure those checks are applied to
every route rather than to most of them.

That is why ``require_token`` is an *app-level* dependency instead of one
added per route. A dependency you have to remember is one that will eventually
be forgotten on the one new endpoint that needed it most, and the failure is
silent: the route works perfectly, for everyone.

``lifespan`` starts the scheduler with the app and stops it with the app, so a
service that exits does not leave a background thread holding the database.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import Response

from .. import __version__
from ..config import Settings, get_settings
from ..diagnostics import enabled as diagnostics_enabled
from ..models.assignments import hydrate_from_disk
from ..scheduler.service import Scheduler, build_scheduler
from ..sidecar import build_supervisor, start_in_background
from ..voice import hydrate_from_disk as hydrate_voice_from_disk
from .diagnostics import DiagnosticsMiddleware
from .routes import (
    approvals,
    auth,
    briefing,
    calendar,
    chat,
    connections,
    manual,
    models,
    projects,
    scopes,
    system,
    usage,
    voice,
)
from .security import LocalOnlyMiddleware, allowed_origins, require_token
from .unhandled import UnhandledErrorMiddleware

TITLE = "Chief of Staff"

# Pydantic reports a rejected value by quoting it: a validation error carries
# the offending input verbatim under `input` (and sometimes under `ctx`). For
# most routes that is a useful message. For `/auth/*` it means a mistyped
# credential comes straight back out in a 422 body, which is then what the UI
# renders -- reproduced with a one-element list where a string was expected,
# needing no field constraint at all to trigger. Stripped here rather than by
# tightening the models, because the models are already as loose as they can
# be for exactly this reason.
_REDACTED_KEYS = ("input", "ctx")
_SENSITIVE_PREFIX = ("/auth/", "/connections/")


async def _validation_without_the_input(
    request: Request, exc: Exception
) -> Response:
    errors = exc.errors() if isinstance(exc, RequestValidationError) else []
    if request.url.path.startswith(_SENSITIVE_PREFIX):
        errors = [
            {key: value for key, value in error.items() if key not in _REDACTED_KEYS}
            for error in errors
        ]
    return JSONResponse(status_code=422, content=jsonable_encoder({"detail": errors}))


def create_app(
    settings: Settings | None = None,
    *,
    scheduler: Scheduler | None = None,
    with_scheduler: bool = True,
) -> FastAPI:
    config = settings or get_settings()
    config.ensure_dirs()
    # Before anything can build a router. A model assignment the user changed
    # lives in the database, and applying it after the scheduler has captured
    # `config` would be too late for the 7am run -- which is the one caller
    # that never gets a second chance to read it.
    hydrate_from_disk(config)
    # The same path, and for the same class of reason. Without this,
    # `PUT /voice/config` writes a row nobody reads: the next start reverts
    # the hotkey silently while the database goes on saying otherwise, and the
    # settings view shows the stored value until the user presses the key and
    # nothing happens.
    hydrate_voice_from_disk(config)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        jobs = scheduler or build_scheduler(config)
        # Gated on `with_scheduler` along with the schedule itself: both are
        # "this process owns the background work". A test client, and
        # `cos serve --no-scheduler`, get neither -- spawning a sidecar from
        # a unit test would be a surprising thing for one to do.
        sidecar = None
        if with_scheduler and config.lemonade.enabled:
            sidecar = build_supervisor(config)
            # Held on app.state for the process lifetime: on Windows the Job
            # Object handle is what kills the child tree, and letting the
            # supervisor fall out of scope would close it early.
            app.state.lemonade = sidecar
            start_in_background(sidecar, config)
        if with_scheduler:
            jobs.start()
            app.state.scheduler = jobs
        try:
            yield
        finally:
            from ..models.activities import forget_activities

            forget_activities()
            if with_scheduler:
                jobs.stop()
            # Stops only an instance we spawned; `stop()` returns early for an
            # ATTACHED one, so a user's own Lemonade survives our exit.
            if sidecar is not None:
                sidecar.stop()

    app = FastAPI(
        title=TITLE,
        version=__version__,
        lifespan=lifespan,
        dependencies=[Depends(require_token)],
    )
    app.state.scheduler = scheduler
    app.state.settings = config

    # Registered in this order deliberately: Starlette builds its middleware
    # stack outermost-last, so CORS -- added last -- wraps every other user
    # middleware and runs first. That is what lets it answer a preflight OPTIONS request
    # before the Host check or the token dependency ever see it, which is
    # required for the real request to be sent at all. See api/security.py
    # for why this exists and why its origin list is not wider than the
    # checks LocalOnlyMiddleware already enforces.
    # Added first, so it is the *innermost* user middleware -- inside both
    # LocalOnlyMiddleware and CORSMiddleware. That position is the whole
    # mechanism: a 500 built here travels back out through CORSMiddleware's
    # `send` wrapper and collects its headers, where an exception escaping the
    # route would have sailed past that wrapper to Starlette's
    # `ServerErrorMiddleware` and produced a header-less 500 the browser
    # refuses to deliver. Registering the identical catcher *after* these two
    # calls reproduces the bug. `add_exception_handler(Exception, ...)` does
    # not fix it either -- Starlette folds that into `ServerErrorMiddleware`,
    # which is outside CORS. See api/unhandled.py.
    #
    # For the record, since the next person to add middleware will read this:
    # the resolved stack outermost->innermost is `ServerErrorMiddleware`,
    # `ExceptionTelemetryMiddleware` (FastAPI 0.142 inserts this one),
    # `CORSMiddleware`, `LocalOnlyMiddleware`, `UnhandledErrorMiddleware`,
    # `ExceptionMiddleware`, `AsyncExitStackMiddleware`, then the router.
    # Two layers sit above CORS, not one.
    app.add_middleware(UnhandledErrorMiddleware)
    app.add_middleware(LocalOnlyMiddleware, port=config.api_port)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(allowed_origins(config.api_port)),
        allow_credentials=False,
        # `PUT` is here because `PUT /voice/config` is an acceptance criterion
        # of its own and was unreachable from the webview without it: an
        # `OPTIONS` preflight naming `Access-Control-Request-Method: PUT`
        # answered `400 Disallowed CORS method`. The method list is not the
        # boundary -- the Host allowlist, the Origin allowlist and the
        # constant-time bearer token in `api/security.py` are, and none of
        # them moves. `allow_origins` is unchanged and `allow_credentials`
        # stays False.
        #
        # `DELETE` is here for `DELETE /models/{tag}` (issue #71), the Models
        # panel's "Reset to default" -- the first DELETE route, and refused at
        # preflight until this line, so the reset was unreachable from both
        # the packaged and the dev webview. A route with no DELETE handler
        # still answers 405; the preflight grants nothing a route lacks.
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )

    app.add_exception_handler(RequestValidationError, _validation_without_the_input)
    if diagnostics_enabled():
        app.add_middleware(DiagnosticsMiddleware)

    app.include_router(system.router)
    app.include_router(auth.router)
    app.include_router(connections.router)
    app.include_router(briefing.router)
    app.include_router(calendar.router)
    app.include_router(approvals.router)
    app.include_router(chat.router)
    app.include_router(manual.router)
    app.include_router(scopes.router)
    app.include_router(projects.router)
    app.include_router(models.router)
    app.include_router(usage.router)
    app.include_router(voice.router)
    from .routes import model_activities

    app.include_router(model_activities.router)
    return app


# There is deliberately no `serve()` here. One lived at this spot and called
# `uvicorn.run` a second time with its own defaults, carrying the identical
# no-std-handles crash that issue #36 fixed in `cli.serve` -- and its docstring
# presented it as *the* way to run the service, so the next person to trust it
# would have reintroduced the bug. Nothing imported it (repo-wide grep across
# `*.py`, `*.md`, `*.rs`, `*.toml` found zero references, against ten for
# `create_app`). `cos serve` is the only entry point; this module builds the
# app and does not run it.

# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Health, progress, and triggering a run.

``/health`` is the one route reachable without a token, because the UI has to
distinguish "the backend has not started yet" from "my token is wrong" while it
waits for the process to come up. It answers only whether the server is
running, and nothing about the user.
"""

from __future__ import annotations

import getpass
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from ... import __version__
from ...briefing.collect import NO_SOURCES_MESSAGE
from ...connectors.account_collection import for_collection
from ...diagnostics import record
from ...downloads import downloads_dir as _downloads
from ...logs import save_support_log, snapshot_logs
from ...scheduler.jobs import (
    TRIGGER_MANUAL,
    first_sync_started,
    is_briefing_due,
    mark_first_sync_started,
    run_sync,
    sync_in_progress,
)
from ...storage.stage_log import latest_progress
from ..deps import Config, Db
from ..schemas import (
    AccountSyncResult,
    Health,
    ServiceStatus,
    SupportLogExport,
    SyncProgress,
    SyncStarted,
)
from ..sse import event_stream

router = APIRouter(tags=["system"])

# Written out rather than built from a list of table names. An f-string over a
# fixed tuple is safe today and is one careless edit from not being, and it
# reads identically either way -- which is exactly why the linter objects.
COUNTS = {
    "items": "SELECT COUNT(*) AS n FROM items",
    "tasks": "SELECT COUNT(*) AS n FROM tasks",
    "runs": "SELECT COUNT(*) AS n FROM runs",
    "briefings": "SELECT COUNT(*) AS n FROM briefings",
    "calendar_proposals": "SELECT COUNT(*) AS n FROM calendar_proposals",
}


@router.get("/health", response_model=Health)
def health() -> dict[str, Any]:
    """Liveness only. Deliberately says nothing about the user's data."""
    return {"status": "ok", "version": __version__}


@router.post("/support/logs/export", response_model=SupportLogExport)
def export_support_logs(settings: Config) -> SupportLogExport:
    """Save a service log snapshot in the current user's Downloads folder."""
    try:
        data = snapshot_logs(settings.log_dir)
        if not data:
            raise HTTPException(404, "No service logs are available for the last 24 hours.")
        path = save_support_log(_downloads(), data)
    except OSError as exc:
        raise HTTPException(500, "Could not save support logs to Downloads.") from exc
    return SupportLogExport(path=str(path))


class DesktopAction(BaseModel):
    action: Literal[
        "open_log", "reveal_log", "onboarding", "settings_open", "settings_section",
        "theme_changed", "zoom_changed",
    ]
    section: Literal[
        "about", "appearance", "files", "general", "github", "hackernews", "jira",
        "models", "onboarding", "projects", "voice",
    ] | None = None
    outcome: Literal["started", "launched", "missing", "timeout", "failed", "ok", "empty"]
    duration_ms: int = Field(ge=0, le=86_400_000)
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")


@router.post("/internal/desktop-action", status_code=204, include_in_schema=False)
def desktop_action(action: DesktopAction) -> Response:
    """Accept only fixed metadata. Paths and native error text stay in the desktop."""
    record("desktop.action", **action.model_dump(exclude_none=True))
    return Response(status_code=204)


@router.post("/internal/shutdown", status_code=202, include_in_schema=False)
def shutdown_backend(request: Request, background: BackgroundTasks) -> Response:
    """Ask the serving process to shut down after acknowledging the request."""
    shutdown = getattr(request.app.state, "request_shutdown", None)
    if shutdown is None:
        raise HTTPException(status_code=503, detail="This backend cannot shut down on request.")
    background.add_task(shutdown)
    return Response(status_code=202)


@router.get("/status", response_model=ServiceStatus)
def service_status(conn: Db, settings: Config, request: Request) -> dict[str, Any]:
    scheduler = getattr(request.app.state, "scheduler", None)
    try:
        running_as = getpass.getuser().strip() or None
    except (OSError, KeyError, ImportError):
        running_as = None
    return {
        "version": __version__,
        "running_as": running_as,
        "timezone": settings.timezone,
        "briefing_hour": settings.briefing_hour,
        "scheduler_running": bool(scheduler and scheduler.running),
        # The lock itself, read live, rather than a flag this route maintains
        # alongside it. Two booleans for one fact drift the first time an
        # update path is missed, and the drift is invisible until a user is
        # looking at a button that lies.
        "sync_running": sync_in_progress(),
        "next_briefing": scheduler.next_run() if scheduler else "",
        "briefing_due": is_briefing_due(conn, settings),
        # False on a fresh install until the user starts a sync; the UI offers
        # "Start first sync" while it is, and no scheduled job runs.
        "first_sync_started": first_sync_started(conn),
        "counts": {
            name: int(conn.execute(sql).fetchone()["n"]) for name, sql in COUNTS.items()
        },
        "index": _index_state(conn, settings),
    }


def _index_state(conn: Db, settings: Config) -> dict[str, Any]:
    """How much of the store is semantically searchable right now.

    Here rather than on the event stream because the gap it describes outlives
    a run. `index_batch_limit` is 500, so a first install of ~1,100 items is
    indexed over about three passes -- and between them no sync is in flight,
    the live stage log is empty, and the index is still two thirds behind.
    Anything reporting "answers are partial until this finishes" from the
    event stream alone would therefore say it only while a sync happened to be
    running, which is the smaller part of the wait.

    `embedded` can genuinely reach `total`: `embeddable_chunks` keeps the
    first chunk even when every chunk fails the `has_words` gate
    (`search/indexer.py`), so no item is permanently unembeddable and this
    does not stall below 100% forever. That property is what makes it usable
    as "setup is finished" rather than merely as a gauge.
    """
    from ...storage.vectors_repo import ItemVectorsRepo

    model = str(settings.models.embedding_model)
    embedded, total = ItemVectorsRepo(conn).coverage(model)
    return {
        "embedded": embedded, "total": total, "model": model,
        "batch_limit": settings.index_batch_limit, "on_sync": settings.index_on_sync,
    }


@router.post("/sync", response_model=SyncStarted)
def trigger_sync(
    background: BackgroundTasks,
    conn: Db,
    hours: int = 0,
    extract: bool = True,
) -> dict[str, Any]:
    """Start a run in the background and return immediately.

    A full pass takes minutes. Holding the request open for it would time out
    in any client and tell the user nothing on the way; progress arrives on
    ``/events`` instead, which is what the event bus is for.

    Single-flight lives in ``run_sync``, so a user hammering refresh gets one
    run rather than a queue of them -- but that refusal happens in the
    background task, after this has already answered.

    This is also what unlocks the scheduler on a fresh install. The flag is
    written here, before the background task, so the very next ``/status``
    already says so and the UI's "Start first sync" goes away at once.
    """
    if not for_collection(conn):
        raise HTTPException(status_code=409, detail=NO_SOURCES_MESSAGE)
    mark_first_sync_started(conn)
    background.add_task(run_sync, trigger=TRIGGER_MANUAL, hours=hours, extract=extract)
    return {"started": True, "detail": "Watch /events for progress."}


@router.get("/sync/progress", response_model=SyncProgress | None)
def sync_progress() -> dict[str, Any] | None:
    """What the running sync has done so far; null between syncs."""
    return latest_progress()


@router.get("/events")
async def events(request: Request) -> EventSourceResponse:
    """Server-sent events: every stage of the pipeline, as it happens."""
    return EventSourceResponse(event_stream(request))

@router.post(
    "/connections/{connection_id}/accounts/{account_id}/sync", response_model=AccountSyncResult
)
def sync_account(connection_id: str, account_id: str, settings: Config) -> AccountSyncResult:
    """Fetch only a verified account, using the scheduler's normal single-flight guard."""
    try:
        result = run_sync(
            account_target=(connection_id, account_id), settings=settings,
            extract=False, narrate=False, review=False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not result.ran:
        raise HTTPException(status_code=409, detail=result.reason)
    return AccountSyncResult(
        account_id=account_id, items=result.items, failed=result.failed_sources
    )

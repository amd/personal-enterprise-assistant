# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Briefing, tasks and run history."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Query, status

from ...progress_feed import friendly_error
from ...storage.db import guard, transaction
from ...storage.notes_repo import NotesRepo, SavedNote
from ...storage.stages_repo import StagesRepo, totals
from ...storage.tasks_repo import DISMISSED, DONE, OPEN, TasksRepo
from ...time_utils import isoformat, parse_iso, utc_now
from ..deps import Config, Db
from ..schemas import (
    Activity,
    Briefing,
    RunDetail,
    RunRow,
    SourcesStatus,
    TaskDetail,
    TaskEnvelope,
    TaskNote,
    TaskNoteCreate,
    TaskNoteUpdate,
    TaskRow,
)

router = APIRouter(tags=["briefing"])

STATUSES = {OPEN, DONE, DISMISSED}
EDITABLE = {"title", "detail", "priority", "due_at", "project_key"}


@router.get("/briefing", response_model=Briefing)
def latest_briefing(conn: Db) -> dict[str, Any]:
    """The most recent narrative, with the tasks it was written about."""
    row = conn.execute(
        "SELECT * FROM briefings ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    if row is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "No briefing yet. Trigger a sync."
        )
    keys = json.loads(row["task_keys_json"] or "[]")
    repo = TasksRepo(conn)
    return {
        "briefing_id": row["briefing_id"],
        "run_id": row["run_id"],
        "date": row["local_date"],
        "headline": row["headline"],
        "narrative": row["narrative_md"],
        "sources": json.loads(row["status_json"] or "{}"),
        "tasks": [dict(task) for key in keys if (task := repo.get(key)) is not None],
    }


# The single most relevant item behind each task, attached to the list rather
# than fetched per row. A title alone is not identifying -- three separate
# threads legitimately produce three "Respond to Jeremy's message" rows -- and
# the thing that tells them apart is where it came from and what was said.
#
# One query, not one per task: a window function picks the top evidence item
# per task, so the cost is the same whether the list has five rows or two
# hundred. Ordered the same way `TasksRepo.evidence_for` orders, so the line
# shown in the list is the first line shown when the row is expanded.
LIST_SQL = """
WITH ranked AS (
    SELECT e.task_key,
           i.source, i.title, i.author, i.url, i.body,
           ROW_NUMBER() OVER (
               PARTITION BY e.task_key
               ORDER BY e.role DESC, i.last_seen_at DESC
           ) AS rn
      FROM task_evidence e
      JOIN items i ON i.item_key = e.item_key
), source_dates AS (
    -- `created_at` is nullable for legitimate source records. Keep the raw
    -- values together because lexical SQL MIN gets offsets and variable-width
    -- fractions wrong; `_earliest_source_date` compares parsed instants below.
    SELECT e.task_key, json_group_array(i.created_at) AS created_at_json
      FROM task_evidence e
      JOIN items i ON i.item_key = e.item_key
     WHERE i.created_at IS NOT NULL AND trim(i.created_at) <> ''
     GROUP BY e.task_key
)
SELECT t.*,
       r.source AS ctx_source,
       r.title  AS ctx_title,
       r.author AS ctx_author,
       r.url    AS ctx_url,
       r.body   AS ctx_body,
       -- Whether a code review exists, not the review itself. The review is
       -- paragraphs of markdown and belongs on the detail route; this is the
       -- one bit the *list* needs, because without it no row can say it has
       -- one and a review nobody can find is a review nobody reads.
       EXISTS (SELECT 1 FROM task_reviews v WHERE v.task_key = t.task_key) AS has_review,
       d.created_at_json
  FROM board_tasks t
  LEFT JOIN ranked r ON r.task_key = t.task_key AND r.rn = 1
  LEFT JOIN source_dates d ON d.task_key = t.task_key
 WHERE t.status = ? AND t.suppressed = 0
 ORDER BY (t.rank_penalty > 0), t.priority DESC, t.last_evidence_at DESC
"""

# Enough to tell two threads apart at a glance, not enough to read the message
# in a list row. The row expands for the rest.
SNIPPET_CHARS = 120


def _earliest_source_date(serialized: object) -> datetime | None:
    """Return the earliest parseable source creation time from one task's evidence.

    Old database rows can contain missing or malformed values. A task with no
    reliable origin remains visible with an unknown age instead of borrowing a
    sighting, update, schedule, or task timestamp.
    """
    if not isinstance(serialized, str):
        return None
    try:
        values = json.loads(serialized)
    except json.JSONDecodeError:
        return None
    if not isinstance(values, list):
        return None

    dates: list[datetime] = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            continue
        try:
            # Normalize inside the guard: an extreme but syntactically valid
            # offset can overflow only when it converts to UTC.
            dates.append(parse_iso(value.strip()).astimezone(UTC))
        except (TypeError, ValueError, OverflowError):
            continue
    return min(dates, default=None)


def _is_older_than(first_seen: datetime, days: int, now: datetime) -> bool:
    """Whether an instant is strictly outside an age limit without overflow.

    Comparing a `timedelta(days=days)` would overflow for an unnecessarily
    large but otherwise valid query value. ``timedelta.days`` and its remainder
    preserve the exact-cutoff rule without constructing one from user input.
    """
    age = now - first_seen
    return age.days > days or (
        age.days == days and (age.seconds > 0 or age.microseconds > 0)
    )


def _task_row(row: Any, first_seen: datetime | None) -> dict[str, Any]:
    """A task, plus where it came from. The context is null when a task has no
    surviving evidence -- possible after an item is deleted, since the link
    table cascades."""
    task = {
        key: row[key]
        for key in row.keys()
        if not key.startswith("ctx_") and key != "created_at_json"
    }
    task["first_seen_at"] = None if first_seen is None else isoformat(first_seen)
    if row["ctx_source"] is None:
        task["context"] = None
        return task

    body = " ".join(str(row["ctx_body"] or "").split())
    task["context"] = {
        "source": row["ctx_source"],
        "title": row["ctx_title"],
        "author": row["ctx_author"] or "",
        "url": row["ctx_url"] or "",
        "snippet": body[:SNIPPET_CHARS],
    }
    return task


@router.get("/tasks", response_model=list[TaskRow])
def list_tasks(
    conn: Db,
    status_filter: str = OPEN,
    limit: int = 50,
    max_age_days: int | None = Query(default=None, gt=0),
) -> list[dict[str, Any]]:
    if status_filter not in STATUSES:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"status must be one of {sorted(STATUSES)}",
        )
    maximum = min(max(limit, 1), 200)
    now = utc_now() if max_age_days is not None else None
    tasks: list[dict[str, Any]] = []
    # The query deliberately has no SQL LIMIT. Age filtering must happen
    # before the API's response cap, or old high-priority rows consume the
    # window and hide younger rows that should have been returned.
    for row in conn.execute(LIST_SQL, (status_filter,)):
        first_seen = _earliest_source_date(row["created_at_json"])
        if (
            max_age_days is not None
            and now is not None
            and first_seen is not None
            and _is_older_than(first_seen, max_age_days, now)
        ):
            continue
        tasks.append(_task_row(row, first_seen))
        if len(tasks) == maximum:
            break
    return tasks


# An excerpt is for orientation, not for reading the whole message in a
# sidebar -- the link on the row is what takes you to the real thing.
EXCERPT_CHARS = 280


def _evidence(row: Any) -> dict[str, Any]:
    """One item behind a task, trimmed for display.

    ``task_evidence.excerpt`` exists in the schema but nothing in the pipeline
    ever writes it, so it is always ``''``; the body is the only text there is.
    The agent's read tool makes the same substitution for the same reason.
    """
    body = str(row["body"] or "").strip()
    excerpt = str(row["excerpt"] or "").strip() or body
    return {
        "item_key": row["item_key"],
        "source": row["source"],
        "title": row["title"],
        "author": row["author"] or "",
        "url": row["url"] or "",
        # Only calendar items carry occurs_at; a Teams message or a mail keeps
        # its timestamp in created_at, so returning the raw field dates every
        # other kind of evidence as null.
        "occurs_at": row["occurs_at"] or row["created_at"],
        "role": row["role"],
        "excerpt": excerpt[:EXCERPT_CHARS],
    }


def _task_key(repo: TasksRepo, reference: str) -> str:
    """Resolve an internal key or published task handle for every task route."""
    row = repo.get_by_reference(reference)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such task.")
    return str(row["task_key"])


def _note(note: SavedNote) -> dict[str, Any]:
    return {
        "id": note.id,
        "scope": note.scope,
        "topic": note.topic,
        "content": note.content,
        "source_ref": note.source_ref,
        "source_at": note.source_at,
        "updated_at": note.updated_at,
    }


@router.get("/tasks/{task_key}", response_model=TaskDetail)
def get_task(task_key: str, conn: Db) -> dict[str, Any]:
    from ...storage.org_chain_repo import OrgChainRepo
    from ...storage.reviews_repo import ReviewsRepo

    repo = TasksRepo(conn)
    key = _task_key(repo, task_key)
    row = repo.get(key)
    assert row is not None

    rows = repo.evidence_for(key)
    evidence = [_evidence(e) for e in rows]

    # Attached here rather than to the list rows: a review is paragraphs of
    # markdown, and `GET /tasks` is the list the whole to-do view renders.
    # Expanding a row is already the gesture that asks for everything about
    # one task, and this endpoint is what that gesture calls.
    review = ReviewsRepo(conn).get(key)

    # Who, by name, rather than a distance the reader has to decode. Resolved
    # from the people actually on this task's evidence, so it names someone
    # who is really involved -- `signals.chain_distance` describes current evidence
    # while this list may also include earlier participants. Both the address
    # and the display name are offered because Teams carries only the latter.
    member = OrgChainRepo(conn).closest_scoped(
        (item["namespace"], item["author"]) for item in rows if item["author"]
    )

    return {
        "task": dict(row),
        "evidence": evidence,
        "history": [dict(h) for h in repo.history_for(key)],
        "signals": repo.rank_facts(row)[0],
        "chain": None
        if member is None
        else {
            "name": member.display_name or member.person,
            "relation": member.relation,
            "distance": member.distance,
            "phrase": member.phrase,
        },
        "review": None
        if review is None
        else {
            "repo": review.repo,
            "number": review.number,
            "url": review.url,
            "review_md": review.review_md,
            "model": review.model,
            "files": review.files,
            "files_omitted": review.files_omitted,
            "additions": review.additions,
            "deletions": review.deletions,
            "created_at": review.created_at,
            "updated_at": review.updated_at,
        },
        "notes": [
            _note(note)
            for note in NotesRepo(conn).relevant(
                task_key=key, project_key=row["project_key"], limit_per_scope=None
            )
        ],
    }


def _current_note(conn: Db, task_key: str, note_id: int) -> SavedNote:
    tasks = TasksRepo(conn)
    key = _task_key(tasks, task_key)
    task = tasks.get(key)
    assert task is not None
    for note in NotesRepo(conn).relevant(
        task_key=key, project_key=task["project_key"], limit_per_scope=None
    ):
        if note.id == note_id:
            return note
    raise HTTPException(status.HTTP_404_NOT_FOUND, "No such note for this task.")


@router.post("/tasks/{task_key}/notes", response_model=TaskNote, status_code=201)
def create_task_note(task_key: str, body: TaskNoteCreate, conn: Db) -> dict[str, Any]:
    """Add an independent comment to this task only."""
    with guard(conn), transaction(conn):
        key = _task_key(TasksRepo(conn), task_key)
        try:
            return _note(NotesRepo(conn).add_comment(key, body.content))
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


@router.delete("/tasks/{task_key}/notes/{note_id}", status_code=204)
def delete_task_note(task_key: str, note_id: int, updated_at: str, conn: Db) -> None:
    """Remove the displayed note at its original scope."""
    with guard(conn), transaction(conn):
        current = _current_note(conn, task_key, note_id)
        if current.updated_at != updated_at:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "This note changed. Reopen the task and try again."
            )
        NotesRepo(conn).remove(current)


@router.put("/tasks/{task_key}/notes", response_model=TaskNote)
def update_task_note(task_key: str, body: TaskNoteUpdate, conn: Db) -> dict[str, Any]:
    """Correct one note currently relevant to this task."""
    with guard(conn), transaction(conn):
        current = _current_note(conn, task_key, body.id)
        try:
            updated = NotesRepo(conn).edit_from_user(current, body.content, body.updated_at)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        if updated is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "This note changed. Reopen the task and try again."
            )
    return _note(updated)


@router.post("/tasks/{task_key}/status", response_model=TaskEnvelope)
def set_status(
    task_key: str,
    conn: Db,
    new_status: Annotated[str, Body(embed=True, alias="status")],
) -> dict[str, Any]:
    """Complete, dismiss or reopen a task.

    These columns are user-owned and no resync statement names them, so what
    is set here survives every subsequent briefing. That is a property of the
    SQL rather than of this handler.
    """
    if new_status not in STATUSES:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"status must be one of {sorted(STATUSES)}",
        )
    repo = TasksRepo(conn)
    key = _task_key(repo, task_key)
    if not repo.set_status(key, new_status):
        raise HTTPException(404, "No such task.")
    return {"task": dict(repo.get(key) or {})}


@router.post("/tasks/{task_key}/edit", response_model=TaskEnvelope)
def edit_task(
    task_key: str,
    conn: Db,
    field: Annotated[str, Body(embed=True)],
    value: Annotated[Any, Body(embed=True)],
) -> dict[str, Any]:
    """Edit a field and lock it, so the agent stops overwriting it."""
    if field not in EDITABLE:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"field must be one of {sorted(EDITABLE)}"
        )
    repo = TasksRepo(conn)
    key = _task_key(repo, task_key)
    try:
        edited = repo.edit(key, field, value)
    except ValueError as exc:
        # A project move to anything but an existing project -- "Unfiled" (null)
        # is not a choice; handing the task back to the model is unlock.
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    assert edited
    return {"task": dict(repo.get(key) or {})}


@router.post("/tasks/{task_key}/unlock", response_model=TaskEnvelope)
def unlock_task(task_key: str, conn: Db, field: Annotated[str, Body(embed=True)]) -> dict[str, Any]:
    """Hand a field back to the agent."""
    if field not in EDITABLE:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"field must be one of {sorted(EDITABLE)}"
        )
    repo = TasksRepo(conn)
    key = _task_key(repo, task_key)
    if not repo.unlock(key, field):
        raise HTTPException(404, "No such task.")
    return {"task": dict(repo.get(key) or {})}


@router.get("/runs", response_model=list[RunRow])
def list_runs(conn: Db, limit: int = 20) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (min(max(limit, 1), 100),)
    )
    return [dict(row) for row in rows]


@router.get("/runs/{run_id}/stages", response_model=RunDetail)
def run_stages(conn: Db, run_id: str) -> dict[str, Any]:
    """Where one run's time went, stage by stage."""
    run = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such run.")
    stages = StagesRepo(conn).for_run(run_id)
    # An empty list rather than a 404 when a run predates migration 009 or is
    # still in flight: the run is real and its header is worth returning.
    return {
        "run": dict(run),
        "stages": [s.as_dict() for s in stages],
        "totals": totals(stages),
    }


@router.get("/activity", response_model=list[Activity])
def activity(conn: Db, limit: int = 50) -> list[dict[str, Any]]:
    """Recent sync runs, newest first, each with its stages.

    Sync runs *only*, despite the table holding chat turns too:
    ``StagesRepo.recent`` defaults to ``kinds=(SYNC,)`` and this route does not
    override it. The docstring used to say "and chat turns", which was false
    for as long as that default has stood -- a chat turn's stage row is written
    (``Conversation._record_stage``) and then filtered out here.

    The desktop gets chat turns from ``GET /chat/sessions/{id}`` instead, each
    carrying its own ``at``, and interleaves the two itself. That is the right
    seam: a turn's bubbles are what the stream renders, and a stage row has no
    text in it.
    """
    return [a.as_dict() for a in StagesRepo(conn).recent(limit=limit)]


@router.get("/sources", response_model=SourcesStatus)
def source_status(conn: Db, settings: Config) -> dict[str, Any]:
    """Per-source health, which is what makes a thin briefing explainable."""
    states = [dict(row) for row in conn.execute("SELECT * FROM source_state ORDER BY source")]
    for state in states:
        if state["source"].startswith("account/") and state["last_error"]:
            state["last_error"] = friendly_error(state["last_error"])
    return {
        "timezone": settings.timezone,
        "briefing_hour": settings.briefing_hour,
        "sources": states,
    }

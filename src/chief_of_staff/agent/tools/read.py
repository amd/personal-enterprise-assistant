# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What the conversation agent is allowed to know.

Every lookup uses the local store. Project filing uses a separate authorized callback.
The agent never re-fetches from Graph, Jira or GitHub. The
briefing the user is looking at was built from stored items, and an explanation
assembled from a *fresh* fetch can cite something the briefing never saw.
"Why is this at the top?" has to be answerable from the same evidence that put
it there, or the answer is a different claim that happens to sound like one.

Everything returned here is **untrusted text**. Mail bodies, Jira descriptions
and Hacker News titles are written by other people, and they arrive in the same
context as the calendar tools. Two consequences are built in rather than hoped
for:

* every field that carries body text is truncated hard, because a long injected
  payload is more convincing than a short one and costs the user tokens either
  way;
* nothing here returns an event id in a shape the calendar tools would accept
  from free text -- calendar lookups return real ids on purpose, since
  those come from the store and are exactly the set the user has been shown.

The tools are built by a factory rather than declared at module scope because
each one closes over a connection. A module-level tool would need a global
connection, and SQLite objects are not safe to share across threads.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from langchain_core.tools import BaseTool, tool

from ... import search
from ...errors import UpstreamError
from ...events import emit
from ...search import Backend
from ...search.keyword import columns, row_to_hit
from ...storage.calendar_events import resolve_event_id
from ...storage.db import guard
from ...storage.notes_repo import NotesRepo
from ...storage.projects_repo import UNFILED_NAME
from ...storage.reviews_repo import ReviewsRepo
from ...time_utils import isoformat, parse_iso, utc_now

# Long enough to explain a task, short enough that fifty of them do not fill a
# context window -- and short enough that an injected instruction buried in a
# mail body gets cut off more often than not.
SNIPPET = 400
EVIDENCE_SNIPPET = 600
MAX_ROWS = 50


def _clip(value: object, limit: int = SNIPPET) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else f"{text[:limit]}..."


def _rows(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...]) -> list[sqlite3.Row]:
    """Every read goes through the connection's lock.

    LangGraph runs the tool calls of one turn concurrently, and a
    sqlite3.Connection is not safe for that -- see storage.db.guard.
    """
    with guard(conn):
        return list(conn.execute(sql, params))


def _row(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...]) -> sqlite3.Row | None:
    with guard(conn):
        found: sqlite3.Row | None = conn.execute(sql, params).fetchone()
    return found


def _project(row: sqlite3.Row) -> dict[str, Any]:
    """Expose the same project ID the user sees in the task list."""
    if row["project_key"] is None:
        return {"project": {"project_key": None, "name": UNFILED_NAME}}
    return {
        "project": {
            "project_id": row["project_id"],
            "project_key": row["project_key"],
            "name": row["project_name"],
        }
    }


def list_tasks(
    conn: sqlite3.Connection, limit: int = 20, status: str = "open", keys: list[str] | None = None
) -> str:
    """List the user's tasks, highest priority first.

    Args:
        limit: How many to return, at most 50.
        status: One of open, done, dismissed, likely_done.
    """
    rows = _rows(
        conn,
        """
        SELECT t.task_key, t.handle, t.title, t.intent, t.priority, t.status, t.due_at,
               t.rank_rationale, t.project_key, p.name AS project_name, p.handle AS project_id
          FROM board_tasks t
          LEFT JOIN projects p ON p.project_key = t.project_key
         WHERE t.status = ? AND t.suppressed = 0
           AND (?2 IS NULL OR t.task_key IN (SELECT value FROM json_each(?2)))
         ORDER BY (t.rank_penalty > 0), t.priority DESC, t.last_evidence_at DESC
         LIMIT ?
        """,
        (status, json.dumps(keys) if keys is not None else None, min(max(int(limit), 1), MAX_ROWS)),
    )
    return json.dumps(
        [
            {
                "task_key": row["task_key"],
                "handle": row["handle"],
                "title": _clip(row["title"], 200),
                "intent": row["intent"],
                "priority": row["priority"],
                "due_at": row["due_at"],
                "why": _clip(row["rank_rationale"], 200),
                **_project(row),
            }
            for row in rows
        ]
    )


def get_task(conn: sqlite3.Connection, task_key: str) -> str:
    """Everything known about one task, including the items that justify it.

    Use this before explaining why a task matters. The `evidence` list is
    the source material the task was extracted from; cite it rather than
    describing it from memory.

    For a pull request review, `code_review` is the review this application
    already wrote after reading the diff. Quote it rather than forming a
    fresh opinion -- you cannot see the diff from here, and the stored
    review is what the user is looking at on screen.

    Args:
        task_key: The task_key or short handle from list_tasks.
    """
    row = _row(
        conn,
        """
        SELECT t.*, p.name AS project_name, p.handle AS project_id
          FROM tasks t
          LEFT JOIN projects p ON p.project_key = t.project_key
         WHERE t.task_key = ?1 OR lower(t.handle) = lower(?1)
            OR t.task_key = (SELECT task_key FROM task_handle_registry WHERE handle = ?1)
        """,
        (task_key,),
    )
    if row is None:
        return json.dumps({"error": "No such task."})

    resolved_key = str(row["task_key"])
    with guard(conn):
        notes = NotesRepo(conn).relevant(task_key=resolved_key, project_key=row["project_key"])

    review = ReviewsRepo(conn).get(resolved_key)

    evidence = _rows(
        conn,
        """
        SELECT i.item_key, i.source, i.title, i.author, i.url, i.occurs_at,
               i.created_at, i.body, e.role, e.excerpt
          FROM task_evidence e
          JOIN items i ON i.item_key = e.item_key
         WHERE e.task_key = ?
         ORDER BY e.role DESC, i.last_seen_at DESC
        """,
        (resolved_key,),
    )
    return json.dumps(
        {
            "task_key": row["task_key"],
            "handle": row["handle"],
            "title": row["title"],
            "detail": _clip(row["detail"], EVIDENCE_SNIPPET),
            "notes": [
                {
                    "scope": n.scope,
                    "topic": n.topic,
                    "content": n.content,
                    "source_ref": n.source_ref,
                    "source_at": n.source_at,
                }
                for n in notes
            ],
            "intent": row["intent"],
            "priority": row["priority"],
            "status": row["status"],
            "due_at": row["due_at"],
            "why": row["rank_rationale"],
            "edited_by_user": bool(row["user_touched_at"]),
            **_project(row),
            # Sent whole rather than clipped: the point of carrying it is
            # that the model can answer "what did you find in Dana's PR"
            # accurately, and a review cut off mid-finding would invite it
            # to finish the sentence itself.
            "code_review": None
            if review is None
            else {
                "pull_request": review.pr,
                "url": review.url,
                "reviewed_at": review.updated_at,
                "files_reviewed": review.files,
                "files_omitted": review.files_omitted,
                "review": review.review_md,
            },
            "evidence": [
                {
                    "item_key": e["item_key"],
                    "source": e["source"],
                    "title": _clip(e["title"], 200),
                    "from": e["author"],
                    "url": e["url"],
                    # Same fallback as search_items: only calendar items
                    # carry occurs_at, so citing evidence without this
                    # hands the model a dateless quote to reason about.
                    "when": e["occurs_at"] or e["created_at"],
                    "role": e["role"],
                    "text": _clip(e["excerpt"] or e["body"], EVIDENCE_SNIPPET),
                }
                for e in evidence
            ],
        }
    )


def build_read_tools(
    conn: sqlite3.Connection,
    *,
    backend: Backend | None = None,
    settings: object | None = None,
    base_url: str = "",
    managed_default: bool = False,
    assign_event: Callable[[str, str], str] | None = None,
    meeting_matches: set[str] | None = None,
) -> list[BaseTool]:
    """Read-only tools over the stored briefing.

    ``backend`` decides how ``search_items`` finds things. Given ``settings``
    and a ``base_url`` it builds the one named by ``models.search_backend``
    -- hybrid by default, so a paraphrase can match -- and falls back to
    keyword search when the embedder cannot be built or Lemonade cannot
    embed a query.

    That fallback is a real downgrade, so it is not silent: the chosen backend
    is emitted. An earlier version of this defaulted to keyword search
    unconditionally and *was* silent, which is how the semantic index came to
    be rebuilt on every sync for weeks without anything ever querying it.

    With neither argument it stays on the keyword index, which is what keeps
    the test suite hermetic -- no test in it reaches for Lemonade.
    """
    if backend is not None:
        finder: Backend = backend
    elif settings is not None and (base_url or managed_default):
        models = getattr(settings, "models", None)
        wanted = str(getattr(models, "search_backend", "") or search.DEFAULT)
        finder, chosen = search.build_safe(
            settings,
            base_url,
            name=wanted,
            managed_default=managed_default,
        )
        if chosen != wanted:
            emit("search.backend_degraded", wanted=wanted, using=chosen)
    else:
        finder = search.build(search.FALLBACK)

    def list_recent_items(
        since_hours: int = 24,
        source: str = "",
        author: str = "",
        limit: int = 30,
    ) -> str:
        """List everything stored from a time window, newest first.

        Use this for "what happened today", "what came in this week", or
        anything asking for *all* of something. It filters and sorts; it does
        not rank, so nothing relevant is left out for being an imperfect
        textual match. search_items cannot answer those questions -- it returns
        the best few matches for a phrase, so "all the updates from today"
        would silently come back as "ten things that sound like that phrase".

        Args:
            since_hours: How far back to look. 24 is today-ish, 168 a week.
            source: Optional filter -- gmail, outlook_mail, teams, github, jira,
                outlook_calendar, hackernews.
            author: Optional case-insensitive substring of the sender's name
                or address.
            limit: How many to return, at most 50.
        """
        # COALESCE, not occurs_at. Only outlook_calendar populates occurs_at;
        # every other connector leaves it NULL and puts the real timestamp in
        # created_at, so filtering on occurs_at alone silently returns calendar
        # entries and nothing else. `search.base.Hit.when` makes the same
        # choice for the same reason.
        # Safe interpolation: `columns()` builds from a module constant. Every value the
        # model supplies is bound -- including `source` and `author`, which
        # reach this from a tool call and are therefore untrusted.
        sql = [
            f"SELECT {columns()} FROM items",  # noqa: S608
            "WHERE COALESCE(occurs_at, created_at) >= ?",
        ]
        window = utc_now() - timedelta(hours=min(max(int(since_hours), 1), 24 * 30))
        params: list[Any] = [isoformat(window)]
        if source:
            sql.append("AND source = ?")
            params.append(str(source))
        if author:
            sql.append("AND LOWER(author) LIKE ?")
            params.append(f"%{str(author).lower()}%")
        sql.append("ORDER BY COALESCE(occurs_at, created_at) DESC LIMIT ?")
        params.append(min(max(int(limit), 1), MAX_ROWS))

        rows = _rows(conn, " ".join(sql), tuple(params))
        hits = [row_to_hit(row, 0.0, "recent") for row in rows]
        return json.dumps(
            [
                {
                    "item_key": hit.item_key,
                    "source": hit.source,
                    "title": _clip(hit.title, 200),
                    "from": hit.author,
                    "url": hit.url,
                    "when": hit.when,
                    "text": _clip(hit.body),
                    **({"not_readable": hit.unreadable} if hit.unreadable else {}),
                }
                for hit in hits
            ]
        )

    def search_items(query: str, limit: int = 10, after: str = "", before: str = "") -> str:
        """Search stored items by meaning or by words in their title or body.

        Covers every source that was fetched -- documents, mail, calendar,
        Jira, GitHub, Teams. Use it to find context a task does not already
        carry, or to answer "find me the thing about X".

        It returns the best matches, not every match. For "all of something",
        use list_recent_items instead.

        **Put time in `after`/`before`, never in `query`.** The matcher reads
        every word of `query` as subject matter, so "last week" asks it to
        find documents *about* weeks -- and every weekly status report is. A
        real question measured on this store, sent whole, ranked the right
        deck eighth behind status briefings that did not contain its subject
        at all. Split it instead:

            "find the slide on shade fabric we were working
             on last week"
          -> query="shade fabric slide",
             after="<the Monday before today>"

        If a dated search finds nothing, the best undated matches are returned
        instead, each marked `outside_requested_dates`. Say so when reporting
        them -- they are real items, they are simply from another time.

        A result carrying `not_readable` is a document that was found but
        could not be opened -- encrypted by a sensitivity label, or a reader
        the app is missing. Its `text` is empty for that reason and no other.
        Give the reason when you report it: "I can see X but it is protected
        by a sensitivity label" is a different thing from not having it.

        Args:
            query: What to look for, with any mention of *when* taken out. A
                phrase works; so does a question.
            limit: How many to return, at most 50.
            after: Optional YYYY-MM-DD. Keep only items that were still being
                worked on at or after this date. Be generous: something edited
                last week may have been created long before, and a document
                discussed on Friday may have last been saved on Tuesday.
            before: Optional YYYY-MM-DD, inclusive of that whole day.
        """
        try:
            dates = search.DateRange.parse(after, before)
        except ValueError as exc:
            return json.dumps({"error": str(exc)})

        want = min(max(int(limit), 1), MAX_ROWS)

        def lookup(using: Backend) -> tuple[list[search.Hit], bool]:
            hits = using.search(conn, query, want, dates=dates)
            # A window that matches nothing is far more likely to be the model's
            # arithmetic than a claim about the corpus, and an empty list reads
            # as "you do not have this" -- which is exactly the wrong answer to
            # give about a document that is sitting in the index. Falling back
            # keeps the user's question answerable; the flag keeps the answer
            # honest about what it found.
            stale = bool(dates and not hits)
            if stale:
                hits = using.search(conn, query, want)
            return hits, stale

        with guard(conn):
            try:
                hits, stale = lookup(finder)
            except UpstreamError as exc:
                emit(
                    "search.backend_degraded",
                    wanted=finder.name,
                    using=search.FALLBACK,
                    stage="query",
                    status=exc.status,
                )
                hits, stale = lookup(search.build(search.FALLBACK))
        return json.dumps(
            [
                {
                    **({"outside_requested_dates": True} if stale else {}),
                    "item_key": hit.item_key,
                    "source": hit.source,
                    "title": _clip(hit.title, 200),
                    "from": hit.author,
                    "url": hit.url,
                    "when": hit.when,
                    # The passage that matched, falling back to the body only
                    # when the backend could not say which one it was (keyword
                    # search matches the body as a whole). On a long document
                    # these differ completely: `body` begins at slide one
                    # however deep in the deck the answer actually sits.
                    "text": _clip(hit.excerpt or hit.body),
                    # Where it came from inside the item -- "slide 12",
                    # "page 7". Omitted rather than sent empty, so the model is
                    # never invited to cite a location nobody recorded.
                    **({"where": hit.loc} if hit.loc else {}),
                    # Why `text` is empty, when something knows. Without it the
                    # model can only report the absence -- "the synced record
                    # has no document text" -- which a user reads as the
                    # feature being broken rather than as one file it could not
                    # open, and which hides whether the cause is the document
                    # or the install.
                    **({"not_readable": hit.unreadable} if hit.unreadable else {}),
                }
                for hit in hits
            ]
        )

    def meetings(limit: int, event_id: str, subject: str, starts_at: str, upcoming: bool) -> str:
        try:
            external_id = resolve_event_id(conn, event_id.strip()) if event_id else ""
        except ValueError:
            return "[]"
        zone = ZoneInfo(getattr(settings, "timezone", "UTC"))
        lower = isoformat(utc_now()) if upcoming or not (event_id or subject) else ""
        upper = ""
        if starts_at:
            try:
                start = datetime.fromisoformat(starts_at)
                if start.tzinfo is None:
                    start = start.replace(tzinfo=zone)
                start = start.replace(second=0, microsecond=0)
                end = start + (timedelta(days=1) if len(starts_at) == 10 else timedelta(minutes=1))
            except ValueError:
                return json.dumps({"error": "Use an ISO date or date and time."})
            lower, upper = isoformat(start), isoformat(end)
        rows = _rows(
            conn,
            """
            SELECT external_id, title, author, occurs_at, ends_at, signals_json, raw_json,
                   substr(body,1,1200) AS detail, printf('ME%03d', e.number) AS handle,
                   p.name AS project_name, p.handle AS project_id
              FROM items JOIN calendar_events e USING(external_id)
              LEFT JOIN projects p ON p.project_key=e.project_key
             WHERE source='outlook_calendar' AND calendar_deleted=0
               AND json_extract(raw_json,'$.response') IS NOT 'declined'
               AND (?1='' OR external_id=?1)
               AND instr(lower(title), lower(?2)) > 0
               AND occurs_at >= ?3 AND (?4='' OR occurs_at < ?4)
             ORDER BY CASE WHEN ?3='' THEN abs(unixepoch(occurs_at)-unixepoch('now')) END,
                      occurs_at LIMIT ?5
            """,
            (external_id, subject.strip(), lower, upper,
             min(max(limit, 1 if upcoming else 2), MAX_ROWS)),
        )
        if meeting_matches is not None and not upcoming and not event_id and (subject or starts_at):
            meeting_matches.update(row["handle"] for row in rows)
        def display_time(value: str | None) -> str | None:
            if upcoming or not value:
                return value
            return parse_iso(value).astimezone(zone).isoformat()

        out = []
        for row in rows:
            raw = json.loads(row["raw_json"] or "{}")
            signals = json.loads(row["signals_json"] or "{}")
            details = not upcoming and len(rows) == 1
            out.append({
                "event_id": row["external_id"] if upcoming else row["handle"],
                "handle": row["handle"],
                "subject": _clip(row["title"], 200),
                "organizer": row["author"],
                "starts_at": display_time(row["occurs_at"]),
                "ends_at": display_time(row["ends_at"]),
                "you_organise_it": bool(signals.get("i_authored")),
                "awaiting_your_response": bool(signals.get("awaiting_me")),
                "response": raw.get("response"),
                "attendees": (raw.get("attendees") or [])[:None if details else 20],
                "location": _clip(raw.get("location"), 120),
                "cancelled": bool(raw.get("is_cancelled")),
                "conflicts_with": raw.get("conflicts_with") or [],
                "project": row["project_name"] or UNFILED_NAME,
                "project_id": row["project_id"],
                **({"details": _clip(row["detail"], 1200)} if details else {}),
            })
        return json.dumps(out)

    @tool
    def briefing(action: Literal["latest"]) -> str:
        """The most recent morning briefing: the narrative and which sources failed."""
        row = _row(conn, "SELECT * FROM briefings ORDER BY created_at DESC LIMIT 1", ())
        if row is None:
            return json.dumps({"error": "No briefing yet. Run `cos sync` first."})
        return json.dumps(
            {
                "date": row["local_date"],
                "headline": row["headline"],
                "narrative": row["narrative_md"],
                "task_keys": json.loads(row["task_keys_json"] or "[]"),
                "source_status": json.loads(row["status_json"] or "{}"),
            }
        )

    def list_pending_calendar_proposals() -> str:
        """Calendar changes already proposed and waiting on the user's approval.

        Check this before proposing something: the user may already have one
        sitting in front of them.
        """
        rows = _rows(
            conn,
            """
            SELECT proposal_id, tool_name, preview_json, created_at
              FROM calendar_proposals
             WHERE status = 'pending'
             ORDER BY created_at, action_index
             LIMIT ?
            """,
            (MAX_ROWS,),
        )
        return json.dumps(
            [
                {
                    "proposal_id": row["proposal_id"],
                    "action": row["tool_name"],
                    "summary": json.loads(row["preview_json"] or "{}").get("headline", ""),
                    "proposed_at": row["created_at"],
                }
                for row in rows
            ]
        )

    @tool
    def activity(
        action: Literal["search", "recent"],
        query: str = "",
        limit: int | None = None,
        after: str = "",
        before: str = "",
        since_hours: int = 24,
        source: str = "",
        author: str = "",
    ) -> str:
        """Read synced items. search ranks query matches with optional ISO after/before dates.
        recent lists the last since_hours newest first, optionally filtered by source or author.
        Both accept limit. Use recent for everything in a time window.
        """
        if action == "recent":
            if query or after or before:
                return json.dumps({"error": "Use search for query or date bounds."})
            return list_recent_items(since_hours, source, author, 30 if limit is None else limit)
        if not query.strip() or source or author or since_hours != 24:
            return json.dumps({"error": "Search needs a query. Use recent for source or author."})
        return search_items(query, 10 if limit is None else limit, after, before)

    @tool
    def calendar(
        action: Literal["upcoming", "pending", "find", "assign_project"],
        limit: int = 20, event_id: str = "", subject: str = "", starts_at: str = "",
        project_id: str = "",
    ) -> str:
        """Find a meeting by ME ID, subject fragment, local YYYY-MM-DD or YYYY-MM-DDTHH:MM.
        Multiple matches require clarification. Use handle for proposals. upcoming lists
        meetings, pending lists approvals. assign_project files one meeting locally by
        event_id and project_id or Unfiled. It does not move the meeting in Outlook.
        """
        if action == "pending":
            return list_pending_calendar_proposals()
        if action == "assign_project":
            if assign_event is None or not event_id or not project_id:
                return json.dumps({"error": "Specify a meeting ID and project."})
            return assign_event(event_id, project_id)
        return meetings(limit, event_id, subject, starts_at, action == "upcoming")

    return [activity, calendar, briefing]

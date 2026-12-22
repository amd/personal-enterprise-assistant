# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Local references for individual Outlook occurrences, independent of series or tasks."""

from __future__ import annotations

import re
import sqlite3

from ..time_utils import isoformat, utc_now
from .db import guard, transaction
from .projects_repo import UNFILED_NAME, ProjectsRepo, project_basis


def resolve_event_id(conn: sqlite3.Connection, reference: str) -> str:
    """Keep existing Graph IDs working, including approvals created before migration."""
    if not re.fullmatch(r"ME[0-9]{3,}", reference, re.I):
        return reference
    with guard(conn):
        row = conn.execute(
            "SELECT external_id FROM calendar_events WHERE number=?", (reference[2:],)
        ).fetchone()
    if row is None:
        raise ValueError("Unknown meeting ID. Look up the meeting again.")
    return str(row[0])


def due_meetings(conn: sqlite3.Connection, digest: str) -> list[sqlite3.Row]:
    with guard(conn):
        rows = conn.execute(
            """
            SELECT i.external_id, i.title, i.body AS detail, i.content_hash AS evidence_hash,
                   e.project_basis, printf('ME%03d', e.number) AS handle
              FROM items i JOIN calendar_events e USING(external_id)
             WHERE i.source='outlook_calendar' AND i.calendar_deleted=0
               AND i.ends_at >= ? AND e.project_locked=0
               AND json_extract(i.raw_json, '$.response') IS NOT 'declined'
               AND NOT coalesce(json_extract(i.raw_json, '$.is_cancelled'), 0)
             ORDER BY i.occurs_at
            """, (isoformat(utc_now()),)
        )
        return [row for row in rows
                if row["project_basis"] != project_basis(row["evidence_hash"], digest)]


def assign_meeting(
    conn: sqlite3.Connection, external_id: str, project_key: str | None, basis: str | None = None
) -> bool:
    """Manual assignments (including Unfiled) always take precedence over sync."""
    with guard(conn):
        return conn.execute(
            """UPDATE calendar_events SET project_key=?, project_basis=?, project_locked=?
                 WHERE external_id=? AND (project_locked=0 OR ? IS NULL)""",
            (project_key, basis, basis is None, external_id, basis),
        ).rowcount == 1


def file_meeting(
    conn: sqlite3.Connection, handle: str, project: str, request: str
) -> dict[str, str]:
    """An explicit local project move never sends a meeting update."""
    if not re.fullmatch(r"ME[0-9]{3,}", handle, re.I):
        return {"error": "Use the meeting handle from calendar find."}
    if not re.search(r"(?<!\w)" + re.escape(project) + r"(?!\w)", request, re.I):
        return {"error": "Specify the destination project."}
    with guard(conn), transaction(conn):
        rows = list(conn.execute(
            """SELECT i.external_id, i.title FROM calendar_events e JOIN items i USING(external_id)
               WHERE e.number=? AND i.source='outlook_calendar' AND i.calendar_deleted=0
                 AND json_extract(i.raw_json,'$.response') IS NOT 'declined'""", (handle[2:],)
        ))
        if len(rows) != 1:
            return {"error": "Meeting not found."}
        matches = [p for p in ProjectsRepo(conn).list_all() if p.matches(project)]
        if project.casefold() == UNFILED_NAME.casefold():
            destination = None
        elif len(matches) == 1:
            destination = matches[0]
        else:
            return {"error": "Specify one project ID."}
        key = destination.project_key if destination else None
        assign_meeting(conn, rows[0]["external_id"], key)
        return {
            "assigned": handle.upper(),
            "subject": rows[0]["title"],
            "project_id": destination.handle if destination else "",
            "project_name": destination.name if destination else UNFILED_NAME,
        }

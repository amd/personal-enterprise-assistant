# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Current, attributable notes for a person, project, or task."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC

from ..time_utils import parse_iso, utc_now
from .projects_repo import ADMINISTRATIVE

PERSONAL = "personal"
PROJECT = "project"
TASK = "task"
SCOPES = frozenset({PERSONAL, PROJECT, TASK})
TOPICS = frozenset(
    {"context", "decision", "deadline", "action_items", "blocker", "commitment", "preference"}
)
MAX_CONTENT_CHARS = 1_200


@dataclass(frozen=True, slots=True)
class SavedNote:
    id: int
    scope: str
    scope_key: str
    topic: str
    content: str
    source_ref: str
    source_at: str
    created_at: str
    updated_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> SavedNote:
        return cls(
            id=int(row["id"]),
            scope=str(row["scope"]),
            scope_key=str(row["scope_key"]),
            topic=str(row["topic"]),
            content=str(row["content"]),
            source_ref=str(row["source_ref"]),
            source_at=str(row["source_at"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )


class NotesRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def upsert(
        self,
        scope: str,
        scope_key: str,
        topic: str,
        content: str,
        source_ref: str = "",
        source_at: str | None = None,
    ) -> SavedNote:
        """Save one current topic, letting source time decide conflicts."""
        clean_scope, clean_key = self._scope(scope, scope_key)
        clean_topic = self._topic(topic)
        clean_content = " ".join(content.split())
        if not clean_content:
            raise ValueError("A note needs content.")
        if len(clean_content) > MAX_CONTENT_CHARS:
            raise ValueError(f"A note can be at most {MAX_CONTENT_CHARS} characters.")
        stamp = self._stamp(source_at)
        now = self._stamp(None)
        self._conn.execute(
            """
            INSERT INTO saved_notes
                (scope, scope_key, topic, content, source_ref, source_at, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(scope, scope_key, topic) DO UPDATE SET
                content = excluded.content,
                source_ref = excluded.source_ref,
                source_at = excluded.source_at,
                updated_at = excluded.updated_at
            WHERE excluded.source_at > saved_notes.source_at
            """,
            (
                clean_scope,
                clean_key,
                clean_topic,
                clean_content,
                source_ref.strip(),
                stamp,
                now,
                now,
            ),
        )
        row = self._conn.execute(
            """
            SELECT * FROM saved_notes
             WHERE scope = ? AND scope_key = ? AND topic = ?
            """,
            (clean_scope, clean_key, clean_topic),
        ).fetchone()
        assert row is not None
        return SavedNote.from_row(row)

    def for_scope(self, scope: str, scope_key: str, *, limit: int = 20) -> list[SavedNote]:
        clean_scope, clean_key = self._scope(scope, scope_key)
        rows = self._conn.execute(
            """
            SELECT * FROM saved_notes
             WHERE scope = ? AND scope_key = ?
             ORDER BY source_at DESC, id DESC LIMIT ?
            """,
            (clean_scope, clean_key, max(1, min(limit, len(TOPICS)))),
        )
        return [SavedNote.from_row(row) for row in rows]

    def relevant(
        self, *, task_key: str, project_key: str | None, limit_per_scope: int = 20
    ) -> list[SavedNote]:
        """Return bounded personal, parent-project and task context."""
        found = self.for_scope(PERSONAL, "", limit=limit_per_scope)
        if project_key and project_key != ADMINISTRATIVE:
            found.extend(self.for_scope(PROJECT, project_key, limit=limit_per_scope))
        found.extend(self.for_scope(TASK, task_key, limit=limit_per_scope))
        return sorted(found, key=lambda note: (note.source_at, note.id), reverse=True)

    def context_for_cluster(self, cluster_key: str) -> list[SavedNote]:
        """Current task and shared project notes for extraction to merge."""
        rows = self._conn.execute(
            """
            SELECT n.* FROM saved_notes n
              JOIN tasks t ON n.scope = ? AND t.task_key = n.scope_key
             WHERE t.cluster_key = ?
            UNION
            SELECT n.* FROM saved_notes n
              JOIN tasks t ON n.scope = ? AND t.project_key = n.scope_key
             WHERE t.cluster_key = ? AND t.project_key <> ?
             ORDER BY source_at DESC, id DESC LIMIT ?
            """,
            (TASK, cluster_key, PROJECT, cluster_key, ADMINISTRATIVE, len(TOPICS) * 12),
        )
        return [SavedNote.from_row(row) for row in rows]

    @staticmethod
    def _scope(scope: str, scope_key: str) -> tuple[str, str]:
        if scope not in SCOPES:
            raise ValueError(f"scope must be one of {sorted(SCOPES)}")
        clean_key = scope_key.strip()
        if scope == PERSONAL:
            if clean_key:
                raise ValueError("Personal notes have no scope key.")
        elif not clean_key:
            raise ValueError(f"{scope} notes need a scope key.")
        return scope, clean_key

    @staticmethod
    def _topic(topic: str) -> str:
        clean = topic.strip().lower()
        if clean not in TOPICS:
            raise ValueError(f"topic must be one of {sorted(TOPICS)}")
        return clean

    @staticmethod
    def _stamp(source_at: str | None) -> str:
        if source_at is None or not source_at.strip():
            value = utc_now()
        else:
            try:
                value = parse_iso(source_at)
            except (TypeError, ValueError) as exc:
                raise ValueError("source_at must be an ISO 8601 timestamp.") from exc
        return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")

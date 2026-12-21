# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Current, attributable notes for a person, project, or task."""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, timedelta

from ..time_utils import parse_iso, utc_now
from .db import transaction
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
            topic=str(row["topic"]).partition(":")[0],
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

    def add_comment(self, key: str, content: str) -> SavedNote:
        """Keep each manual comment independent of the single snapshot per extracted topic."""
        clean = self._user_content(content)
        now = self._stamp(None)
        row = self._conn.execute(
            """INSERT INTO saved_notes
               (scope, scope_key, topic, content, source_ref, source_at, created_at, updated_at)
               VALUES ('task', ?1, ?2, ?3, 'user', ?4, ?4, ?4) RETURNING *""",
            (key, f"comment:{uuid.uuid4().hex}", clean, now),
        ).fetchone()
        return SavedNote.from_row(row)

    def remove(self, note: SavedNote) -> None:
        if note.topic == "comment":
            self._conn.execute("DELETE FROM saved_notes WHERE id=?", (note.id,))
        else:
            # Clear the text but retain the source timestamp so a replay cannot restore it.
            self._conn.execute(
                "UPDATE saved_notes SET content='', source_ref='', updated_at=? WHERE id=?",
                (self._stamp(None), note.id),
            )

    def for_scope(self, scope: str, scope_key: str, *, limit: int | None = 20) -> list[SavedNote]:
        clean_scope, clean_key = self._scope(scope, scope_key)
        rows = self._conn.execute(
            """
            SELECT * FROM saved_notes
             WHERE scope = ? AND scope_key = ? AND content <> ''
             ORDER BY source_at DESC, id DESC LIMIT ?
            """,
            (clean_scope, clean_key, -1 if limit is None else max(1, limit)),
        )
        return [SavedNote.from_row(row) for row in rows]

    def relevant(
        self, *, task_key: str, project_key: str | None, limit_per_scope: int | None = 20
    ) -> list[SavedNote]:
        """Return bounded personal, parent-project and task context."""
        found = self.for_scope(PERSONAL, "", limit=limit_per_scope)
        if project_key and project_key != ADMINISTRATIVE:
            found.extend(self.for_scope(PROJECT, project_key, limit=limit_per_scope))
        found.extend(self.for_scope(TASK, task_key, limit=limit_per_scope))
        return sorted(found, key=lambda note: (note.source_at, note.id), reverse=True)

    def write_from_chat(
        self, scope: str, key: str, topic: str, content: str, source_ref: str, *, replace: bool
    ) -> SavedNote:
        """Keep the existing topic and its attribution when chat adds a fact."""
        topic = self._topic(topic)
        addition = content.strip()
        if not addition:
            raise ValueError("A note needs content.")
        with transaction(self._conn):
            notes = self.for_scope(scope, key, limit=None)
            current = next((n for n in notes if n.topic == topic), None)
            if current is None:
                return self.upsert(scope, key, topic, addition, source_ref)
            lines = current.content.splitlines()
            # A blocker can recur after a later update cleared it.
            if addition == current.content or (
                not replace and addition in (lines[-1:] if topic == "blocker" else lines)
            ):
                return current
            merged = addition if replace else f"{current.content}\n{addition}"
            updated = self.edit_from_user(current, merged, current.updated_at)
            if updated is None:
                raise ValueError("The note changed. Please try again.")
            return updated

    @staticmethod
    def _user_content(content: str) -> str:
        clean_content = content.strip()
        if not clean_content:
            raise ValueError("A note needs content.")
        if len(clean_content) > MAX_CONTENT_CHARS:
            raise ValueError(f"A note can be at most {MAX_CONTENT_CHARS} characters.")
        return clean_content

    def edit_from_user(
        self, note: SavedNote, content: str, expected_updated_at: str
    ) -> SavedNote | None:
        """Replace one displayed note when it has not changed since it was read.

        A user correction is newer information.  It carries the source it was
        based on so chat and retrieval can tell it apart from the source text.
        ``None`` means the row is missing or another writer changed it first.
        """
        clean_content = self._user_content(content)
        try:
            expected = self._stamp(expected_updated_at)
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError("updated_at must be an ISO 8601 timestamp.") from exc
        if note.updated_at != expected:
            return None

        # Keep timestamps monotonic even under a frozen clock.  The same stamp
        # is the source time because a correction must supersede the fact it
        # corrects if its original source happened to carry a later timestamp.
        now = utc_now()
        prior = max(parse_iso(note.source_at), parse_iso(note.updated_at))
        stamp = max(now, prior + timedelta(microseconds=1))
        edited_at = stamp.isoformat(timespec="microseconds").replace("+00:00", "Z")
        source_ref = (
            note.source_ref
            if note.source_ref == "user" or note.source_ref.startswith("user (based on ")
            else "user" if not note.source_ref else f"user (based on {note.source_ref})"
        )
        changed = self._conn.execute(
            """
            UPDATE saved_notes
               SET content = ?, source_ref = ?, source_at = ?, updated_at = ?
             WHERE id = ? AND updated_at = ?
            """,
            (clean_content, source_ref, edited_at, edited_at, note.id, expected),
        )
        if changed.rowcount != 1:
            return None
        return replace(
            note,
            content=clean_content,
            source_ref=source_ref,
            source_at=edited_at,
            updated_at=edited_at,
        )

    def context_for_cluster(self, cluster_key: str) -> list[SavedNote]:
        """Current task and shared project notes for extraction to merge."""
        rows = self._conn.execute(
            """
            SELECT n.* FROM saved_notes n
              JOIN tasks t ON n.scope = ? AND t.task_key = n.scope_key
             WHERE t.cluster_key = ? AND n.content <> ''
            UNION
            SELECT n.* FROM saved_notes n
              JOIN tasks t ON n.scope = ? AND t.project_key = n.scope_key
             WHERE t.cluster_key = ? AND n.content <> '' AND t.project_key <> ?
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

# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The list of conversations, and nothing about what was said in them.

The transcript lives in the LangGraph checkpointer (``chat.db``), keyed by the
same ``thread_id`` this table uses. See ``migrations/007_chat_sessions.sql``
for why there is one identifier rather than two.

``ensure`` rather than ``create`` is the primary way rows appear here, and that
is deliberate. A thread can be started outside this table -- ``cos chat`` runs
``Conversation`` directly, with no HTTP and no session row -- so the API's job
on every turn is "make sure this thread is listed", not "reject a thread I did
not issue". A 404 there would hide the CLI's conversations from the UI for no
benefit, since the checkpointer will happily serve their history either way.
"""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass

from ..time_utils import isoformat, utc_now

# Long enough to tell two conversations apart at a glance in a 240px pane,
# short enough that the pane never has to wrap. Titles are truncated on write
# rather than on render so every client shows the same string.
TITLE_MAX = 60


@dataclass(frozen=True, slots=True)
class ChatSession:
    thread_id: str
    title: str
    title_locked: bool
    created_at: str
    updated_at: str
    # The task this chat is about, fixed by its first focused turn. None for
    # a chat about no task. See migrations/015_chat_session_task.sql.
    task_key: str | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> ChatSession:
        return cls(
            thread_id=row["thread_id"],
            title=row["title"] or "",
            title_locked=bool(row["title_locked"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            task_key=row["task_key"] if "task_key" in row.keys() else None,
        )


def new_thread_id() -> str:
    """Matches ``Conversation``'s own format, so a thread started by the CLI
    and one started by the UI are indistinguishable downstream."""
    return f"chat-{uuid.uuid4().hex[:12]}"


def derive_title(message: str) -> str:
    """Name a chat after the thing that was first asked of it.

    The first user message, collapsed to one line and truncated. Not a model
    call: a title is navigation, it has to be there the instant the message is
    sent, and a summarising round-trip would make the list lag the chat by a
    turn for no gain over the words the user already typed.
    """
    flat = " ".join(message.split())
    if len(flat) <= TITLE_MAX:
        return flat
    # Cut on a word boundary when there is one close to the limit, so the
    # ellipsis follows a word rather than a fragment.
    head = flat[: TITLE_MAX - 1]
    space = head.rfind(" ")
    if space > TITLE_MAX // 2:
        head = head[:space]
    return f"{head.rstrip()}…"


class ChatSessionsRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def create(
        self, *, title: str = "", thread_id: str = "", task_key: str | None = None
    ) -> ChatSession:
        """A conversation with nothing said in it yet.

        Legacy task metadata does not restrict what can be discussed.
        """
        now = isoformat(utc_now())
        session = ChatSession(
            thread_id=thread_id or new_thread_id(),
            title=title.strip()[:TITLE_MAX],
            title_locked=bool(title.strip()),
            created_at=now,
            updated_at=now,
            task_key=task_key or None,
        )
        self._conn.execute(
            """
            INSERT INTO chat_sessions
                (thread_id, title, title_locked, created_at, updated_at, task_key)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                session.thread_id,
                session.title,
                int(session.title_locked),
                session.created_at,
                session.updated_at,
                session.task_key,
            ),
        )
        return session

    def ensure(self, thread_id: str) -> ChatSession:
        """List this thread if it is not already listed. Idempotent."""
        existing = self.get(thread_id)
        if existing is not None:
            return existing
        return self.create(thread_id=thread_id)

    def focus_task(self, thread_id: str, key: str) -> None:
        self._conn.execute(
            "INSERT INTO chat_task_focus VALUES (?, ?, ?) "
            "ON CONFLICT(thread_id) DO UPDATE SET task_key=excluded.task_key, "
            "updated_at=excluded.updated_at",
            (thread_id, key, isoformat(utc_now())),
        )

    def get(self, thread_id: str) -> ChatSession | None:
        row = self._conn.execute(
            "SELECT * FROM chat_sessions WHERE thread_id = ?", (thread_id,)
        ).fetchone()
        return ChatSession.from_row(row) if row else None

    def list(self, limit: int = 100) -> list[ChatSession]:
        return [
            ChatSession.from_row(row)
            for row in self._conn.execute(
                "SELECT * FROM chat_sessions ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            )
        ]

    def touch(self, thread_id: str, *, first_message: str = "") -> ChatSession | None:
        """Record that something was said, and name the chat if it is unnamed.

        ``title_locked`` is never cleared here and the title is only written
        when it is both unlocked and empty -- so this runs on every turn but
        changes the title exactly once, on the first one.
        """
        title = derive_title(first_message) if first_message.strip() else ""
        self._conn.execute(
            """
            UPDATE chat_sessions
               SET updated_at = ?,
                   title = CASE
                       WHEN title_locked = 0 AND title = '' THEN ?
                       ELSE title
                   END
             WHERE thread_id = ?
            """,
            (isoformat(utc_now()), title, thread_id),
        )
        return self.get(thread_id)

    def rename(self, thread_id: str, title: str) -> ChatSession | None:
        """A name the user chose. Locks it against the first-message rule."""
        cleaned = " ".join(title.split())[:TITLE_MAX]
        cursor = self._conn.execute(
            "UPDATE chat_sessions SET title = ?, title_locked = 1 WHERE thread_id = ?",
            (cleaned, thread_id),
        )
        if cursor.rowcount == 0:
            return None
        return self.get(thread_id)

    def delete(self, thread_id: str) -> bool:
        """Forget the session row. The caller is responsible for the thread's
        checkpoints -- they live in another database file, so this cannot
        cascade and must not pretend to."""
        cursor = self._conn.execute(
            "DELETE FROM chat_sessions WHERE thread_id = ?", (thread_id,)
        )
        return cursor.rowcount > 0

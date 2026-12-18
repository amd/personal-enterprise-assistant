# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Recoverable removal of retained conversations from both SQLite stores."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .chat_sessions_repo import ChatSessionsRepo
from .checkpointer import open_checkpointer
from .db import guard

SESSION_LIMIT = 50
_active_lock = threading.RLock()
_active: dict[str, int] = {}


@contextmanager
def active_conversation(thread_id: str) -> Iterator[None]:
    """Defer transcript deletion while a turn writes its checkpoints."""
    with _active_lock:
        _active[thread_id] = _active.get(thread_id, 0) + 1
    try:
        yield
    finally:
        with _active_lock:
            count = _active[thread_id] - 1
            if count:
                _active[thread_id] = count
            else:
                del _active[thread_id]


def retention_enabled(conn: sqlite3.Connection) -> bool:
    with guard(conn):
        return bool(
            conn.execute("SELECT enabled FROM chat_retention WHERE singleton = 1").fetchone()[0]
        )


def purge_sessions(conn: sqlite3.Connection, data_dir: Path) -> None:
    """Retry queued removals before selecting excess sessions by creation order.

    The queue survives a process interruption between stores. Proposals keep
    their independent identifiers and remain available in Approvals.
    """
    with _active_lock, guard(conn):
        if retention_enabled(conn):
            conn.execute(
                "INSERT OR IGNORE INTO chat_purge_queue(thread_id) "
                "SELECT thread_id FROM chat_sessions "
                "ORDER BY created_at DESC, rowid DESC LIMIT -1 OFFSET ?",
                (SESSION_LIMIT,),
            )
        queued = [str(row[0]) for row in conn.execute("SELECT thread_id FROM chat_purge_queue")]
        if not queued:
            return
        with open_checkpointer(data_dir / "chat.db") as checkpointer:
            for thread_id in queued:
                if thread_id in _active:
                    continue
                checkpointer.delete_thread(thread_id)
                ChatSessionsRepo(conn).delete(thread_id)
                conn.execute("DELETE FROM chat_purge_queue WHERE thread_id = ?", (thread_id,))

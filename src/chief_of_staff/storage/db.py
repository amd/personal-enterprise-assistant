# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""SQLite connection management.

One file, ``cos.db``, holds tasks, briefings, dedupe state and LangGraph
checkpoints -- as the PRD mandates, so a pending calendar approval survives a
restart.

That means four writers share it: the scheduler, FastAPI request handlers, the
briefing graph, and the checkpointer (which writes on every superstep). WAL plus
a busy timeout plus short transactions is what keeps that from surfacing as
intermittent "database is locked" during exactly the 7am run nobody is watching.
The checkpointer gets its own connection for the same reason -- see
``storage.checkpointer``.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_local = threading.local()

PRAGMAS = (
    "PRAGMA journal_mode = WAL",
    "PRAGMA foreign_keys = ON",
    "PRAGMA busy_timeout = 5000",
    "PRAGMA synchronous = NORMAL",
)


def connect(path: Path) -> sqlite3.Connection:
    """A new connection with the standard pragmas applied."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        path,
        timeout=5.0,
        isolation_level=None,  # explicit transactions via transaction()
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    for pragma in PRAGMAS:
        conn.execute(pragma)
    return conn


def get_connection(path: Path) -> sqlite3.Connection:
    """A per-thread connection. SQLite objects are not safely shared across threads."""
    existing: sqlite3.Connection | None = getattr(_local, "conn", None)
    if existing is not None and getattr(_local, "path", None) == path:
        return existing
    conn = connect(path)
    _local.conn = conn
    _local.path = path
    return conn


_conn_locks: dict[int, threading.RLock] = {}
_locks_guard = threading.Lock()


def guard(conn: sqlite3.Connection) -> threading.RLock:
    """The lock protecting one connection from *concurrent* use.

    ``check_same_thread=False`` lets a connection cross threads, which is what
    the API and the agent need. It does not make one safe to use from two
    threads at once, and SQLite reports that as ``InterfaceError: bad parameter
    or other API misuse`` -- a message that points at the parameters, which are
    fine, rather than at the overlap, which is the problem.

    That is not a hypothetical. LangGraph runs the tool calls of a single turn
    concurrently, so a model that asks for three tasks at once puts three
    statements on one connection. The lock is keyed to the connection rather
    than held by each caller, because the agent's read tools and the calendar
    gate share one and two separate locks would protect nothing.

    ``RLock`` because the gate nests: ``apply`` reads the stored event inside
    its own guarded section. Keying on ``id()`` can in principle collide after
    a connection is garbage collected, which would over-serialise two
    connections and never under-serialise one.
    """
    with _locks_guard:
        return _conn_locks.setdefault(id(conn), threading.RLock())


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """IMMEDIATE transaction -- takes the write lock up front.

    Deferred transactions upgrade to a write lock mid-flight, which is how two
    writers end up deadlocked on a busy database instead of one waiting politely.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def close_thread_connection() -> None:
    conn: sqlite3.Connection | None = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
        _local.conn = None
        _local.path = None
